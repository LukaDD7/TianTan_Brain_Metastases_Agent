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

v8.5 WP-D 扩展：
- SubAgentFullLogger 接受可选 run_dir: Path，优先写入 run_dir/execution_log.jsonl
- log_llm_response 不再截断 content（医学需要完整内容）
- 新增 OTel 对齐的 prompt cache token 字段
- session_start 元数据扩展: git_commit, prompt_versions, si_rules_version
- MDT_LOG_LEGACY=1 退回 v8.4.5 行为的 escape hatch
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


def _console_verbose() -> bool:
    """Whether to print every tool call to the terminal.

    Full-fidelity traces are always written to JSONL/audit files. Terminal
    verbosity is kept off by default because Electron renderers can consume a
    full CPU core when hundreds of agent tool events are streamed live.
    """
    return os.environ.get("MDT_CONSOLE_VERBOSE", "0") == "1"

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
# v8.5 WP-D 辅助函数
# =============================================================================

def _get_git_commit() -> str:
    """读取 HEAD commit hash，失败返回 'unknown'."""
    import subprocess
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=5,
            cwd=str(Path(__file__).resolve().parent.parent)
        )
        if result.returncode == 0:
            return result.stdout.strip()
    except Exception:
        pass
    return "unknown"


def _hash_prompt_texts(prompt_texts: Dict[str, str]) -> Dict[str, str]:
    """对各 SA prompt 文本计算 SHA-256 指纹."""
    import hashlib
    result = {}
    for sa_name, text in prompt_texts.items():
        result[sa_name] = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    return result


def _get_si_rules_version() -> str:
    """从 core/safety_invariants.py 读模块常量 SI_RULES_VERSION，失败给 'v8.4.5'."""
    try:
        import importlib.util
        si_path = Path(__file__).resolve().parent.parent / "core" / "safety_invariants.py"
        spec = importlib.util.spec_from_file_location("safety_invariants", si_path)
        if spec and spec.loader:
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)  # type: ignore[attr-defined]
            ver = getattr(mod, "SI_RULES_VERSION", None) or getattr(mod, "VERSION", None)
            if ver:
                return str(ver)
    except Exception:
        pass
    return "v8.4.5"


def _extract_otel_usage(usage: Dict) -> Dict:
    """从 LangChain usage_metadata 提取 OTel 对齐字段.

    LangChain ChatOpenAI.usage_metadata 结构:
      {
        "input_tokens": int,
        "output_tokens": int,
        "total_tokens": int,
        "input_token_details": {"cache_read": int, "cache_creation": int},
      }
    """
    result: Dict[str, Any] = {}

    # Passthrough standard tokens
    for k in ("input_tokens", "output_tokens", "total_tokens"):
        if k in usage:
            result[f"gen_ai.usage.{k}"] = usage[k]

    # Flatten cache detail sub-dict
    details = usage.get("input_token_details", {})
    if not isinstance(details, dict):
        details = {}
    cache_read = details.get("cache_read", usage.get("cache_read_tokens", 0))
    cache_creation = details.get("cache_creation", usage.get("cache_creation_tokens", 0))
    if cache_read:
        result["gen_ai.usage.cache_read_tokens"] = cache_read
    if cache_creation:
        result["gen_ai.usage.cache_creation_tokens"] = cache_creation

    # Also keep the raw usage for backward compat
    result["_raw_usage"] = usage
    return result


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
        patient_id: Optional[str] = None,
        run_dir: Optional[Path] = None,
        prompt_texts: Optional[Dict[str, str]] = None,
    ):
        self.session_id = session_id
        self.patient_id = patient_id
        self.run_dir = run_dir  # v8.5 WP-D: per-case run directory

        # Legacy mode escape hatch: MDT_LOG_LEGACY=1 -> v8.4.5 behaviour
        self._legacy_mode = os.environ.get("MDT_LOG_LEGACY", "0") == "1"

        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(parents=True, exist_ok=True)

        # 时间戳用于唯一文件名
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_session = session_id.replace('-', '')[:12]
        safe_patient = f"_{patient_id}" if patient_id else ""

        # v8.5 WP-D: per-case log path takes priority when run_dir is provided
        if run_dir and not self._legacy_mode:
            Path(run_dir).mkdir(parents=True, exist_ok=True)
            self.log_file = Path(run_dir) / "execution_log.jsonl"
            self.audit_file = Path(run_dir) / "execution_audit.txt"
            self.agent_index_file = Path(run_dir) / "agent_index.json"
        else:
            # 日志文件路径 (global execution_logs/ fallback / legacy)
            self.log_file = self.log_dir / f"mdt_full_log_{safe_session}{safe_patient}_{timestamp}.jsonl"
            self.audit_file = self.log_dir / f"mdt_audit_{safe_session}{safe_patient}_{timestamp}.txt"
            self.agent_index_file = self.log_dir / f"mdt_agent_index_{safe_session}{safe_patient}_{timestamp}.json"

        self._lock = threading.RLock()
        self._seq = 0
        self._active_agents: Set[str] = set()
        self._agent_call_counts: Dict[str, int] = {}

        # v8.5 WP-D.4.5: extended session metadata
        git_commit = _get_git_commit()
        prompt_versions = _hash_prompt_texts(prompt_texts) if prompt_texts else {}
        si_rules_version = _get_si_rules_version()

        # 会话元信息
        self.meta = {
            "session_id": session_id,
            "patient_id": patient_id,
            "start_time": datetime.now().isoformat(),
            "log_file": str(self.log_file),
            "version": "1.0",
            # v8.5 WP-D.4.5 extended fields
            "git_commit": git_commit,
            "prompt_versions": prompt_versions,
            "si_rules_version": si_rules_version,
        }

        # 初始化索引
        self._agent_index: Dict[str, List[int]] = {}

        self._ensure_log_paths()

        # v8.5 WP-D: cross-case manifest entry (always written to global log_dir)
        self._write_manifest_entry()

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

    def _ensure_log_paths(self) -> None:
        """Ensure log destinations exist before every write.

        Logging must be best-effort but quiet: if run_dir was restored from a
        checkpoint/env marker or recreated after cleanup, the logger should
        repair the directory layout instead of printing repeated write errors.
        """
        self.log_file.parent.mkdir(parents=True, exist_ok=True)
        self.audit_file.parent.mkdir(parents=True, exist_ok=True)
        self.agent_index_file.parent.mkdir(parents=True, exist_ok=True)
        self.log_file.touch(exist_ok=True)

    def _write_log(self, entry: Dict) -> None:
        """线程安全的JSONL写入"""
        with self._lock:
            try:
                self._ensure_log_paths()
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
                self._ensure_log_paths()
                with open(self.audit_file, "a", encoding="utf-8") as f:
                    ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]
                    f.write(f"[{ts}] {text}\n")
            except Exception:
                pass

    def _write_manifest_entry(self) -> None:
        """v8.5 WP-D: 向 execution_logs/ 全局 manifest 追加轻量索引行.

        每 case 一行 JSON，包含 session_id / patient_id / run_dir / log_file 等信息。
        旧 case 不受影响（只追加，不改写）。
        """
        try:
            manifest_file = self.log_dir / "cross_case_manifest.jsonl"
            entry = {
                "type": "manifest_entry",
                "session_id": self.session_id,
                "patient_id": self.patient_id,
                "run_dir": str(self.run_dir) if self.run_dir else None,
                "log_file": str(self.log_file),
                "start_time": datetime.now().isoformat(),
            }
            manifest_file.parent.mkdir(parents=True, exist_ok=True)
            with open(manifest_file, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except Exception:
            pass  # manifest is best-effort, never crash the logger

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
        thinking_preview: Optional[str] = None,
        reasoning_content: Optional[str] = None,
    ) -> None:
        """记录LLM响应 (v8.5 WP-D: 不截断 content；OTel cache token 字段透传)"""
        agent = agent_name or get_current_agent_name()

        # v8.5 WP-D.4.4: OTel-aligned cache token fields from LangChain usage_metadata
        otel_usage = _extract_otel_usage(usage or {})

        # v8.5 WP-D: reasoning_content — mark silent buffering when provider doesn't return it
        if reasoning_content is None and not self._legacy_mode:
            reasoning_content = "<<silently_buffered_by_provider>>"

        entry = {
            "type": "llm_response",
            "seq": self._next_seq(),
            "timestamp": datetime.now().isoformat(),
            "agent_name": agent,
            "role": role,
            "content_length": len(content) if content else 0,
            # v8.5 WP-D: no truncation — medical content requires full fidelity
            "content": content if content else "",
            "reasoning_content": reasoning_content,
            "thinking_preview": thinking_preview if thinking_preview else None,
            "usage": otel_usage,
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
            self._ensure_log_paths()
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

            # v8.5 修复: 动态获取当前活跃的 logger（优先使用实例绑定的，fallback 到全局 ContextVar）
            active_logger = self.logger or get_current_logger()

            # 追踪 SA 工具调用次数（通过共享 relay）
            if agent_name:
                ToolCallLogger._sa_counts_relay[agent_name] = ToolCallLogger._sa_counts_relay.get(agent_name, 0) + 1

            # 构建命令预览（用于 print）
            args_str = str(args)[:80]
            if _console_verbose():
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

                if active_logger:
                    active_logger.log_tool_call(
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
                if active_logger:
                    active_logger.log_tool_call(
                        tool_name=tool_name,
                        arguments={"args": str(args)[:200], "kwargs": str(kwargs)[:200]},
                        result_preview="",
                        duration_ms=duration_ms,
                        agent_name=agent_name,
                        success=False,
                        error=str(e)
                    )
                    active_logger.log_error(str(e), agent_name, type(e).__name__, tb.format_exc())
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
    patient_id: Optional[str] = None,
    run_dir: Optional[Path] = None,
    prompt_texts: Optional[Dict[str, str]] = None,
) -> SubAgentFullLogger:
    """创建全量日志记录器 (v8.5 WP-D: 可选 run_dir 参数)"""
    log_dir = os.path.join(sandbox_dir, "execution_logs")
    return SubAgentFullLogger(
        session_id=session_id,
        log_dir=log_dir,
        patient_id=patient_id,
        run_dir=run_dir,
        prompt_texts=prompt_texts,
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
