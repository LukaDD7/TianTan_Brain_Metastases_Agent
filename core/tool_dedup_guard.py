"""
core/tool_dedup_guard.py — Per-invocation duplicate tool-call suppression.

Wraps SA tools so that, within a single deepagents stream, the same
(tool_name, args) cannot be invoked more than once. Repeated calls return
a deterministic TERMINAL message that tells the model to use the prior
result and move on, instead of executing the real tool again.

This is a harness-level safety net for a known failure mode where the SA
ignores SKILL.md "do not retry" instructions and re-issues identical tool
calls until SA_MAX_STEPS, never reaching the final structured output.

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
from contextvars import ContextVar, Token
from typing import Any, Callable, Dict, Optional, Tuple

_CallKey = Tuple[str, str]
_CALL_HISTORY: ContextVar[Optional[Dict[_CallKey, int]]] = ContextVar(
    "sa_tool_call_history", default=None
)


def enter_dedup_session() -> Token:
    """Start a fresh dedup-tracking session. Returns a token for reset."""
    return _CALL_HISTORY.set({})


def exit_dedup_session(token: Token) -> None:
    _CALL_HISTORY.reset(token)


def current_history_snapshot() -> Dict[_CallKey, int]:
    """Return a copy of the current session's call counts (for diagnostics)."""
    h = _CALL_HISTORY.get()
    return dict(h) if h is not None else {}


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


def seed_dedup_history(prior_calls: list, tool_functions=None) -> int:
    """Pre-populate the active dedup session with prior tool calls.

    Used when resuming an SA's checkpoint for a revision pass: the model
    sees its prior tool_calls in its own message history, but if it
    nevertheless re-issues the same (name, args), we want the tool to
    return the TERMINAL suppression message on the first call in this
    new session — not the (potentially loop-inducing) real response.

    `prior_calls` is an iterable of (tool_name, args_dict) tuples,
    typically harvested from the checkpoint's AIMessage.tool_calls.
    Returns the number of entries seeded.
    """
    history = _CALL_HISTORY.get()
    if history is None:
        return 0
    seeded = 0
    for entry in prior_calls:
        try:
            name, args_dict = entry
        except (TypeError, ValueError):
            continue
        if not name:
            continue
        if "Output" in name:  # don't suppress the final structured-output tool
            continue
        key = normalized_tool_call_key(name, args_dict, tool_functions)
        history[key] = history.get(key, 0) + 1
        seeded += 1
    return seeded


def dedup(fn: Callable[..., Any], name: Optional[str] = None) -> Callable[..., Any]:
    """Wrap a tool function with per-session duplicate suppression.

    On the 2nd+ invocation with identical normalized args, returns a JSON
    string with status="duplicate_call_suppressed" instead of running the
    underlying function. Args are normalized via inspect.signature.bind
    so positional/keyword equivalents collapse to the same key.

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
        history[key] = history.get(key, 0) + 1

        if history[key] > 1:
            return json.dumps(
                {
                    "status": "duplicate_call_suppressed",
                    "tool": tool_name,
                    "args": args_dict,
                    "previous_call_count": history[key] - 1,
                    "guidance": (
                        "TERMINAL: You already called this tool with these exact "
                        "arguments earlier in this session. The prior result is in "
                        "your conversation history — re-read it instead of retrying. "
                        "Do NOT call this tool with the same args again. Either call "
                        "a DIFFERENT tool, change the args, or emit your final "
                        "structured output now."
                    ),
                },
                ensure_ascii=False,
            )

        return fn(*args, **kwargs)

    wrapped._dedup_original = fn
    return wrapped
