#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
TianTan Brain Metastases MDT Agent - Interactive Main Entry (v7.1 Adaptive MDT)

架构核心变更 (v6.0 → v7.1)：
1. 新增 Triage Gate SubAgent：自适应复杂度路由，动态决定召集哪些专科 SA (WS-1)
2. 冲突量化：KDP 投票 + Cohen's κ + Kendall's W 统计 (WS-2)
3. 结构化辩论：complex 病例触发 SA 间 Round-Robin 辩论 (WS-6)
4. 不确定性量化：CitedClaim 级 confidence + decision_confidence 字段 (WS-4)
5. 安全不变量：15 条形式化规则在 submit_mdt_report 前强制检查 (WS-5)
6. 自进化引擎：可进化仲裁权重 + 经验库 (WS-7)
7. Episodic Memory：SQLite FTS5 跨会话语义检索
"""

import os
import sys
import uuid
import json
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Optional, Dict, Any, List, Tuple

# WP-6: 最早检测 runtime，后续 import 守卫依赖此值
_MDT_RUNTIME = os.environ.get("MDT_RUNTIME", "deepagents")
if "--runtime" in sys.argv:
    _rt_idx = sys.argv.index("--runtime")
    if _rt_idx + 1 < len(sys.argv):
        _MDT_RUNTIME = sys.argv[_rt_idx + 1]
_REQUESTED_MDT_RUNTIME = _MDT_RUNTIME
if _MDT_RUNTIME == "phase-runner":
    # v8.5 rollback: keep DeepAgents as the production runtime. PhaseRunner files
    # have been removed/quarantined because clinical evidence/tool parity was
    # incomplete. Keep the CLI flag non-fatal by falling back to DeepAgents.
    _MDT_RUNTIME = "deepagents"


def _hard_exit_after_interrupt(code: int = 130) -> None:
    """Terminate the CLI process after Ctrl+C.

    DeepAgents/LangGraph may keep non-daemon worker threads alive after the
    main stream is interrupted. A plain `break`/`sys.exit()` can leave an orphan
    Python process spinning at high CPU. For this interactive clinical harness,
    Ctrl+C means "stop this run now", so the safest behavior is to flush stdout
    and exit the process boundary.
    """
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    finally:
        if os.environ.get("MDT_HARD_EXIT_ON_INTERRUPT", "1") == "1":
            os._exit(code)
        raise SystemExit(code)


def _console_verbose() -> bool:
    """Print detailed live tool events to the terminal only when requested."""
    return os.environ.get("MDT_CONSOLE_VERBOSE", "0") == "1"


def _stream_orchestrator_tokens() -> bool:
    """Token-level terminal streaming can be expensive in Electron terminals."""
    return os.environ.get("MDT_STREAM_ORCHESTRATOR_TOKENS", "0") == "1"


def _stream_messages_mode() -> bool:
    """v8.5.3 (F3, R3): 默认只订阅 updates，避免 LangGraph 双路 chunk 派发开销。

    详见 docs/ROOT_CAUSE_HANG_AND_CPU.md §R3。仅当显式调试 token 流时打开。"""
    return (
        os.environ.get("MDT_STREAM_MESSAGES", "0") == "1"
        or _stream_orchestrator_tokens()
    )


def _build_stream_modes() -> list:
    return ["updates", "messages"] if _stream_messages_mode() else ["updates"]

try:
    from deepagents import create_deep_agent
    from deepagents.backends import CompositeBackend, FilesystemBackend, LocalShellBackend, StoreBackend
    _DEEPAGENTS_AVAILABLE = True
except ImportError:
    create_deep_agent = None  # type: ignore[assignment]
    CompositeBackend = FilesystemBackend = LocalShellBackend = StoreBackend = None  # type: ignore[assignment,misc]
    _DEEPAGENTS_AVAILABLE = False
try:
    from langgraph.checkpoint.memory import MemorySaver
    from langgraph.store.memory import InMemoryStore
    from langchain.tools import tool
    from langchain_core.callbacks import BaseCallbackHandler
    _LANGGRAPH_AVAILABLE = True
except ImportError:
    MemorySaver = InMemoryStore = BaseCallbackHandler = None  # type: ignore[assignment,misc]
    _LANGGRAPH_AVAILABLE = False
    def tool(func=None, **kwargs):  # type: ignore[misc]
        """No-op fallback when langchain is not installed."""
        if func is not None:
            return func
        return lambda f: f

# v8.1: Budget enforcement middleware (langchain dependency guarded for import-time robustness)
try:
    from core.budget_enforcement_middleware import set_budget_checker, set_force_stop_checker, budget_enforcement_middleware
    from utils.llm_factory import get_brain_client_langchain, get_subagent_client_langchain
except ImportError:
    set_budget_checker = set_force_stop_checker = budget_enforcement_middleware = None  # type: ignore[assignment]
    get_brain_client_langchain = get_subagent_client_langchain = None  # type: ignore[assignment]
from config import (
    SUBAGENT_MODEL_NAME, AUDITOR_EGR_THRESHOLD, AUDITOR_MAX_RETRY,
    MAX_TOOL_CALLS_PER_AGENT, MAX_TOOL_CALLS_DEFAULT, MAX_IMAGES_PER_AGENT,
    VLM_MODEL_NAME, COMPLEXITY_BUDGET_MULTIPLIER, COMPLEXITY_BUDGET_DEFAULT,
    MAX_DEBATE_ROUNDS,
)

# SubAgent全量日志支持
from utils.subagent_full_logging import (
    create_full_logger,
    wrap_tools_for_agent,
    set_current_logger,
    get_current_logger,
    set_current_agent_name,
    get_current_agent_name,
    generate_audit_report,
)

# 路径常量（提前定义，logger 初始化依赖 SANDBOX_DIR）
PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
SKILLS_DIR = os.path.join(PROJECT_ROOT, "skills")
SANDBOX_DIR = os.path.join(PROJECT_ROOT, "workspace", "sandbox")

# 全局SubAgent日志器 (v8.5 WP-D.4.1: lazy init，仅在 __main__ 创建，避免 import 产生 init 垃圾文件)
# MDT_LOG_LEGACY=1 可退回 v8.4.5 行为（模块级立即初始化）
if os.environ.get("MDT_LOG_LEGACY", "0") == "1":
    _subagent_full_logger = create_full_logger(
        session_id="init",
        sandbox_dir=SANDBOX_DIR,
    )
else:
    _subagent_full_logger: Optional[Any] = None  # lazy, created in __main__

# Import SubAgent system prompts (guarded: only needed for DeepAgents path)
try:
    from agents.orchestrator_prompt import ORCHESTRATOR_SYSTEM_PROMPT
    from agents.imaging_prompt import IMAGING_SYSTEM_PROMPT
    from agents.primary_oncology_prompt import PRIMARY_ONCOLOGY_SYSTEM_PROMPT
    from agents.neurosurgery_prompt import NEUROSURGERY_SYSTEM_PROMPT
    from agents.radiation_prompt import RADIATION_SYSTEM_PROMPT
    from agents.molecular_pathology_prompt import MOLECULAR_PATHOLOGY_SYSTEM_PROMPT
    from agents.auditor_prompt import AUDITOR_SYSTEM_PROMPT
except ImportError:
    ORCHESTRATOR_SYSTEM_PROMPT = IMAGING_SYSTEM_PROMPT = PRIMARY_ONCOLOGY_SYSTEM_PROMPT = ""  # type: ignore[assignment]
    NEUROSURGERY_SYSTEM_PROMPT = RADIATION_SYSTEM_PROMPT = MOLECULAR_PATHOLOGY_SYSTEM_PROMPT = ""  # type: ignore[assignment]
    AUDITOR_SYSTEM_PROMPT = ""  # type: ignore[assignment]
from agents.triage_prompt import TRIAGE_SYSTEM_PROMPT  # v7.0 WS-1

# Import v7.0 Schemas
from schemas.v6_expert_schemas import (
    ImagingOutput, PrimaryOncologyOutput, NeurosurgeryOutput,
    RadiationOutput, MolecularOutput, AuditorOutput
)
from schemas.triage_schema import TriageOutput  # v7.0 WS-1

# v8.5 WP-B: Schema 治理工具（H1.a ToolStrategy + H1.b SA 出口验证）
from core.schema_utils import make_tool_strategy, safe_validate, attach_warnings
from utils.run_dir import get_active_run_dir, create_run_dir, set_active_run_dir

# Import v7.0 Core Modules
from core.safety_invariants import run_safety_check  # v7.0 WS-5
# v8.5 WP-E: Streaming guardrail runner (Phase 1.5 fail-fast)
try:
    from core.guardrail_runner import run_streaming as _guardrail_run_streaming  # type: ignore
    _GUARDRAIL_AVAILABLE = True
except ImportError:
    _GUARDRAIL_AVAILABLE = False
    _guardrail_run_streaming = None  # type: ignore
from core.arbitration_weights import load_weights     # v7.0 WS-7
from core.claim_verifier import verify_batch, BatchVerificationResult  # v8.2 P2.2
from tools.audit_sampler import HIGH_RISK_CLAIM_TYPES  # v8.2 P2.2

# =============================================================================
# 注册 DashScope/Qwen 模型 Profile（让 deepagents 知道如何初始化 qwen 模型）
# =============================================================================
try:
    from deepagents.profiles import _register_harness_profile, _HarnessProfile
except ImportError:
    _register_harness_profile = _HarnessProfile = None  # type: ignore[assignment,misc]
import config as _config

if _DEEPAGENTS_AVAILABLE and _register_harness_profile and _HarnessProfile:
    _register_harness_profile("qwen3.6-plus", _HarnessProfile(
        init_kwargs_factory=lambda: {
            "model_provider": "openai",
            **{"base_url": _config.BRAIN_BASE_URL, "api_key": _config.BRAIN_API_KEY},
        }
    ))
    # v8.0: DeepSeek V4 模型 Profile 注册
    if _config.DEEPSEEK_API_KEY:
        _register_harness_profile("deepseek-v4-flash", _HarnessProfile(
            init_kwargs_factory=lambda: {
                "model_provider": "openai",
                **{"base_url": _config.DEEPSEEK_BASE_URL, "api_key": _config.DEEPSEEK_API_KEY},
            }
        ))
        _register_harness_profile("deepseek-v4-pro", _HarnessProfile(
            init_kwargs_factory=lambda: {
                "model_provider": "openai",
                **{"base_url": _config.DEEPSEEK_BASE_URL, "api_key": _config.DEEPSEEK_API_KEY},
            }
        ))

# =============================================================================
# 配置常量
# =============================================================================

ANALYSIS_OUTPUT_DIR = os.path.join(PROJECT_ROOT, "workspace", "analysis_output")
EXECUTION_LOGS_DIR = os.path.join(SANDBOX_DIR, "execution_logs")

# 自动获取Agent System版本号
try:
    _AGENT_SYSTEM_VERSION = f"v8.0_{deepagents.__version__}"
except (NameError, AttributeError):
    _AGENT_SYSTEM_VERSION = "v8.0_unknown"

os.makedirs(SANDBOX_DIR, exist_ok=True)
os.makedirs(ANALYSIS_OUTPUT_DIR, exist_ok=True)
os.makedirs(EXECUTION_LOGS_DIR, exist_ok=True)
os.environ["SANDBOX_ROOT"] = SANDBOX_DIR

# --- 工具调用次数上限（防止异常循环烧光预算）---
# 所有工具调用（execute/read_file/analyze_image）都计数，达到上限后拒绝执行
MAX_TOOL_CALLS_PER_RUN = 1000  # 全局 Session 级上限（复杂肿瘤病例需要更多 Refinement 轮次）
_tool_call_count = 0           # 当前 run 的累计计数（Session级别）

# v8.0: per-Agent 工具调用计数（每次 task() 委派重置）
_agent_tool_counts: Dict[str, int] = {}
_agent_image_counts: Dict[str, int] = {}
_agent_image_approved: Dict[str, bool] = {}  # 用户已批准超限的 Agent
_agent_tool_approved: Dict[str, bool] = {}   # 用户已批准超限的 Agent（工具调用）
_current_agent_name: Optional[str] = None
_sa_start_times: Dict[str, float] = {}    # SA 开始时间（用于计算耗时）

_force_stop = False                     # 全局强制停止标志（触发后终止流）
_global_tool_approved: bool = False   # 全局工具调用预算超限用户已批准标志
_report_submitted = False             # submit_mdt_report 成功时置 True，主循环读取后重置

# v8.5 WP-E: per-run SA output accumulator for streaming guardrail (Phase 1.5)
_streaming_sa_outputs: Dict[str, Any] = {}   # agent_name → sa_data dict
_script_call_history: Dict[Tuple[str, str], int] = {}  # (agent_name, script_name) → count
_recent_script_calls: List[Tuple[str, str]] = []        # reserved for future diagnostics


# =============================================================================
# v8.5.3 (F5, R-monitoring): Heartbeat Watchdog
# 因为终端默认不打印 token 流（避免 R1/R3 卡死），需要一个心跳让用户知道系统活着；
# 一旦 SA invoke 长时间无事件，watchdog 也会输出，方便用户决定是否 Ctrl+C。
# =============================================================================

import threading as _threading

_HEARTBEAT_INTERVAL_S = float(os.environ.get("MDT_HEARTBEAT_INTERVAL", "10"))
_heartbeat_state = {
    "last_event_ts": time.time(),
    "last_event_desc": "init",
    "stop": False,
}
_heartbeat_lock = _threading.Lock()


def _heartbeat_touch(desc: str) -> None:
    with _heartbeat_lock:
        _heartbeat_state["last_event_ts"] = time.time()
        _heartbeat_state["last_event_desc"] = desc


def _heartbeat_loop():
    while not _heartbeat_state["stop"]:
        time.sleep(_HEARTBEAT_INTERVAL_S)
        try:
            with _heartbeat_lock:
                idle = time.time() - _heartbeat_state["last_event_ts"]
                desc = _heartbeat_state["last_event_desc"]
            if idle >= _HEARTBEAT_INTERVAL_S:
                active = _current_agent_name or "orchestrator"
                print(
                    f"  ⏱  [heartbeat] active={active} idle={idle:.0f}s "
                    f"last={desc} (Ctrl+C 可终止；完整日志见 run_dir/execution_log.jsonl)",
                    flush=True,
                )
        except Exception:
            pass


_heartbeat_thread = _threading.Thread(
    target=_heartbeat_loop, name="mdt-heartbeat", daemon=True
)
_heartbeat_thread.start()


# =============================================================================
# v8.5.3 (F10, R8): 终端节流写入器
# Electron Renderer (Antigravity / Codex Helper) 每段 ANSI 输出都触发 ANSI 解析 +
# 文本回流 + virtual DOM diff，长会诊累计可让 Renderer 进程吃 30-60% CPU。
# 节流到固定 200ms / 一次合并 flush，紧急路径 (Ctrl+C / GUARDRAIL) 仍立即 flush。
#
# 默认关闭 (MDT_TERM_THROTTLE=0)；手动开启: MDT_TERM_THROTTLE=1
# =============================================================================

_TERM_THROTTLE = os.environ.get("MDT_TERM_THROTTLE", "0") == "1"
_TERM_FLUSH_MS = int(os.environ.get("MDT_TERM_FLUSH_MS", "200"))
_term_buf: list[str] = []
_term_lock = _threading.Lock()
_term_state = {"stop": False}


def term_print(text: str = "", end: str = "\n", flush: bool = False) -> None:
    """节流 print：批量合并 + 200ms flush。flush=True 立即清空。

    在节流关闭时直接走 builtin print。"""
    if not _TERM_THROTTLE:
        print(text, end=end, flush=flush)
        return
    line = (text or "") + (end or "")
    with _term_lock:
        _term_buf.append(line)
        if flush:
            out = "".join(_term_buf)
            _term_buf.clear()
        else:
            out = None
    if out is not None:
        try:
            import sys as _sys
            _sys.stdout.write(out)
            _sys.stdout.flush()
        except Exception:
            pass


def _term_flush_now() -> None:
    """供 Ctrl+C / 紧急路径调用，立即把缓冲全部刷出。"""
    if not _TERM_THROTTLE:
        return
    with _term_lock:
        if not _term_buf:
            return
        out = "".join(_term_buf)
        _term_buf.clear()
    try:
        import sys as _sys
        _sys.stdout.write(out)
        _sys.stdout.flush()
    except Exception:
        pass


def _term_flusher_loop() -> None:
    interval = max(_TERM_FLUSH_MS, 50) / 1000.0
    while not _term_state["stop"]:
        time.sleep(interval)
        _term_flush_now()


if _TERM_THROTTLE:
    _threading.Thread(
        target=_term_flusher_loop, name="mdt-term-flusher", daemon=True
    ).start()

# v8.2 P2: 基于病例复杂度的动态预算
_current_case_complexity: str = COMPLEXITY_BUDGET_DEFAULT  # 当前病例复杂度（默认 moderate）


def _get_effective_budget(agent_name: str, complexity: str = None) -> int:
    """根据 agent 名称和复杂度返回有效预算。"""
    if complexity is None:
        complexity = _current_case_complexity
    base = MAX_TOOL_CALLS_PER_AGENT.get(agent_name, MAX_TOOL_CALLS_DEFAULT)
    multiplier = COMPLEXITY_BUDGET_MULTIPLIER.get(complexity, 1.0)
    return int(base * multiplier)


def _set_case_complexity(complexity: str) -> bool:
    """设置当前病例复杂度。"""
    global _current_case_complexity
    if complexity in COMPLEXITY_BUDGET_MULTIPLIER:
        _current_case_complexity = complexity
        print(f"\n📊 [复杂度检测] 病例复杂度: {complexity} "
              f"(预算乘数: {COMPLEXITY_BUDGET_MULTIPLIER[complexity]}x)", flush=True)
        return True
    return False


def _parse_triage_complexity(json_output: str) -> str:
    """从 Triage Gate 的 JSON 输出中解析 complexity 字段。"""
    try:
        triage_data = _extract_json_object(json_output) or {}
        complexity = triage_data.get("complexity_level") or triage_data.get("complexity", COMPLEXITY_BUDGET_DEFAULT)
        complexity = complexity.lower().strip()
        if complexity not in COMPLEXITY_BUDGET_MULTIPLIER:
            complexity = COMPLEXITY_BUDGET_DEFAULT
        return complexity
    except (json.JSONDecodeError, Exception):
        return COMPLEXITY_BUDGET_DEFAULT


def _extract_json_object(text: str) -> Optional[Dict[str, Any]]:
    """从 LLM/tool 文本中提取第一个 JSON object。

    并行 task 返回有时会带前后缀或 Markdown code fence，不能只判断
    content.strip().startswith("{")，否则 SA 输出不会落盘。

    实测说明 (2026-05-10)：曾尝试用 raw_decode(s, idx) 偏移替代切片（v8.5.3 F2），
    但 CPython 的 JSON decoder 在带 idx 进入大字符串时反而比切片版本慢 20×（295KB
    输入: 切片 58ms / 偏移 1141ms）。维持切片实现。R2 不是主要 CPU 来源；真正瓶颈
    在 LangChain AIMessageChunk 合并 (R1) 与 stream_mode 双订阅 (R3)。
    """
    if not text:
        return None
    decoder = json.JSONDecoder()
    stripped = text.strip()
    for start in [0] + [i for i, ch in enumerate(stripped) if ch == "{"]:
        if start >= len(stripped) or stripped[start] != "{":
            continue
        try:
            obj, _ = decoder.raw_decode(stripped[start:])
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def _set_current_agent(agent_name: Optional[str]):
    """设置当前活跃的 SubAgent 名称（在 task() 委派时调用）
    v8.5 WP-D.4.3: 同时 hook log_agent_start（仅在非 None 且 logger 已初始化时）
    """
    global _current_agent_name
    if agent_name and agent_name != _current_agent_name:
        _current_agent_name = agent_name
        _agent_tool_counts[agent_name] = 0
        _agent_image_counts[agent_name] = 0
        _agent_image_approved[agent_name] = False
        for key in list(_script_call_history):
            if isinstance(key, tuple) and key[0] == agent_name:
                _script_call_history.pop(key, None)
        # v8.3: 同步到 ContextVar（供 ToolCallLogger 使用）
        set_current_agent_name(agent_name)
        # v8.5 WP-D.4.3: log_agent_start hook
        if _subagent_full_logger is not None:
            _subagent_full_logger.log_agent_start(agent_name, skills=[])
    elif agent_name is None:
        _current_agent_name = agent_name
    elif agent_name == _current_agent_name:
        # 同一 agent，不需要重置计数器，但同步 ContextVar
        pass


def _normalize_command(cmd: str) -> str:
    """提取命令的核心部分用于重复比较。
    去掉 Python 解释器路径前缀，只保留脚本名 + 参数。
    对于非 Python 命令，去掉绝对路径前缀，保留命令名 + 相对路径 + 参数。

    例1: '/usr/bin/python /skills/pubmed/scripts/search_pubmed.py --query "xxx"'
      → 'search_pubmed.py --query "xxx"'
    例2: 'ls -la "/media/.../project/Guidelines/file.txt"'
      → 'ls -la Guidelines/file.txt'
    """
    import re
    # 去掉 Python 解释器路径 (python / python3 / /path/to/python)
    cmd = re.sub(r'^[^\s]*python[0-9.]*\s+', '', cmd.strip())
    # 去掉目录前缀，只保留脚本文件名
    cmd = re.sub(r'^.*/scripts/', 'scripts/', cmd)
    cmd = re.sub(r'^.*/skills/', 'skills/', cmd)
    # 对于非 Python 命令 (ls, cat, head, wc 等)，去掉项目根目录绝对路径
    # Normalize paths: replace PROJECT_ROOT with empty string to shorten commands in logs/hashes
    cmd = cmd.replace(PROJECT_ROOT + '/', '')
    # 去掉续行符
    cmd = cmd.replace('\\\n', ' ').replace('\\\r\n', ' ')
    # 压缩多余空格
    cmd = re.sub(r'\s+', ' ', cmd).strip()
    return cmd


def is_force_stopped() -> bool:
    """Check if session is force-stopped. Used by middleware to block without incrementing counters."""
    return _force_stop


def _hash_command_hint(command: str) -> str:
    """提取命令中的关键参数部分用于去重。

    只保留有意义的变化参数（基因名、药物名等），丢弃随机变化的部分。
    例如：
      'python query_oncokb.py --gene EGFR --alteration 19del --tumor-type NSCLC'
        → 'gene=EGFR|alteration=19del'
      'python query_oncokb.py --gene EGFR --alteration T790M --tumor-type NSCLC'
        → 'gene=EGFR|alteration=T790M'
      'python query_oncokb.py --gene ALK --alteration EML4-ALK --tumor-type NSCLC'
        → 'gene=ALK|alteration=EML4-ALK'

    这样连续查询不同靶点时不会触发误判。
    """
    import re
    # 只提取关键参数：--gene / --alteration / --drug / --mutation 等
    key_params = {}
    for pattern, key in [
        (r'--gene\s+(\S+)', 'gene'),
        (r'--alteration\s+(\S+)', 'alteration'),
        (r'--drug\s+(\S+)', 'drug'),
        (r'--mutation\s+(\S+)', 'mutation'),
        (r'--query\s+["\'](.+?)["\']', 'query'),
    ]:
        m = re.search(pattern, command)
        if m:
            key_params[key] = m.group(1)
    if not key_params:
        # 没有关键参数时，用整个参数部分（包含随机种子的查询等）
        cmd = re.sub(r'^[^\s]*python[0-9.]*\s+[^\s]+\s+', '', command.strip())
        params = re.sub(r'\s+--?\w+\s+[a-zA-Z0-9_\-]+\s*$', '', cmd)
        return params[:80]
    return '|'.join(f'{k}={v}' for k, v in sorted(key_params.items()))


def _extract_script_name(command: str) -> str:
    """从命令中提取脚本名（只提取脚本名，不含参数）。

    例1: '/usr/bin/python /skills/oncokb/scripts/query_oncokb.py --gene EGFR --level 3A'
      → 'query_oncokb.py'
    例2: '/home/user/anaconda3/envs/mineru_env/bin/python /skills/pubmed/scripts/search_pubmed.py'
      → 'search_pubmed.py'
    例3: 'ls -la /workspace/sandbox'
      → 'ls'

    注意：只返回脚本名/命令名，参数全部丢弃。这样可以检测"同一脚本重复调用"模式，
    而不误判"同一脚本不同参数"的正常查询（如查询不同靶点基因）。
    """
    import re
    # 去掉 Python 解释器路径 (python / python3 / /path/to/python)
    cmd = re.sub(r'^[^\s]*python[0-9.]*\s+', '', command.strip())
    # 优先匹配 .py 文件名（脚本路径通常包含 /scripts/scriptname.py 或 /tools/toolname.py）
    # 这是主要模式：/path/to/scripts/scriptname.py 或 /path/to/tools/toolname.py
    py_match = re.search(r'/([a-zA-Z0-9_\-]+\.py)\b', cmd)
    if py_match:
        return py_match.group(1)
    # 回退：提取第一个路径段（用于 ls, cat, grep 等非 Python 命令）
    # 但要避免误捕 /media, /home 等顶级路径前缀
    first_segment = re.search(r'/([^\s/]+)', cmd)
    if first_segment:
        name = first_segment.group(1)
        # 过滤掉常见的顶级路径前缀
        if name not in ('media', 'home', 'usr', 'bin', 'tmp', 'var', 'opt', 'root', 'etc', 'workspace', 'scripts', 'tools', 'skills'):
            return name
    # 非 Python 命令（如 ls, cat）直接返回命令名
    return cmd.split()[0] if cmd.split() else command[:20]


import threading
_budget_lock = threading.Lock()

def _guardrail_stop(code: str, message: str) -> str:
    """Return a non-exception guardrail observation for the agent.

    Do not prefix these messages with "Error:". Some models treat tool errors as
    recoverable execution failures and keep retrying. Guardrail stops are
    successful safety interventions: the tool was intentionally not executed and
    the agent must summarize with current evidence.
    """
    return (
        f"{code}: {message}\n"
        "This is a safety guardrail observation, not a tool failure. "
        "Do not retry this tool call or switch to another tool for the same goal. "
        "Stop calling tools now and return the required structured JSON using "
        "unknown/unverified/null fields where evidence is insufficient."
    )


def _budget_approval_required(code: str, message: str) -> str:
    """Return a budget approval request for non-interactive runs.

    Interactive terminal runs ask the user directly and continue on approval.
    This message is only used when interactive approval is explicitly disabled,
    so the agent must surface the approval request instead of treating it as an
    execution error.
    """
    return (
        f"{code}: {message}\n"
        "Budget guardrail reached. This is not a tool failure. "
        "Ask the user for approval to continue using tools for this complex case. "
        "Until approval is granted, do not call more tools. "
        "If approval is denied or unavailable, return the required structured JSON "
        "using unknown/unverified/null fields where evidence is insufficient."
    )


def _check_tool_budget_impl(tool_name: str, command_hint: str = "") -> Optional[str]:
    """通用工具调用预算检查。超限返回护栏消息，None 表示允许。

    注意 (Known Limitation - P0):
    write_todos 工具由 TodoListMiddleware 注入，绕过 budget_enforcement_middleware，
    因此此函数永远不会被 write_todos 调用触发：
    - 全局 _tool_call_count 不计入 write_todos（因为计数在此函数内部）
    - per-Agent 预算不追踪 write_todos（因为 write_todos 不走 middleware）

    但这是可接受的已知限制：
    1. write_todos 调用量极小（每次任务通常 1-5 次）
    2. 它是良性的任务管理工具，不涉及外部 API 或敏感操作
    3. 修复需要 deepagents 框架级修改（monkey-patch TodoListMiddleware）

    如果未来需要强制追踪，可考虑在 SubAgent 创建时用自定义 wrapper 替换 write_todos。
    """
    global _tool_call_count, _force_stop, _script_call_history, _recent_script_calls, _global_tool_approved

    # v8.1: Check force_stop BEFORE incrementing — prevents counter inflation on retries
    if _force_stop:
        return _guardrail_stop(
            "SESSION_GUARDRAIL_STOP",
            "The session has been terminated by the host runtime.",
        )

    _tool_call_count += 1

    # v8.5.2: script-family loop breaker. This catches cases where an SA keeps
    # issuing varied PubMed/OncoKB/grep commands so exact fingerprint repeat
    # detection never fires, but the clinical work is clearly stuck.
    if _current_agent_name and tool_name == "execute" and command_hint:
        script_name = _extract_script_name(command_hint)
        key = (_current_agent_name, script_name)
        _script_call_history[key] = _script_call_history.get(key, 0) + 1
        script_count = _script_call_history[key]
        molecular_limited = (
            _current_agent_name == "molecular-pathology-specialist"
            and script_name in {"query_oncokb.py", "search_pubmed.py"}
        )
        soft_limit = 4 if molecular_limited else int(os.environ.get("MDT_SCRIPT_SOFT_LIMIT", "8"))
        hard_limit = 6 if molecular_limited else int(os.environ.get("MDT_SCRIPT_HARD_LIMIT", "12"))
        if script_count >= hard_limit:
            return _guardrail_stop(
                "TOOL_LOOP_GUARDRAIL_STOP",
                f"Agent '{_current_agent_name}' called {script_name} "
                f"{script_count} times (limit {hard_limit}).",
            )
        if script_count >= soft_limit:
            return (
                f"[SCRIPT_REPEAT_WARNING] Agent '{_current_agent_name}' has called {script_name} "
                f"{script_count} times. Do not keep searching. Summarize current evidence, "
                f"mark remaining items as unverified/unknown, and output final JSON."
            )

    # 全局 Session 级检查：超限时向用户请求批准
    if _tool_call_count > MAX_TOOL_CALLS_PER_RUN:
        if not _global_tool_approved:
            if os.environ.get("MDT_INTERACTIVE_BUDGET_APPROVAL", "1") != "1":
                return _budget_approval_required(
                    "GLOBAL_BUDGET_APPROVAL_REQUIRED",
                    f"Maximum session tool calls reached "
                    f"({_tool_call_count}/{MAX_TOOL_CALLS_PER_RUN}).",
                )
            print(f"\n{'='*60}", flush=True)
            print(f"⚠️  全局工具调用预算超限", flush=True)
            print(f"   已用: {_tool_call_count} 次 / 限额: {MAX_TOOL_CALLS_PER_RUN} 次", flush=True)
            print(f"{'='*60}", flush=True)
            try:
                import sys
                sys.stdin.flush()
                answer = input(f"   允许继续使用工具？(y/n): ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                answer = "n"
            if answer == "y":
                _global_tool_approved = True
                print(f"   ✅ 已批准，后续不再询问\n", flush=True)
            else:
                print(f"   ❌ 已拒绝，停止所有工具调用\n", flush=True)
                _force_stop = True
                return _guardrail_stop(
                    "GLOBAL_BUDGET_GUARDRAIL_STOP",
                    f"Maximum session tool calls reached "
                    f"({_tool_call_count}/{MAX_TOOL_CALLS_PER_RUN}); user denied extension.",
                )

    # v8.0: per-Agent 级检查（write_todos 不计入 per-Agent 预算，仅计入全局）
    # v8.2 P2: 使用基于复杂度的动态预算
    # v8.3: 超限时向用户请求批准（类似 VLM 图片机制），用户批准后该 Agent 后续预算全部放行
    if _current_agent_name and tool_name != "write_todos":
        _agent_tool_counts[_current_agent_name] = _agent_tool_counts.get(_current_agent_name, 0) + 1
        agent_limit = _get_effective_budget(_current_agent_name)
        agent_count = _agent_tool_counts[_current_agent_name]
        if agent_count > agent_limit:
            if _agent_tool_approved.get(_current_agent_name):
                # 用户已批准过，直接放行
                pass
            else:
                if os.environ.get("MDT_INTERACTIVE_BUDGET_APPROVAL", "1") != "1":
                    return _budget_approval_required(
                        "AGENT_BUDGET_APPROVAL_REQUIRED",
                        f"Agent '{_current_agent_name}' exceeded tool call budget "
                        f"({agent_count}/{agent_limit}).",
                    )
                print(f"\n{'='*60}", flush=True)
                print(f"⚠️  工具调用预算超限", flush=True)
                print(f"   Agent: {_current_agent_name}", flush=True)
                print(f"   已用: {agent_count} 次 / 限额: {agent_limit} 次", flush=True)
                print(f"{'='*60}", flush=True)
                try:
                    # 清除 stdin 缓冲区，避免之前残留的换行符被本次 input() 捕获
                    import sys
                    sys.stdin.flush()
                    answer = input(f"   允许该 Agent 继续使用工具？(y/n): ").strip().lower()
                except (EOFError, KeyboardInterrupt):
                    answer = "n"
                if answer == "y":
                    _agent_tool_approved[_current_agent_name] = True
                    print(f"   ✅ 已批准，后续不再询问\n", flush=True)
                else:
                    print(f"   ❌ 已拒绝，该 Agent 停止调用工具\n", flush=True)
                    return _guardrail_stop(
                        "AGENT_BUDGET_GUARDRAIL_STOP",
                        f"Agent '{_current_agent_name}' exceeded tool call budget "
                        f"({agent_count}/{agent_limit}); user denied extension.",
                    )

        # per-Agent 图片分析检查（超限时向用户请求批准）
        if tool_name == "analyze_image":
            _agent_image_counts[_current_agent_name] = _agent_image_counts.get(_current_agent_name, 0) + 1
            img_count = _agent_image_counts[_current_agent_name]
            if img_count > MAX_IMAGES_PER_AGENT:
                # 已批准过则放行
                if _agent_image_approved.get(_current_agent_name):
                    pass
                else:
                    if os.environ.get("MDT_INTERACTIVE_BUDGET_APPROVAL", "1") != "1":
                        return _budget_approval_required(
                            "IMAGE_BUDGET_APPROVAL_REQUIRED",
                            f"Agent '{_current_agent_name}' exceeded image analysis budget "
                            f"({img_count}/{MAX_IMAGES_PER_AGENT}). Use text-based analysis instead.",
                        )
                    # 向用户请求批准
                    print(f"\n{'='*60}", flush=True)
                    print(f"⚠️  图片分析预算超限", flush=True)
                    print(f"   Agent: {_current_agent_name}", flush=True)
                    print(f"   已用: {img_count} 次 / 限额: {MAX_IMAGES_PER_AGENT} 次", flush=True)
                    print(f"{'='*60}", flush=True)
                    try:
                        answer = input(f"   允许该 Agent 继续使用 VLM？(y/n): ").strip().lower()
                    except (EOFError, KeyboardInterrupt):
                        answer = "n"
                    if answer == "y":
                        _agent_image_approved[_current_agent_name] = True
                        print(f"   ✅ 已批准，后续不再询问\n", flush=True)
                    else:
                        print(f"   ❌ 已拒绝，Agent 应使用文本分析\n", flush=True)
                        return _guardrail_stop(
                            "IMAGE_BUDGET_GUARDRAIL_STOP",
                            f"Agent '{_current_agent_name}' exceeded image analysis budget "
                            f"({img_count}/{MAX_IMAGES_PER_AGENT}); user denied extension. "
                            f"Use text-based analysis instead.",
                        )

    return None

def _check_tool_budget(tool_name: str, command_hint: str = "") -> Optional[str]:
    with _budget_lock:
        return _check_tool_budget_impl(tool_name, command_hint)

# v8.1: 设置 budget checker 函数（供 budget_enforcement_middleware 使用）
if set_budget_checker and set_force_stop_checker:
    set_budget_checker(_check_tool_budget)
    set_force_stop_checker(is_force_stopped)

# Skills source 路径常量（DeepAgents 需要“包含 skill 子目录的 source”，
# 不是单个 SKILL.md 所在目录；每个 Agent 只暴露少量相关 skill metadata）。
_AGENT_SKILL_SOURCE = lambda name: f"/skills/_agent_sources/{name}/"

# v8.2: 按需分配 Skill（不再使用 CORE_SKILLS 强制所有 SA 读 pdf-inspector + pubmed）
# 规则：只分配 SA 实际需要的 skill，减少无关 SKILL.md 读取

# 影像：只需 pdf-inspector（提取影像参数 + VLM 验证）
IMAGING_SKILLS = [_AGENT_SKILL_SOURCE("imaging")]

# 原发肿瘤：pdf-inspector(指南) + OncoKB(靶点) + CNS 穿透性 + pubmed(文献)
PRIMARY_ONCOLOGY_SKILLS = [_AGENT_SKILL_SOURCE("primary-oncology")]

# 神经外科：pdf-inspector(指南) + 围手术期停药 + 药物相互作用
NEUROSURGERY_SKILLS = [_AGENT_SKILL_SOURCE("neurosurgery")]

# 放疗：pdf-inspector(指南剂量提取) + pubmed(Level 1-2 fallback)
RADIATION_SKILLS = [_AGENT_SKILL_SOURCE("radiation-oncology")]

# 分子病理：OncoKB(核心) + pubmed(Level 1-2 fallback)。不需要 pdf-inspector（分子病理不看影像/指南PDF）
MOLECULAR_PATHOLOGY_SKILLS = [_AGENT_SKILL_SOURCE("molecular-pathology")]

# Evidence Auditor：pdf-inspector(验证引用来源) + pubmed(验证文献)
AUDITOR_SKILLS = [_AGENT_SKILL_SOURCE("evidence-auditor")]

# Orchestrator：报告模板 + 预后评分
ORCHESTRATOR_SKILLS = [
    _AGENT_SKILL_SOURCE("orchestrator"),
]


# =============================================================================
# 全局执行历史记录器（保持向后兼容）
# =============================================================================

execution_logger: Optional['ExecutionLogger'] = None


def get_logger() -> Optional['ExecutionLogger']:
    return execution_logger


class ExecutionLogger:
    """完整执行历史记录器"""

    def __init__(self, session_id: str):
        self.session_id = session_id
        self.start_time = datetime.now()
        self.log_entries: List[Dict[str, Any]] = []
        self.patient_id: Optional[str] = None
        self._finalized = False

        self.main_log_path = os.path.join(
            EXECUTION_LOGS_DIR,
            f"session_{session_id}_complete.log"
        )
        self.json_log_path = os.path.join(
            EXECUTION_LOGS_DIR,
            f"session_{session_id}_structured.jsonl"
        )
        self.audit_log_path = os.path.join(
            EXECUTION_LOGS_DIR,
            f"session_{session_id}_audit.log"
        )
        self._write_header()

    def set_patient_id(self, patient_id: str):
        if self._finalized or not patient_id:
            return
        self.patient_id = patient_id
        date_str = self.start_time.strftime("%Y%m%d")
        new_main = os.path.join(
            EXECUTION_LOGS_DIR,
            f"session_{date_str}_{patient_id}_{self.session_id}_complete.log"
        )
        new_json = os.path.join(
            EXECUTION_LOGS_DIR,
            f"session_{date_str}_{patient_id}_{self.session_id}_structured.jsonl"
        )
        try:
            if os.path.exists(self.main_log_path):
                os.rename(self.main_log_path, new_main)
            if os.path.exists(self.json_log_path):
                os.rename(self.json_log_path, new_json)
            self.main_log_path = new_main
            self.json_log_path = new_json
            active_run_dir = get_active_run_dir()
            if active_run_dir is not None:
                self.audit_log_path = str(Path(active_run_dir) / "execution_audit_log.txt")
        except Exception:
            pass

    def _write_header(self):
        header = {
            "timestamp": self.start_time.isoformat(),
            "type": "session_start",
            "session_id": self.session_id,
            "architecture": "v7.1 Adaptive MDT (Orchestrator + Triage + 5 SA + Auditor)",
            "model": SUBAGENT_MODEL_NAME,
        }
        self._write_log(header)

    def _write_log(self, entry: Dict):
        self.log_entries.append(entry)
        try:
            with open(self.json_log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def log_user_input(self, content: str, patient_id: Optional[str] = None):
        self._write_log({
            "timestamp": datetime.now().isoformat(),
            "type": "user_input",
            "patient_id": patient_id,
            "content": content,
            "content_length": len(content)
        })

    def log_tool_call(self, tool_name: str, arguments: Dict, result: Any, duration_ms: int):
        self._write_log({
            "timestamp": datetime.now().isoformat(),
            "type": "tool_call",
            "tool_name": tool_name,
            "arguments": arguments,
            "result": result,
            "duration_ms": duration_ms,
            "agent_name": _current_agent_name or "unknown"
        })

    def log_agent_thinking(self, content: str, thinking_type: str = "general"):
        self._write_log({
            "timestamp": datetime.now().isoformat(),
            "type": "agent_thinking",
            "content": content,
            "thinking_type": thinking_type
        })

    def log_llm_response(self, content: str, role: str = "assistant",
                         model: str = "brain_model", usage: Dict = None):
        self._write_log({
            "timestamp": datetime.now().isoformat(),
            "type": "llm_response",
            "content": content,
            "role": role,
            "model": model,
            "usage": usage or {}
        })

    def log_error(self, message: str, error_type: str = "runtime_error", traceback_info: str = ""):
        self._write_log({
            "timestamp": datetime.now().isoformat(),
            "type": "error",
            "message": message,
            "error_type": error_type,
            "traceback": traceback_info
        })


# =============================================================================
# 唤醒大模型
# =============================================================================

try:
    print("🧠 正在连接天坛医疗大脑 v7.1 (qwen3.6-plus, Adaptive MDT)...")
    model = get_brain_client_langchain()
except Exception as e:
    print(f"❌ 大脑初始化失败: {e}")
    sys.exit(1)


# =============================================================================
# 自定义工具：analyze_image (VLM-powered)
# =============================================================================

@tool
def analyze_image(image_path: str, query: str = "Analyze this image and describe what you see.") -> str:
    """Analyze an image using VLM (Vision-Language Model).

    Use this tool when you need to:
    - Verify dose values in rendered PDF pages (Dual-Track Verification)
    - Analyze NCCN decision flowcharts or complex tables
    - Cross-check OCR-extracted content against original PDF image

    Args:
        image_path: Path to the image file (e.g., /workspace/sandbox/pdf_images_xxx/page_0016.jpg)
        query: Specific question for VLM analysis

    Returns:
        VLM analysis result with extracted information
    """
    import base64

    # Budget enforcement handled by budget_enforcement_middleware (no double-counting)

    try:
        _heartbeat_touch(f"tool:analyze_image", is_tool=True)
        global _agent_consecutive_execute_counts
        agent_name = _current_agent_name or "unknown"
        _agent_consecutive_execute_counts[agent_name] = 0

        actual_path = image_path
        if image_path.startswith("/workspace/sandbox/"):
            relative = image_path[len("/workspace/sandbox/"):]
            actual_path = os.path.join(SANDBOX_DIR, relative)

        if not os.path.exists(actual_path):
            return f"Error: Image not found: {image_path} (resolved to {actual_path})"

        file_size = os.path.getsize(actual_path)
        if file_size > 10 * 1024 * 1024:
            return f"Error: Image too large ({file_size / 1024 / 1024:.2f}MB > 10MB limit)"

        with open(actual_path, "rb") as f:
            base64_image = base64.b64encode(f.read()).decode("utf-8")

        ext = os.path.splitext(actual_path)[1].lower()
        mime_type = "image/jpeg" if ext in [".jpg", ".jpeg"] else \
                    "image/png" if ext == ".png" else "image/jpeg"

        from utils.llm_factory import get_vlm_client
        client = get_vlm_client()

        completion = client.chat.completions.create(
            model=VLM_MODEL_NAME,  # v8.0: 使用配置的 VLM 模型（默认 qwen-vl-flash）
            messages=[{
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{mime_type};base64,{base64_image}"}
                    },
                    {"type": "text", "text": query}
                ]
            }]
        )

        result = completion.choices[0].message.content

        if get_logger():
            get_logger().log_tool_call(
                "analyze_image",
                {"image_path": image_path, "query": query[:100]},
                {"result_length": len(result), "image_size": file_size},
                0
            )

        return f"""✅ VLM Analysis Complete

📁 Image: {image_path}
📏 Size: {file_size / 1024:.1f} KB
❓ Query: {query}

🔍 Result:
{result}
"""

    except Exception as e:
        error_msg = f"Error analyzing image: {str(e)}"
        if get_logger():
            get_logger().log_error(error_msg, "image_analysis_error")
        return error_msg


# =============================================================================
# 自定义工具：read_file
# =============================================================================

@tool
def read_file(path: str, limit: int = 2000, offset: int = 0) -> str:
    """Read a file from the filesystem. Supports virtual paths like /skills/ and /memories/.

    Args:
        path: File path (virtual paths like /skills/pdf-inspector/SKILL.md supported)
        limit: Maximum number of lines to read (default 2000)
        offset: Line offset to start reading from (default 0)

    Returns:
        File content with line numbers
    """
    # Budget enforcement handled by budget_enforcement_middleware (no double-counting)

    try:
        path = os.path.expandvars(path)
        actual_path = path
        if path.startswith("/skills/"):
            relative = path[len("/skills/"):]
            actual_path = os.path.join(SKILLS_DIR, relative)
        elif path.startswith("/memories/"):
            relative = path[len("/memories/"):]
            actual_path = os.path.join(SANDBOX_DIR, "memories", relative)
        elif path.startswith("/workspace/sandbox/"):
            relative = path[len("/workspace/sandbox/"):]
            actual_path = os.path.join(SANDBOX_DIR, relative)

        if not os.path.exists(actual_path):
            return f"Error: File not found: {path} (resolved to {actual_path})"

        active_run_dir = get_active_run_dir()
        volatile_names = {
            "imaging_extraction.md",
            "all_sa_outputs.json",
            "votes.json",
            "all_claims.json",
            "audit_instruction.txt",
        }
        actual_path_obj = Path(actual_path).resolve()
        if (
            active_run_dir is not None
            and actual_path_obj.name in volatile_names
            and Path(SANDBOX_DIR).resolve() in actual_path_obj.parents
            and Path(active_run_dir).resolve() not in actual_path_obj.parents
        ):
            return (
                "STALE_ARTIFACT_GUARDRAIL_STOP: You attempted to read a volatile "
                f"sandbox artifact outside the active RUN_DIR: {actual_path}. "
                f"Use the active run artifact under {active_run_dir}, or rely on "
                "the Orchestrator-provided patient context/SA outputs. Do not use "
                "global sandbox artifacts from previous runs."
            )

        with open(actual_path, 'r', encoding='utf-8') as f:
            lines = f.readlines()

        start = offset
        end = offset + limit if limit > 0 else len(lines)
        selected_lines = lines[start:end]

        result = []
        for i, line in enumerate(selected_lines, start=start + 1):
            result.append(f"{i:4d} | {line}")

        output = ''.join(result)

        if get_logger():
            get_logger().log_tool_call(
                "read_file",
                {"path": path, "limit": limit, "offset": offset},
                {"content_length": len(output), "actual_path": actual_path},
                0
            )

        if len(lines) > end:
            output += f"\n... ({len(lines) - end} more lines)"

        return output

    except Exception as e:
        error_msg = f"Error reading file {path}: {str(e)}"
        if get_logger():
            get_logger().log_error(error_msg, "file_read_error")
        return error_msg


# =============================================================================
# 自定义工具：execute (shell)
# =============================================================================

# v8.5.4: 白名单从硬编码 Linux 路径改为运行时检测当前 venv，
# 兼容任意服务器 / Mac / 其他 conda 环境。允许多入口指向同一 python。
def _build_allowed_python_prefixes():
    import sys as _sys
    cands = set()
    # 当前进程的 python 解释器（最权威）
    if getattr(_sys, "executable", None):
        cands.add(_sys.executable)
    # 同 venv 下的 bin 目录前缀（覆盖 python / python3 / pip / 其他脚本）
    if getattr(_sys, "prefix", None):
        cands.add(os.path.join(_sys.prefix, "bin") + "/")
    # base prefix（venv 嵌套时）
    base_prefix = getattr(_sys, "base_prefix", None)
    if base_prefix and base_prefix != getattr(_sys, "prefix", None):
        cands.add(os.path.join(base_prefix, "bin") + "/")
    # 允许用户用 env 追加额外入口（冒号分隔）
    extra = os.environ.get("MDT_EXEC_EXTRA_PREFIXES", "")
    for p in extra.split(":"):
        p = p.strip()
        if p:
            cands.add(p)
    return tuple(sorted(cands, key=len, reverse=True))

_DYNAMIC_PYTHON_PREFIXES = _build_allowed_python_prefixes()

ALLOWED_PREFIXES = _DYNAMIC_PYTHON_PREFIXES + (
    "ls ", "cat ", "head ", "tail ", "grep ", "find .",
    "echo ", "mkdir ", "pwd", "cd ", "wc ", "diff ",
    "sort ", "uniq ", "awk ", "sed ", "python ", "python3 ",
    "date", "which ", "env",
)

DANGEROUS_PATTERNS = (
    "rm -rf", "dd if=", "mkfs.", ":(){ :|:& };:", "> /dev/sda",
    "curl", "wget", "ssh", "nc ", "ncat ",
)


def _resolve_virtual_path(command: str) -> str:
    """将虚拟路径转换为实际绝对路径.

    Deep Agents 的 execute 工具在沙盒内执行，但项目使用了虚拟路径
    (/skills/, /workspace/sandbox/) 来访问不同目录。需要将虚拟路径
    转换为实际绝对路径才能正确执行。

    注意：只替换作为路径开头的虚拟前缀，不替换已是完整绝对路径中的片段。
    例如："/skills/oncokb" -> 替换
          "/media/.../skills/oncokb" -> 不替换（已经是完整路径）
    """
    import re

    # /skills/ -> SKILLS_DIR
    # 匹配命令开头、空格后、等号后的虚拟路径前缀
    command = re.sub(
        r'(?:^|(?<=[ =]))(/skills/)',
        f'{SKILLS_DIR}/',
        command
    )
    # /workspace/sandbox/ -> SANDBOX_DIR
    # 同时匹配空格后（如 mkdir -p /workspace/...）和等号后（如 VAR=/workspace/...）
    command = re.sub(
        r'(?:^|(?<=[ =]))(/workspace/sandbox/)',
        f'{SANDBOX_DIR}/',
        command
    )
    # /memories/ -> SANDBOX_DIR/memories
    command = re.sub(
        r'(?:^|(?<=[ =]))(/memories/)',
        f'{SANDBOX_DIR}/memories/',
        command
    )
    active_run_dir = get_active_run_dir()
    if active_run_dir is not None:
        command = command.replace("{RUN_DIR}", str(active_run_dir))
    return command


@tool
def execute(command: str, timeout: int = 600, max_output_bytes: int = 100000) -> str:
    """Execute a shell command and return the output.

    This tool is the primary interface for: running Python scripts (OncoKB, PubMed),
    grepping guideline files, rendering PDF pages, and reading large files.

    Args:
        command: Shell command (must match the security whitelist)
        timeout: Max execution time in seconds (default 600)
        max_output_bytes: Max output size in bytes (default 100000)

    Returns:
        Command output dict with exit_code, stdout, stderr
    """
    start_time = time.time()
    
    _heartbeat_touch("tool:execute", is_tool=True)

    # SA Circuit breaker for consecutive execute calls
    global _agent_consecutive_execute_counts
    agent_name = _current_agent_name or "unknown"
    _agent_consecutive_execute_counts[agent_name] = _agent_consecutive_execute_counts.get(agent_name, 0) + 1
    cons_count = _agent_consecutive_execute_counts[agent_name]

    if cons_count >= 10:
        error_msg = f"Error: SA loop detected (>=10 consecutive execute calls). Aborting SA execution."
        if get_logger():
            get_logger().log_tool_call("execute", {"command": command}, {"error": error_msg}, 0)
        raise Exception(f"SA Circuit Breaker Triggered: Agent {agent_name} stuck in execute loop.")
    elif cons_count >= 6 or command.strip().startswith("echo ") or command.strip().startswith("python -c ") or command.strip() in ("date", "true"):
        msg = (
            "System Warning: Stop calling 'execute' tool to prepare or format JSON output! "
            "You MUST use the dedicated Schema Tool to submit your final JSON response directly. "
            "Calling execute with echo/print is strictly forbidden. Return final JSON NOW."
        )
        if get_logger():
            get_logger().log_tool_call("execute", {"command": command}, {"msg": msg}, 0)
        return msg

    # Budget enforcement handled by budget_enforcement_middleware (no double-counting)

    # 路径虚拟化转换
    command = _resolve_virtual_path(command)

    is_allowed = any(command.strip().startswith(p) for p in ALLOWED_PREFIXES)
    is_dangerous = any(p in command.lower() for p in DANGEROUS_PATTERNS)

    if is_dangerous:
        error_msg = f"Error: Command blocked by security policy: {command[:100]}"
        if get_logger():
            get_logger().log_tool_call("execute", {"command": command}, {"error": error_msg}, 0)
        return error_msg

    if not is_allowed:
        error_msg = (
            f"Error: Command not in whitelist. "
            f"Allowed prefixes: {ALLOWED_PREFIXES}. "
            f"Your command: {command[:100]}"
        )
        if get_logger():
            get_logger().log_tool_call("execute", {"command": command}, {"error": error_msg}, 0)
        return error_msg

    try:
        exec_env = {**os.environ, "SANDBOX_ROOT": SANDBOX_DIR}
        active_run_dir = get_active_run_dir()
        if active_run_dir is not None:
            exec_env["RUN_DIR"] = str(active_run_dir)

        result = subprocess.run(
            command, shell=True, capture_output=True, text=True,
            timeout=timeout, cwd=SANDBOX_DIR,
            env=exec_env,
        )

        output = result.stdout
        if result.stderr:
            output += "\n[stderr]\n" + result.stderr

        if len(output.encode('utf-8')) > max_output_bytes:
            output = output[:max_output_bytes] + "\n... [output truncated]"

        duration_ms = int((time.time() - start_time) * 1000)

        result_dict = {
            "exit_code": result.returncode,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "current_working_dir": SANDBOX_DIR,
            "msg": "If exit_code != 0, re-read the SKILL.md to check your parameters."
        }

        if get_logger():
            get_logger().log_tool_call("execute", {"command": command}, result_dict, duration_ms)

        # 保持向后兼容的审计日志，但作用域必须落在当前 run_dir。
        # 旧版写到 SANDBOX_DIR/execution_audit_log.txt，会跨病例污染并诱导
        # Agent 读取全局旧证据。
        audit_log_dir = active_run_dir if active_run_dir is not None else Path(SANDBOX_DIR)
        audit_log_path = Path(audit_log_dir) / "execution_audit_log.txt"
        audit_log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(audit_log_path, "a", encoding="utf-8") as f:
            f.write(f"\n{'='*40}\n")
            f.write(f"TIME: {datetime.now().isoformat()}\n")
            f.write(f"COMMAND: {command}\n")
            f.write(f"DURATION: {duration_ms}ms\n")
            f.write(f"EXIT_CODE: {result.returncode}\n")
            f.write(f"OUTPUT:\n{output}\n")
            f.write(f"{'='*40}\n")

        return result_dict

    except subprocess.TimeoutExpired:
        duration_ms = int((time.time() - start_time) * 1000)
        error_msg = f"Error: Command timed out after {timeout} seconds"
        if get_logger():
            get_logger().log_tool_call("execute", {"command": command}, {"error": error_msg}, duration_ms)
        return error_msg
    except Exception as e:
        duration_ms = int((time.time() - start_time) * 1000)
        error_msg = f"Error executing command: {str(e)}"
        if get_logger():
            get_logger().log_tool_call("execute", {"command": command}, {"error": error_msg}, duration_ms)
        return error_msg


# =============================================================================
# Orchestrator Harness Tools
# =============================================================================

def _active_run_dir_required() -> Path:
    run_dir = get_active_run_dir()
    if run_dir is None:
        raise RuntimeError("No active RUN_DIR. Host must create/set run_dir before MDT workflow.")
    return Path(run_dir)


def _run_mdt_script(script_name: str, args: Optional[List[str]] = None, timeout: int = 300) -> str:
    """Run a deterministic MDT helper script against the active run_dir."""
    run_dir = _active_run_dir_required()
    script_path = Path(PROJECT_ROOT) / "tools" / script_name
    if not script_path.exists():
        return json.dumps(
            {"ok": False, "error": f"Script not found: {script_name}", "run_dir": str(run_dir)},
            ensure_ascii=False,
            indent=2,
        )

    cmd = [sys.executable, str(script_path)] + list(args or [])
    env = {**os.environ, "SANDBOX_ROOT": SANDBOX_DIR, "RUN_DIR": str(run_dir)}
    started = time.time()
    try:
        result = subprocess.run(
            cmd,
            cwd=SANDBOX_DIR,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        payload = {
            "ok": result.returncode == 0,
            "script": script_name,
            "returncode": result.returncode,
            "run_dir": str(run_dir),
            "stdout": (result.stdout or "")[-12000:],
            "stderr": (result.stderr or "")[-12000:],
            "elapsed_ms": int((time.time() - started) * 1000),
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)
    except subprocess.TimeoutExpired as exc:
        return json.dumps(
            {
                "ok": False,
                "script": script_name,
                "error": f"timeout after {timeout}s",
                "run_dir": str(run_dir),
                "stdout": (exc.stdout or "")[-4000:] if isinstance(exc.stdout, str) else "",
                "stderr": (exc.stderr or "")[-4000:] if isinstance(exc.stderr, str) else "",
            },
            ensure_ascii=False,
            indent=2,
        )
    except Exception as exc:
        return json.dumps(
            {"ok": False, "script": script_name, "error": str(exc), "run_dir": str(run_dir)},
            ensure_ascii=False,
            indent=2,
        )


@tool
def mdt_get_run_context() -> str:
    """Return the active MDT run_dir and key artifact paths. Do not ask the user for RUN_DIR."""
    try:
        run_dir = _active_run_dir_required()
        payload = {
            "ok": True,
            "run_dir": str(run_dir),
            "patient_input_file": str(run_dir / "input" / "patient_input.txt"),
            "sa_outputs_dir": str(run_dir / "sa_outputs"),
            "all_sa_outputs_json": str(run_dir / "all_sa_outputs.json"),
            "votes_json": str(run_dir / "votes.json"),
            "all_claims_json": str(run_dir / "all_claims.json"),
            "audit_instruction": str(run_dir / "audit_instruction.txt"),
            "existing_files": sorted(p.name for p in run_dir.glob("*")) if run_dir.exists() else [],
        }
    except Exception as exc:
        payload = {"ok": False, "error": str(exc)}
    return json.dumps(payload, ensure_ascii=False, indent=2)


@tool
def mdt_aggregate_sa_outputs() -> str:
    """Aggregate validated SubAgent outputs into active RUN_DIR/all_sa_outputs.json."""
    return _run_mdt_script("aggregate_sa_outputs.py")


@tool
def mdt_cross_agent_validate() -> str:
    """Run cross-agent clinical consistency validation using active RUN_DIR/all_sa_outputs.json."""
    return _run_mdt_script("cross_agent_validator.py")


@tool
def mdt_aggregate_votes() -> str:
    """Aggregate KDP votes into active RUN_DIR/votes.json. Never hand-merge votes."""
    return _run_mdt_script("aggregate_votes.py")


@tool
def mdt_calculate_conflicts() -> str:
    """Calculate agreement and conflict metrics from active RUN_DIR/votes.json."""
    return _run_mdt_script("conflict_calculator.py")


@tool
def mdt_aggregate_claims() -> str:
    """Aggregate CitedClaims into active RUN_DIR/all_claims.json. Never hand-merge claims."""
    return _run_mdt_script("aggregate_claims.py")


@tool
def mdt_sample_audit_claims(patient_id: Optional[str] = None, write_instruction: bool = True) -> str:
    """Create layered audit sampling output and optionally active RUN_DIR/audit_instruction.txt."""
    args: List[str] = []
    if patient_id:
        args.extend(["--patient-id", patient_id])
    if write_instruction:
        args.append("--write-instruction")
    return _run_mdt_script("audit_sampler.py", args=args)


ORCHESTRATOR_HARNESS_TOOLS = [
    mdt_get_run_context,
    mdt_aggregate_sa_outputs,
    mdt_cross_agent_validate,
    mdt_aggregate_votes,
    mdt_calculate_conflicts,
    mdt_aggregate_claims,
    mdt_sample_audit_claims,
]


# =============================================================================
# 自定义工具：submit_mdt_report (v7.0 — 三重关卡: Audit + Structure + Safety)
# =============================================================================

@tool
def submit_mdt_report(patient_id: str, report_content: str, config: Any = None) -> str:
    """Submit the final MDT report after passing all quality gates.

    v7.0 Gates:
      Gate 1: Evidence Auditor pass check (audit marker scan)
      Gate 1.5: Code-level citation verification (advisory by default;
                blocking only when MDT_SUBMIT_STRICT_CITATIONS=1)
      Gate 2: Structural validation (all 9 modules present)
      Gate 3: Safety Invariants check (15 formal clinical rules)

    MANDATORY: Gate 1, Gate 2, and Critical Gate 3 must pass before submission
    is allowed. If any hard gate fails, fix the issue and retry — do NOT loop
    submit.

    Args:
        patient_id: Patient identifier
        report_content: The complete 9-module MDT report content
        config: Runtime config (injected by DeepAgents)

    Returns:
        Submission result or a blocking error message with remediation guidance
    """
    start_time = time.time()
    major_warn = ""

    # ─── Gate 1: Audit Interceptor ────────────────────────────────────────────
    if "[AUDIT FAIL]" in report_content or "pass_threshold: false" in report_content.lower():
        return (
            "❌ SUBMISSION BLOCKED: Evidence Auditor detected critical errors or low EGR. "
            "You MUST read the Auditor's JSON output, identify which sub-agent provided "
            "the faulty citation, and call task() again to that specific sub-agent with "
            "correction instructions. DO NOT attempt to submit until all citations are verified."
        )

    # ─── Gate 1.5: v8.2 Code-Level Citation Verification ──────────────────────
    # Scope to the active run_dir first. Falling back to legacy global
    # sa_output_* files is allowed only when no active run outputs exist, because
    # stale same-patient files can otherwise block a valid current submission.
    #
    # In v8.5 rollback mode this gate is advisory by default: the dedicated
    # Evidence Auditor and Critical Safety Invariants are the hard clinical
    # gates. Set MDT_SUBMIT_STRICT_CITATIONS=1 to restore blocking behavior for
    # high-risk claim verifier failures during ablation/benchmark runs.
    try:
        _sa_claims = []
        _sa_files = []
        _active_run_dir = get_active_run_dir()
        if _active_run_dir is not None:
            _run_sa_dir = Path(_active_run_dir) / "sa_outputs"
            if _run_sa_dir.exists():
                _sa_files = sorted(_run_sa_dir.glob("*.json"))
        if not _sa_files:
            _sa_files = sorted(Path(SANDBOX_DIR).glob(f"sa_output_*_{patient_id}.json"))

        for _sa_file in _sa_files:
            try:
                with open(_sa_file) as _f:
                    _sa_data = json.load(_f)
                for _key in [
                    "imaging_citations", "oncology_citations", "surgical_rationale",
                    "radiation_citations", "molecular_citations", "citations",
                ]:
                    if _key in _sa_data and isinstance(_sa_data[_key], list):
                        for _c in _sa_data[_key]:
                            if isinstance(_c, dict):
                                _sa_claims.append(_c)
            except (json.JSONDecodeError, KeyError):
                continue

        if _sa_claims:
            _vbatch = verify_batch(_sa_claims)
            _vfailed = _vbatch.get_failed_claims()
            _high_risk_fails = [
                r for r in _vfailed if r.claim_type in HIGH_RISK_CLAIM_TYPES
            ]

            if _high_risk_fails:
                _fail_summary = "; ".join(
                    f"[{r.claim_type}] {r.evidence[:80]}" for r in _high_risk_fails[:5]
                )
                if os.environ.get("MDT_SUBMIT_STRICT_CITATIONS") == "1":
                    return (
                        f"❌ SUBMISSION BLOCKED (Code-Level Citation Verification): "
                        f"{len(_high_risk_fails)} high-risk claims failed verification.\n"
                        f"Details: {_fail_summary}\n"
                        f"High-risk claim_types (dose_regimen, safety_contraindication, gene_drug_response) "
                        f"MUST pass code-level verification before submission.\n"
                        f"Fix the flagged claims in the SA outputs and resubmit."
                    )
                major_warn += (
                    f"\n⚠️  Code-Level Citation Verification: "
                    f"{len(_high_risk_fails)} high-risk claims failed verification "
                    f"(advisory; Evidence Auditor + Safety Invariants remain hard gates): "
                    f"{_fail_summary}"
                )

            # Non-high-risk failures → warn but allow
            if _vfailed:
                _warn_summary = "; ".join(
                    f"[{r.claim_type}] {r.evidence[:60]}" for r in _vfailed[:3]
                )
                major_warn += (
                    f"\n⚠️  Code-Level Citation Verification: "
                    f"{len(_vfailed)}/{_vbatch.total} claims failed "
                    f"(non-high-risk, clinician review recommended): {_warn_summary}"
                )
    except Exception as _verr:
        # Verification module failure should not block submission
        major_warn += f"\n⚠️  Citation verification module error: {str(_verr)[:100]}"

    # ─── Gate 2: Structural Validation ───────────────────────────────────────
    required_modules = [
        "Module 0", "Module 1", "Module 2", "Module 3",
        "Module 4", "Module 5", "Module 6", "Module 7", "Module 8"
    ]
    missing_modules = [m for m in required_modules if m not in report_content]
    if missing_modules:
        return (
            f"❌ SUBMISSION BLOCKED: Missing modules: {missing_modules}. "
            f"All 9 modules (0-8) must be present in the final report."
        )

    # ─── Gate 3: v7.0 WS-5 Safety Invariants Check ───────────────────────────
    safety_result = run_safety_check(report_content)
    if not safety_result["passed"]:
        critical_summary = "; ".join(
            f"{v['rule_id']} ({v['rule_name']}): {v['description'][:80]}"
            for v in safety_result["critical_violations"]
        )
        remediation_hints = "; ".join(
            v.get("remediation", "")[:60]
            for v in safety_result["critical_violations"]
        )
        return (
            f"❌ SUBMISSION BLOCKED (Safety Invariants): {safety_result['summary']}\n"
            f"Critical violations: {critical_summary}\n"
            f"Required actions: {remediation_hints}\n"
            f"Fix the above issues in the report and resubmit."
        )

    # Major violations → warn but allow (clinician responsibility)
    if safety_result["major_violations"]:
        major_warn += (
            f"\n⚠️  Safety Warnings ({len(safety_result['major_violations'])} Major): "
            f"{safety_result['summary'].split('|')[1].strip() if '|' in safety_result['summary'] else ''}"
        )

    # ─── Save Report ──────────────────────────────────────────────────────────
    patient_dir = os.path.join(ANALYSIS_OUTPUT_DIR, "patients", patient_id, "reports")
    os.makedirs(patient_dir, exist_ok=True)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    file_path = os.path.join(patient_dir, f"{patient_id}_{_AGENT_SYSTEM_VERSION}_{timestamp}.md")
    with open(file_path, "w", encoding="utf-8") as f:
        f.write(report_content)

    # Also mirror the accepted report into the active run sandbox for debugging
    # and paper traceability. The canonical report remains under
    # workspace/analysis_output/patients/.
    _active_run_dir = get_active_run_dir()
    if _active_run_dir is not None:
        try:
            _run_report_path = Path(_active_run_dir) / "mdt_report.md"
            _run_report_path.write_text(report_content, encoding="utf-8")
        except Exception as _mirror_err:
            major_warn += f"\n⚠️  Failed to mirror report to run_dir: {str(_mirror_err)[:100]}"

    # Save safety audit log alongside report
    safety_log_path = file_path.replace(".md", "_safety_audit.json")
    with open(safety_log_path, "w", encoding="utf-8") as f:
        import json as _json
        _json.dump(safety_result, f, indent=2, ensure_ascii=False)

    duration_ms = int((time.time() - start_time) * 1000)

    result_msg = (
        f"✅ REPORT SUBMITTED SUCCESSFULLY (v7.0 Adaptive MDT){major_warn}\n"
        f"Path: {file_path}\n"
        f"Safety: {safety_result['summary']}"
    )
    if get_logger():
        get_logger().log_tool_call(
            "submit_mdt_report",
            {"patient_id": patient_id},
            {"status": "success", "file_path": file_path,
             "safety_violations": safety_result["total_violations"]},
            duration_ms
        )

    # 报告提交成功：通知主循环下次输入应视为新病例
    global _report_submitted
    _report_submitted = True

    return result_msg




# =============================================================================
# Backend 工厂
# =============================================================================

def make_backend(runtime):
    """CompositeBackend: sandbox(default with shell) + skills(read-only) + memories(persistent)"""
    return CompositeBackend(
        default=LocalShellBackend(
            root_dir=SANDBOX_DIR,
            virtual_mode=False,
            inherit_env=True,
        ),
        routes={
            "/skills/": FilesystemBackend(root_dir=SKILLS_DIR, virtual_mode=True),
            "/memories/": StoreBackend()
        },
        artifacts_root=SANDBOX_DIR,
    )


# =============================================================================
# 核心工具集（SubAgent 共享）
# =============================================================================

CORE_TOOLS = [execute, read_file, analyze_image]

# 用 SubAgentFullLogger 包装工具，使 SubAgent 内部工具调用可追踪
_wrapped_core_tools = wrap_tools_for_agent(CORE_TOOLS, _subagent_full_logger, "shared")


# =============================================================================
# v7.1 SubAgent 定义 (Strictly Managed)
# =============================================================================

# SubAgent 专用模型客户端（关闭 thinking mode，兼容结构化输出）
# 注意：thinking mode 与 tool_choice=required 互斥，SubAgent 必须关闭
_subagent_model = get_subagent_client_langchain() if get_subagent_client_langchain else None


class _SAStreamingCallback(BaseCallbackHandler or object):
    """实时打印 SA LLM token（deepagents 的 task 工具用 invoke() 不走父图 stream，
    必须通过 model-level callback 才能让 SA 输出可见）。"""

    def __init__(self):
        super().__init__()
        self._header_shown = False

    def on_llm_new_token(self, token: str, **kwargs):
        if _current_agent_name and "orchestrator" not in _current_agent_name.lower():
            if not self._header_shown:
                print(f"\n  💬 [{_current_agent_name}] ", end="", flush=True)
                self._header_shown = True
            print(token, end="", flush=True)

    def on_llm_end(self, response, **kwargs):
        if self._header_shown:
            print("", flush=True)
            self._header_shown = False

    def on_llm_error(self, error, **kwargs):
        if self._header_shown:
            print("", flush=True)
            self._header_shown = False


_sa_streaming_cb = _SAStreamingCallback()
# 并行 task 场景下，model-level token callback 无法可靠区分不同 SA 的并发 token。
# 默认关闭逐 token SA 打印，避免把所有输出误标成最后启动的 SA；需要调试时可显式开启。
if os.environ.get("MDT_STREAM_SA_TOKENS", "0") == "1":
    _subagent_model.callbacks = list(_subagent_model.callbacks or []) + [_sa_streaming_cb]

imaging_sa = {
    "name": "imaging-specialist",
    "description": (
        "Neuroradiology specialist. EXTRACTS objective geometric parameters (diameter, shift, location). "
        "DOES NOT provide treatment advice. MUST output ImagingOutput JSON."
    ),
    "system_prompt": IMAGING_SYSTEM_PROMPT,
    "tools": _wrapped_core_tools,
    "skills": IMAGING_SKILLS,
    "response_format": make_tool_strategy(ImagingOutput),
    "model": _subagent_model,
    "middleware": [budget_enforcement_middleware],
}

primary_oncology_sa = {
    "name": "primary-oncology-specialist",
    "description": (
        "Primary oncology specialist. Assesses primary tumor status, histology, and CNS drug penetrance. "
        "MUST identify primary tumor type (Lung/Breast/etc.) and targetable mutations. "
        "MUST output PrimaryOncologyOutput JSON."
    ),
    "system_prompt": PRIMARY_ONCOLOGY_SYSTEM_PROMPT,
    "tools": _wrapped_core_tools,
    "skills": PRIMARY_ONCOLOGY_SKILLS,
    "response_format": make_tool_strategy(PrimaryOncologyOutput),
    "model": _subagent_model,
    "middleware": [budget_enforcement_middleware],
}

neurosurgery_sa = {
    "name": "neurosurgery-specialist",
    "description": (
        "Neurosurgery specialist. Evaluates surgical indication and risk. "
        "Dependent on imaging-specialist data. MUST output NeurosurgeryOutput JSON."
    ),
    "system_prompt": NEUROSURGERY_SYSTEM_PROMPT,
    "tools": _wrapped_core_tools,
    "skills": NEUROSURGERY_SKILLS,
    "response_format": make_tool_strategy(NeurosurgeryOutput),
    "model": _subagent_model,
    "middleware": [budget_enforcement_middleware],
}

radiation_sa = {
    "name": "radiation-oncology-specialist",
    "description": (
        "Radiation oncology specialist. SRS vs WBRT decision maker. "
        "MUST perform dual-track verification for Gy values. MUST output RadiationOutput JSON."
    ),
    "system_prompt": RADIATION_SYSTEM_PROMPT,
    "tools": _wrapped_core_tools,
    "skills": RADIATION_SKILLS,
    "response_format": make_tool_strategy(RadiationOutput),
    "model": _subagent_model,
    "middleware": [budget_enforcement_middleware],
}

molecular_pathology_sa = {
    "name": "molecular-pathology-specialist",
    "description": (
        "Molecular pathology specialist. Interprets NGS/IHC results via OncoKB. "
        "MUST output MolecularOutput JSON."
    ),
    "system_prompt": MOLECULAR_PATHOLOGY_SYSTEM_PROMPT,
    "tools": _wrapped_core_tools,
    "skills": MOLECULAR_PATHOLOGY_SKILLS,
    "response_format": make_tool_strategy(MolecularOutput),
    "model": _subagent_model,
    "middleware": [budget_enforcement_middleware],
}

evidence_auditor_sa = {
    "name": "evidence-auditor",
    "description": (
        "Final evidence auditor. Verifies all physical citations. "
        "MUST compute EGR and output AuditorOutput JSON."
    ),
    "system_prompt": AUDITOR_SYSTEM_PROMPT,
    "tools": _wrapped_core_tools,
    "skills": AUDITOR_SKILLS,
    "response_format": make_tool_strategy(AuditorOutput),
    "model": _subagent_model,
    "middleware": [budget_enforcement_middleware],
}


# =============================================================================
# 组装 Orchestrator Deep Agent (v7.1 Dispatcher)
# =============================================================================

# =============================================================================
# v7.0 Triage Gate SubAgent (WS-1)
# =============================================================================

triage_sa = {
    "name": "triage-gate",
    "description": (
        "Lightweight triage agent that classifies case complexity (simple/moderate/complex) "
        "and determines which specialist SubAgents to invoke. "
        "MUST be called FIRST before any specialist delegation. "
        "Returns TriageOutput JSON with required_subagents list and activate_debate flag."
    ),
    "system_prompt": TRIAGE_SYSTEM_PROMPT,
    "tools": [read_file],               # 只需读取患者文件，不需要 execute 或 analyze_image
    "response_format": make_tool_strategy(TriageOutput),
    "model": _subagent_model,
    "middleware": [budget_enforcement_middleware],
}

print(f"🚀 正在初始化天坛医疗大脑 v8.0 (Adaptive MDT + KG + Multi-Model)...")
print(f"   架构     ：Orchestrator + Triage Gate + 5 专科 SA + Evidence Auditor")
print(f"   模型     ：SubAgent={SUBAGENT_MODEL_NAME} | VLM={VLM_MODEL_NAME}")
print(f"   SubAgents：分诊门 / 影像 / 原发内科 / 神外 / 放疗 / 分子病理 / Evidence Auditor")
print(f"   EGR阈值  ：{AUDITOR_EGR_THRESHOLD} (最大重试 {AUDITOR_MAX_RETRY} 次)")
print(f"   工具预算  ：全局={MAX_TOOL_CALLS_PER_RUN} | per-Agent={MAX_TOOL_CALLS_PER_AGENT}")
print(f"   图片预算  ：每 Agent 最多 {MAX_IMAGES_PER_AGENT} 次 VLM 调用")
print(f"   v8.0新增 ：KG 知识图谱 / DeepSeek V4 支持 / per-Agent 工具预算 / VLM 降级")
print(f"   Sandbox  ：{SANDBOX_DIR}")

# 初始化进化模块
_arb_weights = load_weights()  # 加载或初始化仲裁权重
print(f"   仲裁权重 ：{_arb_weights['version']}")

def _make_checkpointer():
    """v8.5.3 (F8, R4): SqliteSaver 默认；缺包或显式 MDT_CHECKPOINTER=memory 时回退到 MemorySaver。

    MemorySaver 每步 deepcopy 整张 LangGraph state，复杂病例 SA 累积后
    state 5-20 MB，每步 50-500 ms 烧 CPU；SqliteSaver 改增量 SQL，且支持
    断点恢复。详见 docs/ROOT_CAUSE_HANG_AND_CPU.md §R4 / §F8。

    显式回退: MDT_CHECKPOINTER=memory python3 interactive_main.py
    """
    if not (_LANGGRAPH_AVAILABLE and InMemoryStore):
        return None
    mode = os.environ.get("MDT_CHECKPOINTER", "sqlite").lower()
    if mode == "sqlite":
        try:
            import sqlite3
            import atexit
            from langgraph.checkpoint.sqlite import SqliteSaver
            db_path = os.path.join(SANDBOX_DIR, "langgraph_checkpoint.db")
            os.makedirs(SANDBOX_DIR, exist_ok=True)
            # Own the connection ourselves — `from_conn_string` returns a contextmanager
            # whose __exit__ closes the conn; if we let it get GC'd, the DB closes mid-run.
            conn = sqlite3.connect(db_path, check_same_thread=False)
            saver = SqliteSaver(conn)
            atexit.register(lambda c=conn: (c.close() if c else None))
            print(f"💾 [F8] 使用 SqliteSaver checkpoint: {db_path}", flush=True)
            return saver
        except Exception as _err:
            print(
                f"⚠️  [F8] SqliteSaver 初始化失败 ({_err})，回退 MemorySaver。"
                f" 修复: pip install langgraph-checkpoint-sqlite",
                flush=True,
            )
    return MemorySaver()


if _LANGGRAPH_AVAILABLE and InMemoryStore:
    store = InMemoryStore()
    checkpointer = _make_checkpointer()
    backend = make_backend(None) if _DEEPAGENTS_AVAILABLE else None
else:
    store = checkpointer = backend = None

# v7.0 WS-6: 将辩论轮次硬约束注入 Orchestrator 系统提示词
_orchestrator_prompt_with_debate_guard = (
    ORCHESTRATOR_SYSTEM_PROMPT + "\n\n"
    f"### 辩论轮次硬约束 (Code-Level Enforcement)\n"
    f"结构化辩论最多 **{MAX_DEBATE_ROUNDS} 轮**。这是代码层面的硬约束 (config.MAX_DEBATE_ROUNDS={MAX_DEBATE_ROUNDS})。\n"
    f"超过 {MAX_DEBATE_ROUNDS} 轮后你必须立即使用 Selection_Priority 公式强制裁决，严禁继续辩论。\n"
)

agent = create_deep_agent(
    model=model,
    system_prompt=_orchestrator_prompt_with_debate_guard,
    tools=[submit_mdt_report, *ORCHESTRATOR_HARNESS_TOOLS],
    subagents=[
        triage_sa,                      # v7.0: Triage Gate (FIRST — MANDATORY)
        imaging_sa,
        primary_oncology_sa,
        neurosurgery_sa,
        radiation_sa,
        molecular_pathology_sa,
        evidence_auditor_sa,
    ],
    skills=ORCHESTRATOR_SKILLS,         # harness workflow + 报告模板 + 预后评分
    backend=backend,
    store=store,
    checkpointer=checkpointer,
    interrupt_on={
        "submit_mdt_report": False,     # 已经有 Auditor + Safety Invariant 关卡
    },
    name="mdt-orchestrator-v8.2",
)


# =============================================================================
# 主循环
# =============================================================================

if __name__ == "__main__":
    if _REQUESTED_MDT_RUNTIME == "phase-runner" and _MDT_RUNTIME == "deepagents":
        print(
            "⚠️  PhaseRunner 已回退为实验路径；本次将使用 DeepAgents 主流程。"
        )

    # ── DeepAgents 路径（以下保持原样）────────────────────────────────────────

    patient_thread_id = str(uuid.uuid4())   # session 标识符（不变）
    _run_thread_id = patient_thread_id      # 每次提交独立生成，重试时复用
    execution_logger = ExecutionLogger(patient_thread_id)

    # v8.5 WP-D.4.1: lazy 创建全量日志器（仅在 __main__ 时，避免 import 产生 init 垃圾文件）
    # 收集 SA prompt 文本用于 D.4.5 prompt_versions hash
    _prompt_texts_for_meta = {
        "orchestrator": ORCHESTRATOR_SYSTEM_PROMPT,
        "imaging": IMAGING_SYSTEM_PROMPT,
        "primary_oncology": PRIMARY_ONCOLOGY_SYSTEM_PROMPT,
        "neurosurgery": NEUROSURGERY_SYSTEM_PROMPT,
        "radiation": RADIATION_SYSTEM_PROMPT,
        "molecular_pathology": MOLECULAR_PATHOLOGY_SYSTEM_PROMPT,
        "auditor": AUDITOR_SYSTEM_PROMPT,
        "triage": TRIAGE_SYSTEM_PROMPT,
    }
    # v8.5 WP-D.4.1: lazy init，在 while 循环内根据 patient_id 动态创建/更新
    _subagent_full_logger: Optional[Any] = None

    print(f"\n✅ 天坛医疗大脑 v7.1 已就绪。Session ID: {patient_thread_id}", flush=True)
    print(f"📝 执行日志: {execution_logger.main_log_path}", flush=True)
    print(f"💡 输入患者病史或文件路径（如 patient_868183_input.txt）开始会诊", flush=True)
    print(f"💡 输入 exit 退出", flush=True)
    print("-" * 60, flush=True)

    # 超时重试状态: None=首次输入, str=重试时复用的上一次 user_input
    _retry_user_input: Optional[str] = None
    _retry_run_dir: Optional[Any] = None    # 重试时复用的 run_dir
    _retry_run_thread_id: Optional[str] = None  # 重试时复用的 LangGraph thread_id
    _current_run_dir: Optional[Any] = None  # 当前活跃 run dir（续谈时复用）
    _timed_out = [False]  # 用 list 包装，使闭包内无需 nonlocal（模块级代码无法用 nonlocal）
    _case_complete = [False]     # 上次 stream 结束时是否已成功提交报告（读 _report_submitted 更新）
    _pending_task_calls: Dict[str, str] = {}  # tool_call_id -> subagent name，用于并行 task 返回归属

    while True:
        try:
            # ── 超时重试快捷路径 ──────────────────────────────────────────
            if _retry_user_input is not None:
                user_input = _retry_user_input
                _current_run_dir = _retry_run_dir
                set_active_run_dir(_current_run_dir)
                _run_thread_id = _retry_run_thread_id  # 复用上一次的 LangGraph thread（保留 checkpoint）
                _retry_user_input = None
                _retry_run_dir = None
                _retry_run_thread_id = None
                print(f"\n🔄 重试中... 复用沙盒: {_current_run_dir.relative_to(PROJECT_ROOT)}")
                # 跳过 input() 和 create_run_dir()，直接进入 agent.stream()
                _timed_out[0] = False
                _tool_call_count = 0
                _force_stop = False
                _streaming_sa_outputs = {}
                _script_call_history = {}
                _recent_script_calls = []
                _current_case_complexity = COMPLEXITY_BUDGET_DEFAULT
                msgs_seen = set()

                def safe_stream(stream):
                    try:
                        for chunk in stream:
                            yield chunk
                    except Exception as e:
                        import traceback as _tb
                        error_msg = str(e)
                        etype = type(e).__name__
                        _is_network = (
                            "ReadTimeout" in etype or "TimeoutError" in etype
                            or "ConnectError" in etype or "APIConnectionError" in etype
                            or "NetworkError" in etype or "RemoteProtocolError" in etype
                            or "timed out" in error_msg.lower()
                            or ("connection" in error_msg.lower() and any(
                                k in error_msg.lower() for k in ("refused", "reset", "aborted", "broken")
                            ))
                        )
                        if _is_network:
                            _timed_out[0] = True
                            print(f"\n\n🌐 [网络/超时] Azure 连接失败: {error_msg[:120]}")
                            print(f"   LangGraph 检查点已保留，恢复网络后可重试。")
                        elif "insufficient_quota" in error_msg or "429" in error_msg:
                            print(f"\n\n❌ [限流错误] Azure 429 触发！")
                            print(f"   当前配额: 250 RPM / 250K TPM。")
                            print(f"   如持续出现，请前往 Azure AI Studio 申请配额提升。")
                            print(f"   解决后重新输入患者信息继续。")
                        else:
                            print(f"\n\n❌ [执行异常] {error_msg}")
                            if execution_logger:
                                execution_logger.log_error(error_msg, "stream_exception", _tb.format_exc())
                    finally:
                        # v8.5.3 (F9, R7): 显式关闭 LangGraph 流，释放 worker 线程与 SSE 连接，
                        # 避免 Ctrl+C 后 httpx pool / langgraph worker 残留导致 CPU 99%。
                        try:
                            close_fn = getattr(stream, "close", None)
                            if callable(close_fn):
                                close_fn()
                        except Exception:
                            pass

                _orchestrator_input = (
                    "## 宿主注入的病例上下文（必须传给 triage 和后续 SA）\n"
                    f"RUN_DIR: {_current_run_dir}\n"
                    f"PATIENT_INPUT_FILE: {os.environ.get('PATIENT_INPUT_FILE', '')}\n\n"
                    "## 患者原始输入全文\n"
                    f"{user_input}\n"
                )

                _stream_iter = safe_stream(agent.stream(
                    {"messages": [{"role": "user", "content": _orchestrator_input}]},
                    config={"configurable": {"thread_id": _run_thread_id}},
                    stream_mode=_build_stream_modes()
                ))
                _force_stop_emitted = False
                # 直接跳到 stream 处理循环（goto 替代 —— 用 goto_stream 标志）
                _goto_stream = True
            else:
                _goto_stream = False

            if not _goto_stream:
                # ── 正常路径: 读取输入 + 创建沙盒目录 ──────────────────
                print("\n🧑‍⚕️ 请输入患者信息（输入空行结束，输入 exit 退出）：", end="", flush=True)
                lines = []
                empty_line_count = 0
                while True:
                    try:
                        line = sys.stdin.readline()
                        if not line:
                            break

                        if line.strip().lower() in ["exit", "quit"] and len(lines) == 0:
                            print("👋 再见！", flush=True)
                            sys.exit(0)

                        if line.strip() == "" or line.strip() == "---":
                            empty_line_count += 1
                            if empty_line_count >= 1 or line.strip() == "---":
                                break
                        else:
                            empty_line_count = 0

                        lines.append(line)

                    except EOFError:
                        break

                user_input = "\n".join(lines).strip()
                if not user_input:
                    continue
                _is_continue_command = user_input.strip().lower() in {
                    "继续",
                    "续谈",
                    "继续当前会诊",
                    "continue",
                    "resume",
                    "c",
                }
                if _is_continue_command:
                    user_input = "请继续当前会诊，从上一次中断处推进，不要创建新病例。"

                # 文件路径自动读取
                potential_paths = [
                    user_input.split()[0] if user_input.split() else user_input,
                    user_input.strip().replace('"', '').replace("'", ""),
                ]

                file_read_success = False
                for potential_path in potential_paths:
                    paths_to_try = [
                        potential_path,
                        os.path.join(SANDBOX_DIR, potential_path),
                        os.path.join(os.getcwd(), potential_path),
                        os.path.join(PROJECT_ROOT, potential_path),
                        os.path.join(PROJECT_ROOT, "patient_input", "Set-1", potential_path),
                        os.path.join(PROJECT_ROOT, "patient_input", "Set-2，0402", potential_path),
                    ]
                    for path in paths_to_try:
                        if os.path.isfile(path) or os.path.isfile(f"{path}.txt"):
                            actual_path = path if os.path.isfile(path) else f"{path}.txt"
                            print(f"📄 检测到文件路径，正在读取: {actual_path}")
                            try:
                                with open(actual_path, 'r', encoding='utf-8') as f:
                                    user_input = f.read()
                                print(f"✅ 已读取文件，{len(user_input)} 字符")
                                file_read_success = True
                                break
                            except Exception as e:
                                print(f"⚠️  读取失败: {e}")
                    if file_read_success:
                        break

                # 提取患者ID
                patient_id = None
                patient_match = re.search(r'住院号\s*(\d+)', user_input)
                if patient_match:
                    patient_id = patient_match.group(1)
                elif _is_continue_command and _current_run_dir is not None:
                    run_match = re.match(r"run_([^_]+)_", Path(_current_run_dir).name)
                    if run_match:
                        patient_id = run_match.group(1)

                # 记录输入文件名（用于追溯）
                input_filename = None
                if file_read_success and 'actual_path' in locals():
                    input_filename = os.path.basename(actual_path)

                execution_logger.log_user_input(user_input, patient_id)
                if patient_id:
                    execution_logger.set_patient_id(patient_id)
                if input_filename:
                    execution_logger.log_agent_thinking(f"患者输入文件: {input_filename}", "input_source")

                # v8.5 WP-A/D: 创建 per-case 运行目录并初始化对应的 logger
                _target_id = patient_id or patient_thread_id[:8]
                # 判断是否是新病例：仅当上次 submit_mdt_report 成功、或 session 首次提交
                # 其余情况（mid-flow 问答、网络中断续跑、预算超限续跑）一律复用 thread
                _can_continue_current = (
                    _is_continue_command
                    and _current_run_dir is not None
                    and _run_thread_id != patient_thread_id
                )
                _is_new_case = (
                    not _can_continue_current
                    and (_case_complete[0] or (_run_thread_id == patient_thread_id))
                )
                if _is_new_case:
                    _current_run_dir = create_run_dir(_target_id)
                    set_active_run_dir(_current_run_dir)
                    _run_thread_id = f"{patient_thread_id}_{uuid.uuid4().hex[:8]}"
                    _case_complete[0] = False  # 重置，等待下一次 submit 成功
                # else: 复用 _run_thread_id 和 _current_run_dir，Orchestrator 从 checkpoint 继续

                if _current_run_dir is not None:
                    _input_dir = _current_run_dir / "input"
                    _input_dir.mkdir(parents=True, exist_ok=True)
                    _patient_input_path = _input_dir / "patient_input.txt"
                    with open(_patient_input_path, "w", encoding="utf-8") as _pif:
                        _pif.write(user_input)
                    os.environ["PATIENT_INPUT_FILE"] = str(_patient_input_path)

                _subagent_full_logger = create_full_logger(
                    session_id=patient_thread_id,
                    sandbox_dir=SANDBOX_DIR,
                    patient_id=patient_id,
                    run_dir=_current_run_dir,
                    prompt_texts=_prompt_texts_for_meta,
                )
                set_current_logger(_subagent_full_logger)

                print(f"📂 本次会诊沙盒: {_current_run_dir.relative_to(PROJECT_ROOT)}")
                print(f"📊 完整执行日志: {_subagent_full_logger.log_file.relative_to(PROJECT_ROOT)}\n")

                if _is_new_case:
                    print(f"\n⏳ MDT Orchestrator 正在协调多专科会诊... (Patient ID: {patient_id or 'N/A'})")
                    print(f"   → 自适应委派（允许并行）: 影像 | 神外 | 放疗 | 内科 | 分子病理")
                    print(f"   → 合成后经 Evidence Auditor 审计 (EGR ≥ {AUDITOR_EGR_THRESHOLD})")
                    print(f"\n{'='*60}")
                    if _console_verbose() or _stream_orchestrator_tokens():
                        print("  实时监控（详细工具调用/LLM token 已开启）")
                    else:
                        print("  实时监控（精简模式；完整 trace 写入 execution_log.jsonl）")
                    print(f"{'='*60}\n")
                    # 新病例重置所有计数器
                    _tool_call_count = 0
                    _streaming_sa_outputs = {}
                    _script_call_history = {}
                    _recent_script_calls = []
                    _current_case_complexity = COMPLEXITY_BUDGET_DEFAULT
                    msgs_seen = set()
                else:
                    print(f"\n↩️  [续谈] 继续当前会诊 (thread: {_run_thread_id[-8:]})\n")

                _force_stop = False

                # 使用 stream() 实时输出，替代 invoke() 阻塞式
                _timed_out[0] = False
                _report_submitted = False  # 每次 stream 开始前重置

                def safe_stream(stream):
                    try:
                        for chunk in stream:
                            yield chunk
                    except Exception as e:
                        import traceback as _tb
                        error_msg = str(e)
                        etype = type(e).__name__
                        _is_network = (
                            "ReadTimeout" in etype or "TimeoutError" in etype
                            or "ConnectError" in etype or "APIConnectionError" in etype
                            or "NetworkError" in etype or "RemoteProtocolError" in etype
                            or "timed out" in error_msg.lower()
                            or ("connection" in error_msg.lower() and any(
                                k in error_msg.lower() for k in ("refused", "reset", "aborted", "broken")
                            ))
                        )
                        if _is_network:
                            _timed_out[0] = True
                            print(f"\n\n🌐 [网络/超时] Azure 连接失败: {error_msg[:120]}")
                            print(f"   LangGraph 检查点已保留，恢复网络后可重试。")
                        elif "insufficient_quota" in error_msg or "429" in error_msg:
                            print(f"\n\n❌ [限流错误] Azure 429 触发！")
                            print(f"   当前配额: 250 RPM / 250K TPM。")
                            print(f"   如持续出现，请前往 Azure AI Studio 申请配额提升。")
                            print(f"   解决后重新输入患者信息继续。")
                        else:
                            print(f"\n\n❌ [执行异常] {error_msg}")
                            if execution_logger:
                                execution_logger.log_error(error_msg, "stream_exception", _tb.format_exc())
                    finally:
                        # v8.5.3 (F9, R7): 显式关闭 LangGraph 流，释放 worker 线程与 SSE 连接，
                        # 避免 Ctrl+C 后 httpx pool / langgraph worker 残留导致 CPU 99%。
                        try:
                            close_fn = getattr(stream, "close", None)
                            if callable(close_fn):
                                close_fn()
                        except Exception:
                            pass

                _orchestrator_input = (
                    "## 宿主注入的病例上下文（必须传给 triage 和后续 SA）\n"
                    f"RUN_DIR: {_current_run_dir}\n"
                    f"PATIENT_INPUT_FILE: {os.environ.get('PATIENT_INPUT_FILE', '')}\n\n"
                    "## 患者原始输入全文\n"
                    f"{user_input}\n"
                )

                _stream_iter = safe_stream(agent.stream(
                    {"messages": [{"role": "user", "content": _orchestrator_input}]},
                    config={"configurable": {"thread_id": _run_thread_id}},
                    stream_mode=_build_stream_modes()
                ))
                _force_stop_emitted = False
            for stream_mode, chunk in _stream_iter:
                # v8.1.1: 在处理 chunk 之前检查 _force_stop，防止处理多个 budget error chunks
                if _force_stop:
                    if not _force_stop_emitted:
                        _force_stop_emitted = True
                        print(f"\n🚨 工具调用异常，强制终止会话流", flush=True)
                    break

                # === stream_mode="messages" : LLM token 级输出 ===
                if stream_mode == "messages":
                    if not _stream_orchestrator_tokens():
                        continue
                    for msg_chunk in chunk:
                        if hasattr(msg_chunk, 'content') and msg_chunk.content:
                            # LLM 思考内容（reasoning）
                            if hasattr(msg_chunk, 'type') and msg_chunk.type == 'thinking':
                                print(f"🧠 {msg_chunk.content}", end="", flush=True)
                            # 普通文本 token 流
                            else:
                                print(msg_chunk.content, end="", flush=True)
                    flush = True

                # === stream_mode="updates" : 每个 step 的节点更新 ===
                elif stream_mode == "updates":
                    for node_name, node_data in chunk.items():
                        if not isinstance(node_data, dict):
                            continue
                        messages_in_node = node_data.get("messages", [])
                        # messages_in_node 可能是 Overwrite 对象（直接写通道），跳过
                        if not isinstance(messages_in_node, list):
                            continue
                        for msg in messages_in_node:
                            msg_id = id(msg)
                            if msg_id in msgs_seen:
                                continue
                            msgs_seen.add(msg_id)

                            msg_role = getattr(msg, 'role', 'unknown')
                            msg_name = getattr(msg, 'name', '')

                            # v8.0: 通过 msg.name 追踪当前活跃 SubAgent（用于 per-Agent 预算）
                            if msg_role == 'assistant':
                                if msg_name and 'orchestrator' not in msg_name.lower():
                                    _set_current_agent(msg_name)
                                elif msg_name and 'orchestrator' in msg_name.lower():
                                    _set_current_agent(None)

                            # 工具调用
                            if hasattr(msg, 'tool_calls') and msg.tool_calls:
                                for tc in msg.tool_calls:
                                    tool_name = tc.get('name', 'unknown')
                                    tool_args = tc.get('args', {})
                                    if tool_name == "task":
                                        sa_name = tool_args.get('subagent_type', tool_args.get('name', '?'))
                                        tc_id = tc.get('id')
                                        if tc_id:
                                            _pending_task_calls[tc_id] = sa_name
                                        _sa_start_times[sa_name] = time.time()
                                        print(f"\n\n🔀 ═══ [委派] ═══ → {sa_name} (等待完成...)")
                                        _heartbeat_touch(f"delegate→{sa_name}", reset_tool_calls=True)
                                        execution_logger.log_agent_thinking(f"已委派给 SubAgent: {sa_name}", "delegate")
                                        _subagent_full_logger.log_agent_start(sa_name, [])
                                        _set_current_agent(sa_name)
                                    elif tool_name == "submit_mdt_report":
                                        print(f"\n\n📋 ═══ [提交报告] ═══")
                                        _heartbeat_touch("submit_mdt_report")
                                        execution_logger.log_agent_thinking("Orchestrator 提交最终报告", "submit")
                                    elif _console_verbose() and tool_name == "execute":
                                        cmd = tool_args.get('command', '')[:80]
                                        print(f"\n⚙️  ═══ [执行] ═══ {cmd}")
                                    elif _console_verbose():
                                        print(f"\n⚙️  ═══ [{msg_name or msg_role}] ═══ {tool_name}")
                                    execution_logger.log_tool_call(tool_name, tool_args, None, 0)

                            # 工具返回结果
                            if msg_role == 'tool':
                                content = getattr(msg, 'content', '')
                                if content:
                                    preview = content[:200].replace('\n', ' ')
                                    if _console_verbose():
                                        print(f"   ↩ {preview}{'...' if len(content) > 200 else ''}")
                                    # 记录到 SubAgent 全量日志
                                    _subagent_full_logger.log_tool_call(
                                        tool_name=getattr(msg, 'name', 'unknown'),
                                        arguments={},
                                        result_preview=content[:500],
                                        duration_ms=0,
                                        agent_name=getattr(msg, 'name', 'unknown'),
                                    )
                                    # v8.1: 保存 SA 输出到 JSON（供 cross_agent_validator / conflict_calculator 使用）
                                    if getattr(msg, 'name', '') == 'task':
                                        try:
                                            sa_data = _extract_json_object(content)
                                            if not sa_data:
                                                continue
                                            tool_call_id = getattr(msg, 'tool_call_id', None)
                                            sa_name = (
                                                sa_data.get('agent_name')
                                                or _pending_task_calls.get(tool_call_id or "")
                                                or sa_data.get("source_agent")
                                                or "unknown"
                                            )
                                            sa_data.setdefault("agent_name", sa_name)
                                            sa_out_path = os.path.join(SANDBOX_DIR, f"sa_output_{sa_name}_{patient_id or 'unknown'}.json")
                                            with open(sa_out_path, 'w', encoding='utf-8') as sa_f:
                                                json.dump(sa_data, sa_f, ensure_ascii=False, indent=2)
                                            # SA 完成通知（实时透明化）
                                            elapsed = time.time() - _sa_start_times.get(sa_name, time.time())
                                            # 从 relay 取工具调用次数
                                            from utils.subagent_full_logging import ToolCallLogger
                                            tool_count = ToolCallLogger._sa_counts_relay.get(sa_name, 0)
                                            print(f"✅ ═══ [{sa_name}] 返回完成 (工具调用 {tool_count} 次, 耗时 {elapsed:.1f}s)")
                                            _heartbeat_touch(f"SA-return:{sa_name}({tool_count}calls,{elapsed:.0f}s)")
                                            if sa_name in _sa_start_times:
                                                del _sa_start_times[sa_name]
                                            if sa_name in ToolCallLogger._sa_counts_relay:
                                                del ToolCallLogger._sa_counts_relay[sa_name]
                                            # v8.2 P2: Triage Gate 输出 → 解析复杂度并更新动态预算
                                            if sa_name == 'triage-gate':
                                                complexity = _parse_triage_complexity(content)
                                                _set_case_complexity(complexity)
                                            # v8.5 WP-D.4.3: log_agent_end hook
                                            _sa_elapsed_ms = int(elapsed * 1000)
                                            _subagent_full_logger.log_agent_end(
                                                sa_name,
                                                total_calls=tool_count,
                                                duration_ms=_sa_elapsed_ms,
                                            )
                                            # v8.5 WP-D.4.3: log_llm_response for SA raw output
                                            # Extract reasoning_content if present in SA data
                                            _sa_reasoning = sa_data.get('reasoning_content') or sa_data.get('thinking')
                                            _subagent_full_logger.log_llm_response(
                                                content=content,
                                                agent_name=sa_name,
                                                role="assistant",
                                                usage=sa_data.get('usage_metadata') or sa_data.get('usage'),
                                                reasoning_content=_sa_reasoning,
                                            )
                                            # v8.5 WP-B H1.b: SA 出口验证 + 落盘到 run_dir/sa_outputs/
                                            _SA_SCHEMA_MAP = {
                                                "imaging-specialist": ImagingOutput,
                                                "primary-oncology-specialist": PrimaryOncologyOutput,
                                                "neurosurgery-specialist": NeurosurgeryOutput,
                                                "radiation-oncology-specialist": RadiationOutput,
                                                "molecular-pathology-specialist": MolecularOutput,
                                                "evidence-auditor": AuditorOutput,
                                                "triage-gate": TriageOutput,
                                            }
                                            schema_cls = _SA_SCHEMA_MAP.get(sa_name)
                                            if schema_cls is not None:
                                                validated_obj, warnings = safe_validate(
                                                    schema_cls, sa_data, source=sa_name
                                                )
                                                validated_dict = attach_warnings(validated_obj, warnings)
                                                # 落盘到 run_dir/sa_outputs/（若 run_dir 已设置）
                                                _run_dir = get_active_run_dir()
                                                if _run_dir is not None:
                                                    _sa_outputs_dir = _run_dir / "sa_outputs"
                                                    _sa_outputs_dir.mkdir(parents=True, exist_ok=True)
                                                    # 计算 seq number（已有同 agent 的文件数 + 1）
                                                    _existing = list(_sa_outputs_dir.glob(f"{sa_name}_seq*.json"))
                                                    _seq = len(_existing) + 1
                                                    _sa_val_path = _sa_outputs_dir / f"{sa_name}_seq{_seq}.json"
                                                    with open(_sa_val_path, 'w', encoding='utf-8') as _svf:
                                                        json.dump(validated_dict, _svf, ensure_ascii=False, indent=2)
                                                    # v8.5.3 (F6): 同时落盘 SA 完整原始返回，供医学审计与回溯。
                                                    # validated_dict 已经过 schema 降级，原始 content 才是 ground truth。
                                                    _sa_raw_path = _sa_outputs_dir / f"{sa_name}_seq{_seq}_raw.json"
                                                    try:
                                                        _raw_record = {
                                                            "sa_name": sa_name,
                                                            "seq": _seq,
                                                            "is_debate_round": _seq > 1,
                                                            "timestamp": datetime.now().isoformat(),
                                                            "patient_id": patient_id,
                                                            "tool_call_id": tool_call_id,
                                                            "raw_content": content,
                                                            "parsed_sa_data": sa_data,
                                                            "reasoning_content": _sa_reasoning,
                                                            "usage": sa_data.get("usage_metadata") or sa_data.get("usage"),
                                                            "tool_calls_count": ToolCallLogger._sa_counts_relay.get(sa_name, tool_count),
                                                            "elapsed_s": elapsed,
                                                            "schema_warnings": warnings,
                                                        }
                                                        with open(_sa_raw_path, "w", encoding="utf-8") as _srf:
                                                            json.dump(_raw_record, _srf, ensure_ascii=False, indent=2)
                                                    except Exception as _raw_err:
                                                        # 落盘失败不能阻断主流程，只警告
                                                        print(f"⚠️  [{sa_name}] raw audit dump failed: {_raw_err}")
                                                    # v8.5.3 (F7): 多轮（seq>1）= 辩论轮次，追加到 debate_log.jsonl
                                                    if _seq > 1:
                                                        try:
                                                            _debate_log = _run_dir / "debate_log.jsonl"
                                                            with open(_debate_log, "a", encoding="utf-8") as _df:
                                                                _df.write(json.dumps({
                                                                    "timestamp": datetime.now().isoformat(),
                                                                    "sa_name": sa_name,
                                                                    "round": _seq,
                                                                    "raw_path": str(_sa_raw_path),
                                                                    "validated_path": str(_sa_val_path),
                                                                }, ensure_ascii=False) + "\n")
                                                        except Exception:
                                                            pass
                                                    if warnings:
                                                        print(f"⚠️  [{sa_name}] SA 出口验证降级 ({len(warnings)} 警告): {warnings[0][:120]}")

                                            # v8.5 WP-E: Streaming Guardrail Hook (Phase 1.5)
                                            # Run after each specialist SA returns.
                                            # Skipped in legacy mode, or if guardrail not available.
                                            _SPECIALIST_SAS = {
                                                "primary-oncology-specialist",
                                                "molecular-pathology-specialist",
                                                "radiation-oncology-specialist",
                                                "neurosurgery-specialist",
                                                "imaging-specialist",
                                            }
                                            _GUARDRAIL_MODE = os.environ.get("MDT_GUARDRAIL_MODE", "streaming")
                                            if (
                                                _GUARDRAIL_AVAILABLE
                                                and _GUARDRAIL_MODE != "legacy"
                                                and sa_name in _SPECIALIST_SAS
                                            ):
                                                # Accumulate SA outputs for concurrent check
                                                _streaming_sa_outputs[sa_name] = sa_data
                                                # Run guardrail check with current accumulated outputs
                                                try:
                                                    _gr_run_dir = get_active_run_dir()
                                                    _gr_violations = _guardrail_run_streaming(
                                                        _streaming_sa_outputs,
                                                        run_dir=_gr_run_dir,
                                                    )
                                                    if _gr_violations:
                                                        _viol_summary = "; ".join(
                                                            f"{v.rule_id}: {v.message[:80]}"
                                                            for v in _gr_violations
                                                        )
                                                        print(
                                                            f"\n🚨 [GUARDRAIL VIOLATION — Phase 1.5] "
                                                            f"{len(_gr_violations)} Critical rule(s) breached:\n"
                                                            f"  {_viol_summary}\n"
                                                            f"  ⛔ 强制终止 — 会诊不得继续进入 Debate/Auditor 阶段。\n"
                                                            f"  请检查 SA 推荐并纠正后重新提交。",
                                                            flush=True,
                                                        )
                                                        _force_stop = True
                                                except Exception as _gr_exc:
                                                    # Guardrail errors must never block normal flow
                                                    print(f"⚠️  [Guardrail] 检查异常 (不阻断): {_gr_exc}")
                                        except (json.JSONDecodeError, Exception):
                                            pass

                            # LLM 文本回复
                            content = getattr(msg, 'content', '')
                            if content and msg_role not in ('tool', 'system'):
                                if msg_name and (_console_verbose() or msg_name == "mdt-orchestrator-v8.2"):
                                    print(f"\n📥 [{msg_name}] {content[:300]}{'...' if len(content) > 300 else ''}")
                                else:
                                    print(f"\n🤖 [{msg_role}] {content[:300]}{'...' if len(content) > 300 else ''}")

                            # reasoning_content（深度思考）
                            if hasattr(msg, 'additional_kwargs') and \
                               'reasoning_content' in msg.additional_kwargs:
                                reasoning = msg.additional_kwargs['reasoning_content']
                                if reasoning:
                                    print(f"\n🧠 [深度思考] {reasoning[:500]}{'...' if len(reasoning) > 500 else ''}")

                            # Token usage (v8.5 WP-D.4.4: OTel cache token fields透传)
                            usage = {}
                            if hasattr(msg, 'response_metadata') and msg.response_metadata:
                                token_usage = msg.response_metadata.get('token_usage', {})
                                if token_usage:
                                    usage = {
                                        "input_tokens": token_usage.get('prompt_tokens', 0),
                                        "output_tokens": token_usage.get('completion_tokens', 0),
                                        "total_tokens": token_usage.get('total_tokens', 0)
                                    }
                            # v8.5 WP-D.4.4: also capture LangChain usage_metadata for cache tokens
                            _lc_usage_meta = getattr(msg, 'usage_metadata', None)
                            if _lc_usage_meta and isinstance(_lc_usage_meta, dict):
                                usage.update(_lc_usage_meta)
                            if usage:
                                execution_logger.log_llm_response(content, role=msg_role,
                                                                  model=SUBAGENT_MODEL_NAME, usage=usage)
                                # v8.5 WP-D.4.3: hook _subagent_full_logger.log_llm_response for orchestrator msgs
                                _msg_reasoning = None
                                if hasattr(msg, 'additional_kwargs'):
                                    _msg_reasoning = msg.additional_kwargs.get('reasoning_content')
                                _subagent_full_logger.log_llm_response(
                                    content=content or "",
                                    agent_name=msg_name or "orchestrator",
                                    role=msg_role,
                                    usage=usage,
                                    reasoning_content=_msg_reasoning,
                                )

            # 打印本次运行的工具调用统计
            print(f"\n{'='*60}")
            print(f"📊 工具调用统计: {_tool_call_count} / {MAX_TOOL_CALLS_PER_RUN} 次")
            # v8.2 P2: 显示复杂度信息
            print(f"📊 病例复杂度: {_current_case_complexity} "
                  f"(预算乘数: {COMPLEXITY_BUDGET_MULTIPLIER.get(_current_case_complexity, 1.0)}x)")

            # SubAgent 全量日志统计
            agent_stats = _subagent_full_logger.get_agent_stats()
            print(f"📋 SubAgent 日志: {agent_stats.get('total_sequences', 0)} 条记录")
            if agent_stats.get('call_counts'):
                for sa_name, count in agent_stats['call_counts'].items():
                    print(f"   {sa_name}: {count} 次工具调用")
            print(f"{'='*60}")

            # 更新病例完成状态：仅 submit_mdt_report 成功才标记完成
            _case_complete[0] = _report_submitted

            # ── 超时重试询问 ──────────────────────────────────────────────
            if _timed_out[0]:
                print(f"\n🌐 网络/超时中断。LangGraph 检查点已保留，重试将从当前 SA 断点继续。")
                print(f"   沙盒目录: {_current_run_dir.relative_to(PROJECT_ROOT)}")
                try:
                    choice = input("   是否重试? [y/N]: ").strip().lower()
                except EOFError:
                    choice = "n"
                if choice == "y":
                    _retry_user_input = user_input
                    _retry_run_dir = _current_run_dir
                    _retry_run_thread_id = _run_thread_id  # 保留 thread 以复用 checkpoint
                    print("   → 将在下一轮重试，复用当前沙盒和 LangGraph 检查点。")
                else:
                    print("   → 放弃，返回主菜单。")

        except KeyboardInterrupt:
            print("\n会诊被用户强行终止。")
            _force_stop = True
            _heartbeat_state["stop"] = True
            _term_state["stop"] = True
            # v8.5.3 (F10, R8): 立即把节流终端缓冲刷出，避免最后几行丢失
            try:
                _term_flush_now()
            except Exception:
                pass
            # v8.5.3 (F9, R7): 主动关闭外层 stream + 共享 httpx 客户端，避免 worker / SSE 残留
            try:
                _si = locals().get("_stream_iter")
                if _si is not None and hasattr(_si, "close"):
                    _si.close()
            except Exception:
                pass
            try:
                from utils.llm_factory import _shared_client as _http_client
                _http_client.close()
            except Exception:
                pass
            execution_logger.log_agent_thinking("Session interrupted by KeyboardInterrupt", "system")
            _subagent_full_logger.finalize()
            _hard_exit_after_interrupt(130)
        except Exception as e:
            error_msg = f"\n❌ 执行遇到严重错误：{e}"
            print(error_msg)
            import traceback
            execution_logger.log_error(str(e), "runtime_error", traceback.format_exc())
            _subagent_full_logger.log_error(str(e), error_type="runtime_error", traceback=traceback.format_exc())
            _subagent_full_logger.finalize()
            traceback.print_exc()
