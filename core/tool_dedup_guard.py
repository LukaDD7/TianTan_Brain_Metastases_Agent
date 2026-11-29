"""
core/tool_dedup_guard.py — Per-session duplicate tool-call result replay.

Wraps SA tools so that, within a single deepagents stream, the same
(tool_name, args) executes at most once. Receipt reads replay the cached body
only when history projection omitted it from the latest model request; other
repeated calls receive a compact terminal response with any next_read.
Calls seeded from an earlier checkpoint retain deterministic suppression;
when their actual ToolMessage is available, only its next_read is reused.

The outer stream loop guard remains the bounded safety net if the model
keeps re-issuing identical calls instead of completing its structured output.

Usage:
    history_token = enter_dedup_session()
    try:
        agent_instance.stream(...)        # tools wrapped at build time
    finally:
        exit_dedup_session(history_token)

Tools are wrapped at module load via `dedup(fn)` in sa_configs.py.
When no session is active (history is None), wrapped tools pass through
unchanged — so unit tests that call the raw function still work.
"""

from __future__ import annotations

import functools
import inspect
import json
import threading
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional, Tuple

_CallKey = Tuple[str, str]
_MISSING = object()


@dataclass
class _CallRecord:
    call_count: int = 0
    result: Any = _MISSING
    finished: bool = False
    replay_duplicate: bool = False
    seeded: bool = False
    condition: threading.Condition = field(default_factory=threading.Condition)


_CALL_HISTORY: ContextVar[Optional[Dict[_CallKey, _CallRecord]]] = ContextVar(
    "sa_tool_call_history", default=None
)
_HISTORY_LOCK = threading.Lock()


def enter_dedup_session() -> Token:
    """Start a fresh dedup-tracking session. Returns a token for reset."""
    return _CALL_HISTORY.set({})


def exit_dedup_session(token: Token) -> None:
    _CALL_HISTORY.reset(token)


def current_history_snapshot() -> Dict[_CallKey, int]:
    """Return a copy of the current session's call counts (for diagnostics)."""
    h = _CALL_HISTORY.get()
    return {key: record.call_count for key, record in h.items()} if h is not None else {}


def normalized_tool_call_key(
    tool_name: str,
    args_dict: dict,
    tool_functions: Optional[Dict[str, Callable[..., Any]]] = None,
) -> _CallKey:
    normalized = dict(args_dict or {})
    fn = (tool_functions or {}).get(tool_name)
    if fn is not None:
        try:
            bound = inspect.signature(fn).bind(**normalized)
            bound.apply_defaults()
            normalized = dict(bound.arguments)
        except (TypeError, ValueError):
            pass
    try:
        args_key = json.dumps(normalized, sort_keys=True, default=str)
    except (TypeError, ValueError):
        args_key = repr(sorted(normalized.items()))
    return tool_name, args_key


def advance_duplicate_only_round(
    call_keys: list[_CallKey],
    seen: Dict[_CallKey, int],
    current_rounds: int,
    recovery_keys: Optional[set[_CallKey]] = None,
) -> int:
    """Advance only for repeated calls that cannot restore a projected body."""
    if not call_keys:
        return current_rounds
    recovery_keys = recovery_keys or set()
    if any(seen.get(key, 0) == 0 or key in recovery_keys for key in call_keys):
        return 0
    return current_rounds + 1


def is_receipt_body_recovery(key: _CallKey) -> bool:
    history = _CALL_HISTORY.get()
    if history is None:
        return False
    with _HISTORY_LOCK:
        record = history.get(key)
        return bool(
            record is not None and record.replay_duplicate and not record.seeded
            and record.result is not _MISSING)


def seed_dedup_history(prior_calls: list, tool_functions=None) -> int:
    """Pre-populate the active dedup session with prior tool calls.

    Used when resuming an SA's checkpoint for a revision pass: the model
    sees its prior tool_calls in its own message history, but if it
    nevertheless re-issues the same (name, args), we want the tool to
    return the TERMINAL suppression message on the first call in this
    new session — not the (potentially loop-inducing) real response.

    `prior_calls` is an iterable of (tool_name, args_dict) tuples, optionally
    with the matching ToolMessage content as a third item. The content is used
    only to recover a real next_read, never replayed as the duplicate response.
    Returns the number of entries seeded.
    """
    history = _CALL_HISTORY.get()
    if history is None:
        return 0
    seeded = 0
    for entry in prior_calls:
        try:
            name, args_dict, *prior_result = entry
        except (TypeError, ValueError):
            continue
        if not name:
            continue
        if "Output" in name:  # don't suppress the final structured-output tool
            continue
        key = normalized_tool_call_key(name, args_dict, tool_functions)
        with _HISTORY_LOCK:
            record = history.get(key)
            if record is None:
                record = _CallRecord(
                    result=prior_result[0] if prior_result else _MISSING,
                    finished=True,
                    seeded=True,
                )
                history[key] = record
            elif record.result is _MISSING and prior_result:
                record.result = prior_result[0]
            record.call_count += 1
        seeded += 1
    return seeded


def sync_receipt_replay_visibility(
    original_messages: list,
    projected_messages: list,
    tool_functions: Optional[Dict[str, Callable[..., Any]]] = None,
    is_failed_result: Optional[Callable[[dict], bool]] = None,
) -> None:
    """Allow replay only when the latest request omitted that read's body."""
    history = _CALL_HISTORY.get()
    if history is None:
        return
    original_results = {
        getattr(message, "tool_call_id", None): message
        for message in original_messages
        if getattr(message, "tool_call_id", None)
    }
    projected_results = {
        getattr(message, "tool_call_id", None): message
        for message in projected_messages
        if getattr(message, "tool_call_id", None)
    }
    for message in original_messages:
        for call in getattr(message, "tool_calls", None) or []:
            if call.get("name") != "fetch_evidence_receipt":
                continue
            call_id = call.get("id")
            original = original_results.get(call_id)
            projected = projected_results.get(call_id)
            if original is None or projected is None:
                continue
            try:
                original_data = json.loads(original.content)
                projected_data = json.loads(projected.content)
            except (TypeError, ValueError):
                continue
            if not isinstance(original_data, dict) or not isinstance(projected_data, dict):
                continue
            if original_data.get("status") == "duplicate_call_suppressed":
                continue
            replay = (
                original_data.get("status") == "success"
                and isinstance(original_data.get("text"), str)
                and "text" not in projected_data
                and not (is_failed_result is not None and is_failed_result(original_data))
            )
            key = normalized_tool_call_key(
                call["name"], call.get("args") or {}, tool_functions)
            with _HISTORY_LOCK:
                record = history.get(key)
                if record is not None and not record.seeded:
                    record.replay_duplicate = replay


def dedup(fn: Callable[..., Any], name: Optional[str] = None) -> Callable[..., Any]:
    """Execute one call per session and suppress exact duplicates.

    Receipt reads replay their cached result only after history projection hid
    that body. Visible reads and other successful duplicates receive compact
    terminal guidance with any original next_read. Seeded checkpoint calls recover next_read from their
    actual prior ToolMessage without replaying the earlier body; calls whose
    execution raised an exception have no reusable next_read.
    Args are normalized via inspect.signature.bind so positional/keyword
    equivalents collapse to the same key.

    Passes through unchanged when no dedup session is active.
    """
    tool_name = name or getattr(fn, "__name__", "anonymous_tool")
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        sig = None

    @functools.wraps(fn)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        history = _CALL_HISTORY.get()
        if history is None:
            return fn(*args, **kwargs)

        if sig is not None:
            try:
                bound = sig.bind(*args, **kwargs)
                bound.apply_defaults()
                args_dict = dict(bound.arguments)
            except TypeError:
                args_dict = {"_args": list(args), "_kwargs": dict(kwargs)}
        else:
            args_dict = {"_args": list(args), "_kwargs": dict(kwargs)}

        try:
            args_key = json.dumps(args_dict, sort_keys=True, default=str)
        except (TypeError, ValueError):
            args_key = repr(sorted(args_dict.items()))

        key = (tool_name, args_key)
        with _HISTORY_LOCK:
            record = history.get(key)
            execute = record is None
            if record is None:
                record = _CallRecord(call_count=1)
                history[key] = record
            else:
                record.call_count += 1

        if not execute:
            with record.condition:
                while not record.finished:
                    record.condition.wait()
                cached_result = record.result
                replay_duplicate = record.replay_duplicate
            if replay_duplicate and cached_result is not _MISSING:
                return cached_result
            next_read = None
            if isinstance(cached_result, str):
                try:
                    cached_result = json.loads(cached_result)
                except (TypeError, ValueError):
                    pass
            if isinstance(cached_result, dict):
                next_read = cached_result.get("next_read")
            guidance = (
                "TERMINAL: This exact call has no reusable result from the "
                "current session. Do NOT call it with the same args again. "
                "Use different evidence or emit your final structured output."
            )
            if cached_result is not _MISSING:
                guidance = (
                    "TERMINAL: This exact call was already executed. Do NOT call "
                    "it with the same args again. Use the evidence already returned "
                    "or emit your final structured output."
                )
            if next_read:
                guidance = (
                    "TERMINAL: This exact call was already executed. Do NOT call "
                    "it with the same args again. To continue reading, call the "
                    "provided next_read tool exactly once with its exact args; "
                    "copy next_read.args instead of reusing the old offset or section; "
                    "otherwise use the evidence already returned or emit your "
                    "final structured output."
                )
            response = {
                "status": "duplicate_call_suppressed",
                "tool": tool_name,
                "args": args_dict,
                "previous_call_count": record.call_count - 1,
                "guidance": guidance,
            }
            if next_read:
                response["next_read"] = next_read
            return json.dumps(response, ensure_ascii=False)

        try:
            result = fn(*args, **kwargs)
        except BaseException:
            with record.condition:
                record.finished = True
                record.condition.notify_all()
            raise
        with record.condition:
            record.result = result
            record.finished = True
            record.condition.notify_all()
        return result

    wrapped._dedup_original = fn
    return wrapped
