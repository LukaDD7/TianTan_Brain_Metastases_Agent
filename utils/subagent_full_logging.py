"""
SubAgent全量日志系统 - 完整实现
=================================

设计目标：
1. 完整记录Orchestrator和所有SubAgent的工具调用、LLM响应、深度思考
2. 线程安全，支持多SubAgent并行执行
3. 低侵入性，不影响现有架构

核心机制：
- ContextVar: 跨协程共享agent上下文
- Middleware: 在before_agent/after_agent注入日志逻辑
- 工具包装: 自动记录所有工具调用
"""

import os
import json
import time
import threading
import functools
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Set
from contextvars import ContextVar, copy_context
from pathlib import Path

# =============================================================================
# 上下文变量 - 跨协程共享agent信息
# =============================================================================

# 当前agent名称
_current_agent_name: ContextVar[str] = ContextVar('current_agent_name', default='orchestrator')

# 当前会话logger
_current_logger: ContextVar[Optional['SubAgentFullLogger']] = ContextVar('current_logger', default=None)

def get_current_agent_name() -> str:
    """获取当前agent名称"""
    return _current_agent_name.get()

def set_current_agent_name(name: str) -> None:
    """设置当前agent名称"""
    _current_agent_name.set(name)

def get_current_logger() -> Optional['SubAgentFullLogger']:
    """获取当前logger"""
    return _current_logger.get()

def set_current_logger(logger: 'SubAgentFullLogger') -> None:
    """设置当前logger"""
    _current_logger.set(logger)


# =============================================================================
# 核心Logger类
# =============================================================================

class SubAgentFullLogger:
    """
    SubAgent全量执行日志记录器 - 支持并行SubAgent

    特性：
    - 线程安全 + 协程安全
    - 每个agent独立的日志流
    - 统一的JSONL输出格式
    - 实时审计日志
    """

    def __init__(
        self,
        session_id: str,
        log_dir: str,
        patient_id: Optional[str] = None
    ):
        self.session_id = session_id
        self.patient_id = patient_id
        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(parents=True, exist_ok=True)

        # 时间戳用于唯一文件名
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_session = session_id.replace('-', '')[:12]
        safe_patient = f"_{patient_id}" if patient_id else ""

        # 日志文件路径
        self.log_file = self.log_dir / f"mdt_full_log_{safe_session}{safe_patient}_{timestamp}.jsonl"
        self.audit_file = self.log_dir / f"mdt_audit_{safe_session}{safe_patient}_{timestamp}.txt"
        self.agent_index_file = self.log_dir / f"mdt_agent_index_{safe_session}{safe_patient}_{timestamp}.json"

        self._lock = threading.RLock()
        self._seq = 0
        self._active_agents: Set[str] = set()
        self._agent_call_counts: Dict[str, int] = {}

        # 会话元信息
        self.meta = {
            "session_id": session_id,
            "patient_id": patient_id,
            "start_time": datetime.now().isoformat(),
            "log_file": str(self.log_file),
            "version": "1.0"
        }

        # 初始化索引
        self._agent_index: Dict[str, List[int]] = {}

        self._write_log({
            "type": "session_start",
            "seq": self._next_seq(),
            **self.meta
        })
        self._write_audit(f"[SESSION START] session={session_id} patient={patient_id}")

    def _next_seq(self) -> int:
        with self._lock:
            self._seq += 1
            return self._seq

    def _write_log(self, entry: Dict) -> None:
        """线程安全的JSONL写入"""
        with self._lock:
            try:
                with open(self.log_file, "a", encoding="utf-8") as f:
                    f.write(json.dumps(entry, ensure_ascii=False) + "\n")

                # 更新索引
                agent = entry.get("agent_name", "orchestrator")
                if agent not in self._agent_index:
                    self._agent_index[agent] = []
                self._agent_index[agent].append(entry.get("seq", 0))

            except Exception as e:
                print(f"[Logger] Write error: {e}")

    def _write_audit(self, text: str) -> None:
        """写入人类可读审计日志"""
        with self._lock:
            try:
                with open(self.audit_file, "a", encoding="utf-8") as f:
                    ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
                    f.write(f"[{ts}] {text}\n")
            except Exception:
                pass

    # -------------------------------------------------------------------------
    # 记录方法
    # -------------------------------------------------------------------------

    def log_agent_start(self, agent_name: str, skills: List[str]) -> None:
        """记录agent开始"""
        with self._lock:
            self._active_agents.add(agent_name)
            self._agent_call_counts[agent_name] = 0

        entry = {
            "type": "agent_start",
            "seq": self._next_seq(),
            "timestamp": datetime.now().isoformat(),
            "agent_name": agent_name,
            "skills": skills,
            "session_id": self.session_id
        }
        self._write_log(entry)
        self._write_audit(f"[{agent_name}] === START (skills: {len(skills)})")

    def log_agent_end(self, agent_name: str, total_calls: int, duration_ms: int) -> None:
        """记录agent结束"""
        with self._lock:
            self._active_agents.discard(agent_name)

        entry = {
            "type": "agent_end",
            "seq": self._next_seq(),
            "timestamp": datetime.now().isoformat(),
            "agent_name": agent_name,
            "total_tool_calls": total_calls,
            "total_duration_ms": duration_ms,
            "session_id": self.session_id
        }
        self._write_log(entry)
        self._write_audit(f"[{agent_name}] === END (calls={total_calls}, time={duration_ms}ms)")

    def log_tool_call(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        result_preview: str,
        duration_ms: int,
        agent_name: Optional[str] = None,
        success: bool = True,
        error: Optional[str] = None
    ) -> None:
        """记录工具调用"""
        agent = agent_name or get_current_agent_name()

        with self._lock:
            self._agent_call_counts[agent] = self._agent_call_counts.get(agent, 0) + 1

        entry = {
            "type": "tool_call",
            "seq": self._next_seq(),
            "timestamp": datetime.now().isoformat(),
            "agent_name": agent,
            "tool_name": tool_name,
            "arguments_preview": self._truncate_dict(arguments),
            "result_preview": result_preview[:500] if result_preview else "",
            "duration_ms": duration_ms,
            "success": success,
            "error": error,
            "session_id": self.session_id
        }
        self._write_log(entry)

        status = "OK" if success else f"ERROR: {error}"
        self._write_audit(f"[{agent}] TOOL: {tool_name} ({duration_ms}ms) {status}")

    def log_llm_response(
        self,
        content: str,
        agent_name: Optional[str] = None,
        role: str = "assistant",
        usage: Optional[Dict] = None,
        thinking_preview: Optional[str] = None
    ) -> None:
        """记录LLM响应"""
        agent = agent_name or get_current_agent_name()

        entry = {
            "type": "llm_response",
            "seq": self._next_seq(),
            "timestamp": datetime.now().isoformat(),
            "agent_name": agent,
            "role": role,
            "content_length": len(content),
            "content_preview": content[:300] if content else "",
            "thinking_preview": thinking_preview[:300] if thinking_preview else None,
            "usage": usage or {},
            "session_id": self.session_id
        }
        self._write_log(entry)

    def log_thinking(self, content: str, thinking_type: str = "general") -> None:
        """记录深度思考"""
        agent = get_current_agent_name()

        entry = {
            "type": "thinking",
            "seq": self._next_seq(),
            "timestamp": datetime.now().isoformat(),
            "agent_name": agent,
            "thinking_type": thinking_type,
            "content": content[:2000],  # 限制长度
            "session_id": self.session_id
        }
        self._write_log(entry)

    def log_error(
        self,
        message: str,
        agent_name: Optional[str] = None,
        error_type: str = "error",
        traceback: str = ""
    ) -> None:
        """记录错误"""
        agent = agent_name or get_current_agent_name()

        entry = {
            "type": "error",
            "seq": self._next_seq(),
            "timestamp": datetime.now().isoformat(),
            "agent_name": agent,
            "error_type": error_type,
            "message": message,
            "traceback": traceback[:1000] if traceback else "",
            "session_id": self.session_id
        }
        self._write_log(entry)
        self._write_audit(f"[{agent}] ERROR: {error_type} - {message[:100]}")

    def log_user_input(self, content: str, patient_id: Optional[str] = None) -> None:
        """记录用户输入"""
        entry = {
            "type": "user_input",
            "seq": self._next_seq(),
            "timestamp": datetime.now().isoformat(),
            "patient_id": patient_id or self.patient_id,
            "content_length": len(content),
            "content_preview": content[:500] if content else "",
            "session_id": self.session_id
        }
        self._write_log(entry)
        self._write_audit(f"[USER] Input: {content[:80]}...")

    # -------------------------------------------------------------------------
    # 辅助方法
    # -------------------------------------------------------------------------

    def _truncate_dict(self, d: Dict, max_val_len: int = 200) -> Dict:
        """截断字典值"""
        result = {}
        for k, v in d.items():
            if isinstance(v, str):
                result[k] = v[:max_val_len] + ("..." if len(v) > max_val_len else "")
            elif isinstance(v, dict):
                result[k] = self._truncate_dict(v, max_val_len)
            elif isinstance(v, list):
                result[k] = f"[list of {len(v)} items]"
            else:
                result[k] = str(v)[:max_val_len]
        return result

    def get_agent_stats(self) -> Dict[str, Dict]:
        """获取各agent统计"""
        with self._lock:
            return {
                "active_agents": list(self._active_agents),
                "call_counts": dict(self._agent_call_counts),
                "total_sequences": self._seq
            }

    def finalize(self) -> Dict[str, Any]:
        """完成日志会话"""
        summary = {
            **self.meta,
            "end_time": datetime.now().isoformat(),
            "total_sequences": self._seq,
            "log_file": str(self.log_file),
            "audit_file": str(self.audit_file),
            "stats": self.get_agent_stats()
        }

        self._write_log({
            "type": "session_end",
            "seq": self._next_seq(),
            **summary
        })
        self._write_audit(f"[SESSION END] total_seq={self._seq}")

        # 保存索引文件
        try:
            with open(self.agent_index_file, "w", encoding="utf-8") as f:
                json.dump({
                    "meta": self.meta,
                    "agent_index": self._agent_index,
                    "stats": self.get_agent_stats()
                }, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

        return summary


# =============================================================================
# 工具包装器 - 自动记录工具调用
# =============================================================================

class ToolCallLogger:
    """工具调用包装器，自动记录所有调用，同时通过共享 relay 追踪调用次数"""

    # 模块级共享 relay：agent_name → tool call count
    _sa_counts_relay: dict[str, int] = {}

    def __init__(self, logger: SubAgentFullLogger):
        self.logger = logger
        self._timers: Dict[str, float] = {}

    def set_relay(self, relay: dict) -> None:
        """注入共享计数器 relay（由 interactive_main.py 传入）"""
        ToolCallLogger._sa_counts_relay = relay

    def wrap(self, func: Callable) -> Callable:
        """包装工具函数，同时打印终端输出（实时透明化）"""
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            agent_name = get_current_agent_name()
            tool_name = getattr(func, '__name__', 'unknown')
            start_time = time.time()

            # 追踪 SA 工具调用次数（通过共享 relay）
            if agent_name:
                ToolCallLogger._sa_counts_relay[agent_name] = ToolCallLogger._sa_counts_relay.get(agent_name, 0) + 1

            # 构建命令预览（用于 print）
            args_str = str(args)[:80]
            print(f"  ⚙️  [{agent_name}] {tool_name} ← {args_str}", flush=True)

            try:
                result = func(*args, **kwargs)
                duration_ms = int((time.time() - start_time) * 1000)

                # 生成结果预览
                if isinstance(result, dict):
                    preview = json.dumps(result, ensure_ascii=False)[:500]
                elif isinstance(result, str):
                    preview = result[:500]
                else:
                    preview = str(result)[:200]

                self.logger.log_tool_call(
                    tool_name=tool_name,
                    arguments={"args": str(args)[:200], "kwargs": str(kwargs)[:200]},
                    result_preview=preview,
                    duration_ms=duration_ms,
                    agent_name=agent_name,
                    success=True
                )

                return result

            except Exception as e:
                duration_ms = int((time.time() - start_time) * 1000)
                import traceback as tb
                self.logger.log_tool_call(
                    tool_name=tool_name,
                    arguments={"args": str(args)[:200], "kwargs": str(kwargs)[:200]},
                    result_preview="",
                    duration_ms=duration_ms,
                    agent_name=agent_name,
                    success=False,
                    error=str(e)
                )
                self.logger.log_error(str(e), agent_name, type(e).__name__, tb.format_exc())
                raise

        return wrapper

    def wrap_base_tool(self, tool) -> Any:
        """包装langchain BaseTool"""
        if not hasattr(tool, 'func') or not hasattr(tool, 'name'):
            return tool

        original_func = tool.func
        wrapped_func = self.wrap(original_func)
        tool_name = tool.name

        # 创建包装后的tool (保留原tool的所有属性)
        from langchain_core.tools import StructuredTool

        wrapped_tool = StructuredTool.from_function(
            func=wrapped_func,
            name=tool_name,
            description=tool.description,
            args_schema=tool.args_schema if hasattr(tool, 'args_schema') else None,
            return_direct=tool.return_direct if hasattr(tool, 'return_direct') else False,
            coroutine=getattr(tool, 'coroutine', None),
        )
        return wrapped_tool


def wrap_tools_for_agent(
    tools: List[Any],
    logger: SubAgentFullLogger,
    agent_name: str
) -> List[Any]:
    """为指定agent包装工具集"""
    tool_logger = ToolCallLogger(logger)

    # 设置agent上下文
    set_current_agent_name(agent_name)

    wrapped = []
    for tool in tools:
        if hasattr(tool, 'name') and hasattr(tool, 'func'):
            wrapped.append(tool_logger.wrap_base_tool(tool))
        elif callable(tool):
            wrapped.append(tool_logger.wrap(tool))
        else:
            wrapped.append(tool)

    return wrapped


# =============================================================================
# 便捷函数
# =============================================================================

def create_full_logger(
    session_id: str,
    sandbox_dir: str,
    patient_id: Optional[str] = None
) -> SubAgentFullLogger:
    """创建全量日志记录器"""
    log_dir = os.path.join(sandbox_dir, "execution_logs")
    return SubAgentFullLogger(
        session_id=session_id,
        log_dir=log_dir,
        patient_id=patient_id
    )


def generate_audit_report(log_file: str) -> str:
    """从日志文件生成人类可读审计报告"""
    entries = []
    try:
        with open(log_file, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    entries.append(json.loads(line))
    except FileNotFoundError:
        return f"Log file not found: {log_file}"

    lines = [
        "=" * 70,
        "MDT全量执行审计报告",
        "=" * 70,
        f"日志文件: {log_file}",
        f"总记录数: {len(entries)}",
        ""
    ]

    # 按agent分组统计
    agent_stats: Dict[str, Dict] = {}
    for e in entries:
        agent = e.get("agent_name", "unknown")
        if agent not in agent_stats:
            agent_stats[agent] = {"start": None, "end": None, "calls": [], "errors": 0}

        if e.get("type") == "agent_start":
            agent_stats[agent]["start"] = e.get("timestamp")
        elif e.get("type") == "agent_end":
            agent_stats[agent]["end"] = e.get("timestamp")
            agent_stats[agent]["total_calls"] = e.get("total_tool_calls", 0)
            agent_stats[agent]["total_duration"] = e.get("total_duration_ms", 0)
        elif e.get("type") == "tool_call":
            agent_stats[agent]["calls"].append(e)
        elif e.get("type") == "error":
            agent_stats[agent]["errors"] += 1

    # 输出每个agent的统计
    for agent, stats in sorted(agent_stats.items()):
        lines.append(f"\n## {agent}")
        lines.append(f"  开始: {stats.get('start', 'N/A')}")
        lines.append(f"  结束: {stats.get('end', 'N/A')}")
        lines.append(f"  工具调用次数: {stats.get('total_calls', len(stats.get('calls', [])))}")
        lines.append(f"  总耗时: {stats.get('total_duration', 0)} ms")
        lines.append(f"  错误次数: {stats.get('errors', 0)}")

        if stats.get("calls"):
            lines.append("  工具调用详情:")
            for call in stats["calls"][:10]:  # 最多显示10个
                status = "OK" if call.get("success") else f"ERROR: {call.get('error')}"
                lines.append(f"    - {call.get('tool_name')} ({call.get('duration_ms', 0)}ms) {status}")
            if len(stats["calls"]) > 10:
                lines.append(f"    ... 还有 {len(stats['calls']) - 10} 次调用")

    lines.append("\n" + "=" * 70)
    return "\n".join(lines)
