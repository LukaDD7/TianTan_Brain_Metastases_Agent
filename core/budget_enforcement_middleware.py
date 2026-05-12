"""Budget enforcement middleware for Deep Agents.

Intercepts tool calls and enforces per-agent budget limits by returning
a ToolMessage with a guardrail observation when the budget is exceeded,
rather than allowing the tool to execute.

v8.4 新增: 重复命令检测 — 检测同一 SubAgent 连续 3 次执行相同命令，
注入系统提示消息而非强制停止，给 LLM 自我纠正的机会。

v8.5 WP-F 升级: 语义指纹重复检测 — 使用 sha256(tool_name + args_json[:512])
作为命令指纹，跨参数变化识别语义重复。
  ≥ 3 次同指纹 → soft warn (REPEAT_FINGERPRINT_WARNING)
  ≥ 5 次同指纹 → hard fail (REPEAT_LIMIT_EXCEEDED，不实际执行工具)
  escape hatch: MDT_REPEAT_FP_DISABLE=1 退回 v8.4 行为
"""

import hashlib
import json
import os
import re
from typing import Any
from collections import deque
from langchain_core.messages import ToolMessage, SystemMessage
from langchain.agents.middleware.types import wrap_tool_call


# Global reference to the budget checker function (set by interactive_main.py)
_budget_checker = None
_force_stop_checker = None

# v8.4: Per-agent repeat detection
# Tracks last N unique commands per agent_name to detect "stuck in loop" patterns
_REPEAT_HISTORY: dict[str, deque] = {}
_REPEAT_THRESHOLD = 3  # Consecutive identical commands before warning
_MAX_HISTORY_PER_AGENT = 100

# v8.5 WP-F: Per-agent semantic fingerprint counters
# dict[agent_name] -> dict[fingerprint_hex] -> count
_FINGERPRINT_COUNTERS: dict[str, dict[str, int]] = {}
_FP_SOFT_THRESHOLD = 3   # ≥ 3 same fingerprint → soft warn
_FP_HARD_THRESHOLD = 5   # ≥ 5 same fingerprint → hard fail (skip execution)

# v8.5.1: Read-loop guardrail.
# Some models avoid exact fingerprint limits by rereading the same file with
# different limit/offset values. Track by semantic file path instead.
_READ_FILE_COUNTERS: dict[str, dict[str, int]] = {}
_READ_FILE_SOFT_THRESHOLD = 3
_READ_FILE_HARD_THRESHOLD = 5


def set_budget_checker(checker):
    """Set the budget checker function."""
    global _budget_checker
    _budget_checker = checker


def set_force_stop_checker(checker):
    """Set the force-stop checker function (returns bool)."""
    global _force_stop_checker
    _force_stop_checker = checker


def _compute_fingerprint(tool_name: str, tool_args: dict) -> str:
    """Compute semantic fingerprint for a tool call.

    Algorithm (v8.5 WP-F):
      sha256(tool_name + json.dumps(args, sort_keys=True)[:512])

    - sort_keys=True ensures argument order doesn't matter
    - [:512] truncates very long args (e.g. file content) to focus on the
      semantic key (tool + main args), keeping the hash lightweight
    - Returns the full 64-char hex digest; callers use [:8] for display
    """
    args_repr = json.dumps(tool_args, sort_keys=True)[:512]
    raw = tool_name + args_repr
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _get_fingerprint_result(agent_name: str, tool_name: str, tool_args: dict,
                             tool_call_id: str) -> tuple[str, bool]:
    """Check semantic fingerprint counter for this agent + tool call.

    Returns:
        (message, hard_fail)
        - message: non-empty string if a warning or hard-fail should be returned
        - hard_fail: True if the tool must NOT be executed (hard fail path)

    v8.5 WP-F logic:
        ≥ 5 hits → guardrail stop: return REPEAT_LIMIT_EXCEEDED, skip execution
        ≥ 3 hits → soft warn: return REPEAT_FINGERPRINT_WARNING, skip execution
              (the warning itself IS the tool result — agent must change strategy)
        < 3 hits → ("", False) — proceed normally
    """
    if not agent_name:
        return ("", False)

    fp = _compute_fingerprint(tool_name, tool_args)
    short_hash = fp[:8]

    if agent_name not in _FINGERPRINT_COUNTERS:
        _FINGERPRINT_COUNTERS[agent_name] = {}
    counters = _FINGERPRINT_COUNTERS[agent_name]

    count = counters.get(fp, 0) + 1
    counters[fp] = count

    if count >= _FP_HARD_THRESHOLD:
        msg = (
            f"REPEAT_LIMIT_EXCEEDED: fingerprint={short_hash}; tool_name={tool_name}"
        )
        return (msg, True)

    if count >= _FP_SOFT_THRESHOLD:
        msg = (
            f"[REPEAT_FINGERPRINT_WARNING] 你已 {count} 次执行相同命令 "
            f"(fingerprint={short_hash})。\n"
            f"这是浪费预算的信号 — 请：\n"
            f"  (a) 改换工具或换思路\n"
            f"  (b) 直接输出当前结构化结果，由 Orchestrator 处理未验证字段\n"
            f"再重复一次将触发护栏停止，不再实际执行。"
        )
        return (msg, False)

    return ("", False)


def _get_repeat_warning(agent_name: str, command: str) -> str:
    """v8.4 backup: 检测连续重复命令（字符串完全相同），超过阈值返回警告消息，否则返回空字符串。

    This remains as the secondary defense layer (v8.4 behavior).
    Primary defense in v8.5 is the semantic fingerprint check above.
    """
    if not agent_name:
        return ""
    if agent_name not in _REPEAT_HISTORY:
        _REPEAT_HISTORY[agent_name] = deque(maxlen=_MAX_HISTORY_PER_AGENT)
    history = _REPEAT_HISTORY[agent_name]
    history.append(command)
    # Count consecutive occurrences of this command
    consecutive = sum(1 for c in history if c == command)
    if consecutive >= _REPEAT_THRESHOLD:
        return (
            f"⚠️ 系统检测到你正在重复执行相同的命令（已连续 {consecutive} 次相同命令: {command[:80]}）。"
            f"这可能是无效的循环。请遵守系统提示词约束，立即停止重试，"
            f"改用不同策略或标记为 unverified 后继续下一项审计任务。"
        )
    return ""


def _get_noop_execute_guardrail(command: str) -> str:
    """Detect shell commands that add no clinical/evidence information.

    Some models call tools as a substitute for finalizing their answer, e.g.
    `echo "ready_to_output_json"` or `true`. These commands are cheap but can
    trap DeepAgents inside tool-call loops. Return a guardrail observation
    instead of executing them.
    """
    stripped = command.strip()
    if stripped == "true":
        return (
            "NOOP_TOOL_GUARDRAIL_STOP: `true` is not an evidence-gathering command. "
            "Do not call another tool for finalization. Return the required structured JSON now."
        )

    echo_match = re.fullmatch(r"echo\s+(['\"]?)([^'\">|;&]*)\1\s*", stripped)
    if not echo_match:
        return ""

    payload = echo_match.group(2).strip().lower()
    if not payload or re.fullmatch(r"[\{\}\[\]\(\),.:;_-]+", payload):
        return (
            "NOOP_TOOL_GUARDRAIL_STOP: This echo command only emits punctuation "
            "or an empty marker. Do not call another tool for finalization. "
            "return the required structured JSON now."
        )

    noop_markers = (
        "finalizing",
        "tool_called",
        "tool_call",
        "ready_to_output",
        "output_json",
        "extracting_parameters_ready",
        "extracting imaging parameters",
        "prepare_json",
        "ready",
        "ok",
        "done",
    )
    if payload in noop_markers or any(marker in payload for marker in noop_markers):
        return (
            "NOOP_TOOL_GUARDRAIL_STOP: This echo command only signals progress "
            "and produces no clinical evidence. Stop calling tools and return "
            "the required structured JSON now."
        )
    return ""


def _normalize_read_file_path(tool_args: dict) -> str:
    """Return the semantic path for read_file-like tool calls."""
    for key in ("path", "file_path", "filepath"):
        value = tool_args.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _get_read_file_loop_guardrail(agent_name: str, tool_name: str, tool_args: dict) -> str:
    """Detect repeated reads of the same file by one agent.

    Exact tool fingerprints include pagination args such as limit/offset, so a
    looping model can keep reading the same file while technically changing the
    arguments. This guardrail keys on path and tells the agent to stop reading
    once it has enough context to emit a partial structured result.
    """
    if not agent_name or tool_name != "read_file":
        return ""

    path = _normalize_read_file_path(tool_args)
    if not path:
        return ""

    counters = _READ_FILE_COUNTERS.setdefault(agent_name, {})
    count = counters.get(path, 0) + 1
    counters[path] = count

    if count >= _READ_FILE_HARD_THRESHOLD:
        return (
            f"READ_FILE_LOOP_GUARDRAIL_STOP: {agent_name} has read the same file "
            f"{count} times: {path}. Stop reading this file. Return the required "
            "structured JSON now, marking uncertain or unverified fields explicitly."
        )

    if count >= _READ_FILE_SOFT_THRESHOLD:
        return (
            f"[READ_FILE_LOOP_WARNING] You have read the same file {count} times: {path}.\n"
            "Do not paginate or reread it again unless you need a specific unseen line range. "
            "Use the context already gathered and return the required structured JSON."
        )

    return ""


def reset_fingerprint_counters(agent_name: str | None = None) -> None:
    """Reset fingerprint counters. Used in tests and session resets.

    Args:
        agent_name: If given, reset only that agent's counters.
                    If None, reset all agents.
    """
    if agent_name is None:
        _FINGERPRINT_COUNTERS.clear()
        _REPEAT_HISTORY.clear()
        _READ_FILE_COUNTERS.clear()
    else:
        _FINGERPRINT_COUNTERS.pop(agent_name, None)
        _REPEAT_HISTORY.pop(agent_name, None)
        _READ_FILE_COUNTERS.pop(agent_name, None)


@wrap_tool_call
def budget_enforcement_middleware(request, handler):
    """Intercept tool calls to enforce budget limits and repeat-command detection.

    This middleware:
    1. Checks force_stop first (block immediately) — v8.1, unchanged
    2. v8.5 WP-F: Semantic fingerprint repeat detection (primary layer)
       - ≥ 3 same fingerprint → soft warn (inject REPEAT_FINGERPRINT_WARNING)
       - ≥ 5 same fingerprint → hard fail (skip execution, return REPEAT_LIMIT_EXCEEDED)
       - Disabled when MDT_REPEAT_FP_DISABLE=1 (falls back to v8.4 behavior)
    3. v8.4 backup: Detects identical string commands (secondary layer)
    4. Checks budget limits before executing the tool. Budget stops are
       guardrail observations, not tool execution errors.
    """
    tool_call = request.tool_call
    tool_name = tool_call.get("name", "unknown")
    tool_args = tool_call.get("args", {})
    tool_call_id = tool_call.get("id", "")

    # v8.1: Check force_stop FIRST — block immediately without calling budget checker
    if _force_stop_checker and _force_stop_checker():
        return ToolMessage(
            content=(
                "SESSION_GUARDRAIL_STOP: The session has been terminated by the host runtime.\n"
                "This is a safety guardrail observation, not a tool failure. "
                "Do not retry tool calls. Return the required structured JSON with current evidence."
            ),
            name=tool_name,
            tool_call_id=tool_call_id,
        )

    agent_name = _get_current_agent_name_for_middleware()

    read_file_guardrail = _get_read_file_loop_guardrail(agent_name, tool_name, tool_args)
    if read_file_guardrail:
        return ToolMessage(
            content=read_file_guardrail,
            name=tool_name,
            tool_call_id=tool_call_id,
        )

    # v8.5 WP-F: Semantic fingerprint repeat detection (primary layer)
    # escape hatch: MDT_REPEAT_FP_DISABLE=1 → skip fingerprint check, use v8.4 only
    if not os.environ.get("MDT_REPEAT_FP_DISABLE"):
        fp_msg, fp_hard_fail = _get_fingerprint_result(
            agent_name, tool_name, tool_args, tool_call_id
        )
        if fp_msg:
            return ToolMessage(
                content=fp_msg,
                name=tool_name,
                tool_call_id=tool_call_id,
            )
            # Note: both soft warn and hard fail return here.
            # Soft warn: agent receives the warning and should change strategy.
            # Guardrail stop: REPEAT_LIMIT_EXCEEDED — tool is NOT executed.

    # v8.4 backup: Repeat command detection (string-exact, secondary defense layer)
    # Only applies to 'execute' tool (shell commands), as in v8.4
    if tool_name == "execute":
        command = tool_args.get("command", "")
        noop_guardrail = _get_noop_execute_guardrail(command)
        if noop_guardrail:
            return ToolMessage(
                content=noop_guardrail,
                name=tool_name,
                tool_call_id=tool_call_id,
            )
        repeat_warning = _get_repeat_warning(agent_name, command)
        if repeat_warning:
            return ToolMessage(
                content=f"[REPEAT_WARNING]\n{repeat_warning}",
                name=tool_name,
                tool_call_id=tool_call_id,
            )

    # Extract command hint for execute tool
    command_hint = ""
    if tool_name == "execute":
        command_hint = tool_args.get("command", "")

    # Check budget if checker is set
    if _budget_checker:
        budget_err = _budget_checker(tool_name, command_hint)
        if budget_err:
            # Return guardrail ToolMessage without executing the tool
            return ToolMessage(
                content=budget_err,
                name=tool_name,
                tool_call_id=tool_call_id,
            )

    # Budget OK, no repeat warning — execute the tool normally
    return handler(request)


def _get_current_agent_name_for_middleware() -> str:
    """Get current agent name for middleware. Uses ContextVar if available."""
    try:
        from utils.subagent_full_logging import get_current_agent_name
        return get_current_agent_name() or ""
    except Exception:
        return ""
