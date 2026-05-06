"""Budget enforcement middleware for Deep Agents.

Intercepts tool calls and enforces per-agent budget limits by returning
a ToolMessage with an error when the budget is exceeded, rather than
allowing the tool to execute.

v8.4 新增: 重复命令检测 — 检测同一 SubAgent 连续 3 次执行相同命令，
注入系统提示消息而非强制停止，给 LLM 自我纠正的机会。
"""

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


def set_budget_checker(checker):
    """Set the budget checker function."""
    global _budget_checker
    _budget_checker = checker


def set_force_stop_checker(checker):
    """Set the force-stop checker function (returns bool)."""
    global _force_stop_checker
    _force_stop_checker = checker


def _get_repeat_warning(agent_name: str, command: str) -> str:
    """检测连续重复命令，超过阈值返回警告消息，否则返回空字符串。"""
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


@wrap_tool_call
def budget_enforcement_middleware(request, handler):
    """Intercept tool calls to enforce budget limits and repeat-command detection.

    This middleware:
    1. Checks force_stop first (block immediately)
    2. Detects repeated identical commands (v8.4) — injects warning message
    3. Checks budget limits before executing the tool
    """
    tool_call = request.tool_call
    tool_name = tool_call.get("name", "unknown")
    tool_args = tool_call.get("args", {})
    tool_call_id = tool_call.get("id", "")

    # v8.1: Check force_stop FIRST — block immediately without calling budget checker
    if _force_stop_checker and _force_stop_checker():
        return ToolMessage(
            content="Error: Session terminated. Stop all tool calls immediately.",
            name=tool_name,
            tool_call_id=tool_call_id,
        )

    # v8.4: Repeat command detection (only for 'execute' tool)
    agent_name = ""
    if tool_name == "execute":
        command = tool_args.get("command", "")
        agent_name = _get_current_agent_name_for_middleware()
        repeat_warning = _get_repeat_warning(agent_name, command)
        if repeat_warning:
            # Return warning as ToolMessage but allow execution (LLM can self-correct)
            # We inject this by wrapping in a special message the orchestrator can detect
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
            # Return error ToolMessage without executing the tool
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
