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

from deepagents import create_deep_agent
from deepagents.backends import CompositeBackend, FilesystemBackend, LocalShellBackend, StoreBackend
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore

# v8.1: Budget enforcement middleware
from core.budget_enforcement_middleware import set_budget_checker, set_force_stop_checker, budget_enforcement_middleware
from langchain.tools import tool

from utils.llm_factory import get_brain_client_langchain, get_subagent_client_langchain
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

# 全局SubAgent日志器（模块级初始化，__main__ 中更新 session_id）
_subagent_full_logger = create_full_logger(
    session_id="init",
    sandbox_dir=SANDBOX_DIR,
)

# Import SubAgent system prompts
from agents.orchestrator_prompt import ORCHESTRATOR_SYSTEM_PROMPT
from agents.imaging_prompt import IMAGING_SYSTEM_PROMPT
from agents.primary_oncology_prompt import PRIMARY_ONCOLOGY_SYSTEM_PROMPT
from agents.neurosurgery_prompt import NEUROSURGERY_SYSTEM_PROMPT
from agents.radiation_prompt import RADIATION_SYSTEM_PROMPT
from agents.molecular_pathology_prompt import MOLECULAR_PATHOLOGY_SYSTEM_PROMPT
from agents.auditor_prompt import AUDITOR_SYSTEM_PROMPT
from agents.triage_prompt import TRIAGE_SYSTEM_PROMPT  # v7.0 WS-1

# Import v7.0 Schemas
from schemas.v6_expert_schemas import (
    ImagingOutput, PrimaryOncologyOutput, NeurosurgeryOutput,
    RadiationOutput, MolecularOutput, AuditorOutput
)
from schemas.triage_schema import TriageOutput  # v7.0 WS-1

# Import v7.0 Core Modules
from core.safety_invariants import run_safety_check  # v7.0 WS-5
from core.arbitration_weights import load_weights     # v7.0 WS-7
from core.claim_verifier import verify_batch, BatchVerificationResult  # v8.2 P2.2
from tools.audit_sampler import HIGH_RISK_CLAIM_TYPES  # v8.2 P2.2

# =============================================================================
# 注册 DashScope/Qwen 模型 Profile（让 deepagents 知道如何初始化 qwen 模型）
# =============================================================================
from deepagents.profiles import _register_harness_profile, _HarnessProfile
import config as _config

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
MAX_TOOL_CALLS_PER_RUN = 200   # 全局 Session 级上限（per-Agent预算为主要控制手段，此为兜底）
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
        triage_data = json.loads(json_output)
        complexity = triage_data.get("complexity", COMPLEXITY_BUDGET_DEFAULT)
        complexity = complexity.lower().strip()
        if complexity not in COMPLEXITY_BUDGET_MULTIPLIER:
            complexity = COMPLEXITY_BUDGET_DEFAULT
        return complexity
    except (json.JSONDecodeError, Exception):
        return COMPLEXITY_BUDGET_DEFAULT


def _set_current_agent(agent_name: Optional[str]):
    """设置当前活跃的 SubAgent 名称（在 task() 委派时调用）"""
    global _current_agent_name
    if agent_name and agent_name != _current_agent_name:
        _current_agent_name = agent_name
        _agent_tool_counts[agent_name] = 0
        _agent_image_counts[agent_name] = 0
        _agent_image_approved[agent_name] = False
        # v8.3: 同步到 ContextVar（供 ToolCallLogger 使用）
        set_current_agent_name(agent_name)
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

def _check_tool_budget_impl(tool_name: str, command_hint: str = "") -> Optional[str]:
    """通用工具调用预算检查。超限返回错误消息，None 表示允许。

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
        return "Error: Session terminated. Stop all tool calls immediately."

    _tool_call_count += 1

    # 全局 Session 级检查：超限时向用户请求批准
    if _tool_call_count > MAX_TOOL_CALLS_PER_RUN:
        if not _global_tool_approved:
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
                return (
                    f"Error: Maximum tool calls ({MAX_TOOL_CALLS_PER_RUN}) reached. "
                    f"FORCED STOP. You MUST stop calling tools immediately and return current findings. "
                    f"Do NOT attempt any more tool calls."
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
                    return (
                        f"Error: Agent '{_current_agent_name}' exceeded tool call budget "
                        f"({agent_count}/{agent_limit}). Stop calling tools and return current findings."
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
                        return (
                            f"Error: Agent '{_current_agent_name}' exceeded image analysis budget "
                            f"({img_count}/{MAX_IMAGES_PER_AGENT}). User denied additional VLM calls. "
                            f"Use text-based analysis instead."
                        )

    return None

def _check_tool_budget(tool_name: str, command_hint: str = "") -> Optional[str]:
    with _budget_lock:
        return _check_tool_budget_impl(tool_name, command_hint)

# v8.1: 设置 budget checker 函数（供 budget_enforcement_middleware 使用）
set_budget_checker(_check_tool_budget)
set_force_stop_checker(is_force_stopped)

# Skills 路径常量（用于 SubAgent skills 分配）
_S = lambda name: os.path.join(SKILLS_DIR, name)

# 单个 Skill 路径
_PDF_INSPECTOR = _S("pdf-inspector")              # PDF 解析 + VLM 视觉验证
_PUBMED        = _S("pubmed_search_skill")         # PubMed 文献检索
_CNS_DB        = _S("cns_drug_db_skill")           # CNS 穿透性数据库
_PERIOP        = _S("perioperative_safety_skill")   # 围手术期停药数据库
_DDI           = _S("drug_interaction_skill")       # 药物相互作用 RxNav API
_ONCOKB        = _S("oncokb_query_skill")           # OncoKB 分子靶点
_PROG          = _S("prognostic_scoring_skill")     # DS-GPA 预后评分

# v8.2: 按需分配 Skill（不再使用 CORE_SKILLS 强制所有 SA 读 pdf-inspector + pubmed）
# 规则：只分配 SA 实际需要的 skill，减少无关 SKILL.md 读取

# 影像：只需 pdf-inspector（提取影像参数 + VLM 验证）
IMAGING_SKILLS = [_PDF_INSPECTOR]

# 原发肿瘤：pdf-inspector(指南) + OncoKB(靶点) + CNS 穿透性 + pubmed(文献)
PRIMARY_ONCOLOGY_SKILLS = [_ONCOKB, _CNS_DB, _PUBMED]

# 神经外科：pdf-inspector(指南) + 围手术期停药 + 药物相互作用
NEUROSURGERY_SKILLS = [_PDF_INSPECTOR, _PERIOP, _DDI]

# 放疗：pdf-inspector(指南剂量提取) + pubmed(Level 1-2 fallback)
RADIATION_SKILLS = [_PDF_INSPECTOR, _PUBMED]

# 分子病理：OncoKB(核心) + pubmed(Level 1-2 fallback)。不需要 pdf-inspector（分子病理不看影像/指南PDF）
MOLECULAR_PATHOLOGY_SKILLS = [_ONCOKB, _PUBMED]

# Evidence Auditor：pdf-inspector(验证引用来源) + pubmed(验证文献)
AUDITOR_SKILLS = [_PDF_INSPECTOR, _PUBMED]

# Orchestrator：报告模板 + 预后评分
ORCHESTRATOR_SKILLS = [
    _S("universal_bm_mdt_skill"),
    _PROG,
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
        self.audit_log_path = os.path.join(SANDBOX_DIR, "execution_audit_log.txt")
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

ALLOWED_PREFIXES = (
    "/home/luzhenyang/anaconda3/envs/mineru_env/bin/python",
    "/home/luzhenyang/anaconda3/envs/tiantanBM_agent/bin/python",
    "ls ", "cat ", "head ", "tail ", "grep ", "find .",
    "echo ", "mkdir ", "pwd", "cd ", "wc ", "diff ",
    "sort ", "uniq ", "awk ", "sed ", "python ", "python3 ",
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
    # 只匹配命令开头的 /skills/（前面是空格或命令起始），不匹配完整路径中的片段
    command = re.sub(
        r'(?:^|(?<= ))(/skills/)',
        f'{SKILLS_DIR}/',
        command
    )
    # /workspace/sandbox/ -> SANDBOX_DIR
    command = re.sub(
        r'(?:^|(?<= ))(/workspace/sandbox/)',
        f'{SANDBOX_DIR}/',
        command
    )
    # /memories/ -> SANDBOX_DIR/memories
    command = re.sub(
        r'(?:^|(?<= ))(/memories/)',
        f'{SANDBOX_DIR}/memories/',
        command
    )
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
        result = subprocess.run(
            command, shell=True, capture_output=True, text=True,
            timeout=timeout, cwd=SANDBOX_DIR,
            env={**os.environ, "SANDBOX_ROOT": SANDBOX_DIR}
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

        # 保持向后兼容的审计日志
        audit_log_path = os.path.join(SANDBOX_DIR, "execution_audit_log.txt")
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
# 自定义工具：submit_mdt_report (v7.0 — 三重关卡: Audit + Structure + Safety)
# =============================================================================

@tool
def submit_mdt_report(patient_id: str, report_content: str, config: Any = None) -> str:
    """Submit the final MDT report after passing all quality gates.

    v7.0 Gates:
      Gate 1: Evidence Auditor pass check (audit marker scan)
      Gate 2: Structural validation (all 9 modules present)
      Gate 3: Safety Invariants check (15 formal clinical rules)

    MANDATORY: All three gates must pass before submission is allowed.
    If any gate fails, fix the issue and retry — do NOT loop submit.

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
    # Scan SA outputs for this patient, run claim_verifier on all CitedClaims.
    # High-risk failures (dose/safety) → block; others → warn.
    try:
        _sa_claims = []
        for _sa_file in Path(SANDBOX_DIR).glob(f"sa_output_*_{patient_id}.json"):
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
                return (
                    f"❌ SUBMISSION BLOCKED (Code-Level Citation Verification): "
                    f"{len(_high_risk_fails)} high-risk claims failed verification.\n"
                    f"Details: {_fail_summary}\n"
                    f"High-risk claim_types (dose_regimen, safety_contraindication, gene_drug_response) "
                    f"MUST pass code-level verification before submission.\n"
                    f"Fix the flagged claims in the SA outputs and resubmit."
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
_subagent_model = get_subagent_client_langchain()

imaging_sa = {
    "name": "imaging-specialist",
    "description": (
        "Neuroradiology specialist. EXTRACTS objective geometric parameters (diameter, shift, location). "
        "DOES NOT provide treatment advice. MUST output ImagingOutput JSON."
    ),
    "system_prompt": IMAGING_SYSTEM_PROMPT,
    "tools": _wrapped_core_tools,
    "skills": IMAGING_SKILLS,
    "response_format": ImagingOutput,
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
    "response_format": PrimaryOncologyOutput,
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
    "response_format": NeurosurgeryOutput,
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
    "response_format": RadiationOutput,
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
    "response_format": MolecularOutput,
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
    "response_format": AuditorOutput,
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
    "response_format": TriageOutput,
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

store = InMemoryStore()
checkpointer = MemorySaver()
backend = make_backend(None)  # 直接创建实例，summarization middleware 需要 isinstance(CompositeBackend)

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
    tools=[submit_mdt_report],          # Zero-execution Policy: Orchestrator only submits
    subagents=[
        triage_sa,                      # v7.0: Triage Gate (FIRST — MANDATORY)
        imaging_sa,
        primary_oncology_sa,
        neurosurgery_sa,
        radiation_sa,
        molecular_pathology_sa,
        evidence_auditor_sa,
    ],
    skills=ORCHESTRATOR_SKILLS,         # 报告模板 + 预后评分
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
    patient_thread_id = str(uuid.uuid4())
    execution_logger = ExecutionLogger(patient_thread_id)

    # 用真实 session_id 更新 SubAgent 全量日志器
    _subagent_full_logger.session_id = patient_thread_id
    _subagent_full_logger.meta["session_id"] = patient_thread_id
    _subagent_full_logger.log_file = _subagent_full_logger.log_dir / f"mdt_full_log_{patient_thread_id[:12]}.jsonl"
    _subagent_full_logger.audit_file = _subagent_full_logger.log_dir / f"mdt_audit_{patient_thread_id[:12]}.txt"
    set_current_logger(_subagent_full_logger)

    print(f"\n✅ 天坛医疗大脑 v7.1 已就绪。Session ID: {patient_thread_id}", flush=True)
    print(f"📝 执行日志: {execution_logger.main_log_path}", flush=True)
    print(f"💡 输入患者病史或文件路径（如 patient_868183_input.txt）开始会诊", flush=True)
    print(f"💡 输入 exit 退出", flush=True)
    print("-" * 60, flush=True)

    while True:
        try:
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

            # 记录输入文件名（用于追溯）
            input_filename = None
            if file_read_success and 'actual_path' in locals():
                input_filename = os.path.basename(actual_path)

            execution_logger.log_user_input(user_input, patient_id)
            if patient_id:
                execution_logger.set_patient_id(patient_id)
            if input_filename:
                execution_logger.log_agent_thinking(f"患者输入文件: {input_filename}", "input_source")

            print(f"\n⏳ MDT Orchestrator 正在协调多专科会诊... (Patient ID: {patient_id or 'N/A'})")
            print(f"   → 并行委派给: 神外 | 放疗 | 内科 | 分子病理")
            print(f"   → 合成后经 Evidence Auditor 审计 (EGR ≥ {AUDITOR_EGR_THRESHOLD})")
            print(f"\n{'='*60}")
            print("  实时监控（工具调用+LLM思考逐步输出）")
            print(f"{'='*60}\n")

            # 重置工具调用计数器（每个新 Case 从 0 开始）
            _tool_call_count = 0
            _force_stop = False
            # v8.2 P1: 重置低效模式检测数据结构
            _script_call_history = {}
            _recent_script_calls = []
            _current_case_complexity = COMPLEXITY_BUDGET_DEFAULT  # v8.2 P2: 重置复杂度
            msgs_seen = set()  # Track seen message IDs across streaming chunks

            # 使用 stream() 实时输出，替代 invoke() 阻塞式
            # stream_mode="updates" = 每个 step 的节点更新
            # stream_mode="messages" = LLM 输出的 token 级流
            def safe_stream(stream):
                try:
                    for chunk in stream:
                        yield chunk
                except Exception as e:
                    import traceback
                    error_msg = str(e)
                    if "insufficient_quota" in error_msg or "429" in error_msg:
                        print(f"\n\n❌ [致命错误] API 额度耗尽！\n请前往阿里云百炼控制台确认是否开启了按量付费或模型调用权限。\n提示：即便账户有余额，也需要单独开通 DeepSeek 模型的调用权限。\n解决后输入 '重试' 即可从断点继续。")
                    else:
                        print(f"\n\n❌ [执行异常] {error_msg}\n输入 '重试' 尝试恢复执行。")
                        if execution_logger:
                            execution_logger.log_error(error_msg, "stream_exception", traceback.format_exc())

            _stream_iter = safe_stream(agent.stream(
                {"messages": [{"role": "user", "content": user_input}]},
                config={"configurable": {"thread_id": patient_thread_id}},
                stream_mode=["updates", "messages"]
            ))
            _force_stop_emitted = False  # 确保只打印一次终止消息
            for stream_mode, chunk in _stream_iter:
                # v8.1.1: 在处理 chunk 之前检查 _force_stop，防止处理多个 budget error chunks
                if _force_stop:
                    if not _force_stop_emitted:
                        _force_stop_emitted = True
                        print(f"\n🚨 工具调用异常，强制终止会话流", flush=True)
                    break

                # === stream_mode="messages" : LLM token 级输出 ===
                if stream_mode == "messages":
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
                                        _sa_start_times[sa_name] = time.time()
                                        print(f"\n\n🔀 ═══ [委派] ═══ → {sa_name} (等待完成...)")
                                        execution_logger.log_agent_thinking(f"已委派给 SubAgent: {sa_name}", "delegate")
                                        _subagent_full_logger.log_agent_start(sa_name, [])
                                        _set_current_agent(sa_name)
                                    elif tool_name == "submit_mdt_report":
                                        print(f"\n\n📋 ═══ [提交报告] ═══")
                                        execution_logger.log_agent_thinking("Orchestrator 提交最终报告", "submit")
                                    elif tool_name == "execute":
                                        cmd = tool_args.get('command', '')[:80]
                                        print(f"\n⚙️  ═══ [执行] ═══ {cmd}")
                                    else:
                                        print(f"\n⚙️  ═══ [{msg_name or msg_role}] ═══ {tool_name}")
                                    execution_logger.log_tool_call(tool_name, tool_args, None, 0)

                            # 工具返回结果
                            if msg_role == 'tool':
                                content = getattr(msg, 'content', '')
                                if content:
                                    preview = content[:200].replace('\n', ' ')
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
                                    if getattr(msg, 'name', '') == 'task' and content.strip().startswith('{'):
                                        try:
                                            sa_data = json.loads(content)
                                            sa_name = sa_data.get('agent_name', 'unknown')
                                            sa_out_path = os.path.join(SANDBOX_DIR, f"sa_output_{sa_name}_{patient_id or 'unknown'}.json")
                                            with open(sa_out_path, 'w', encoding='utf-8') as sa_f:
                                                json.dump(sa_data, sa_f, ensure_ascii=False, indent=2)
                                            # SA 完成通知（实时透明化）
                                            elapsed = time.time() - _sa_start_times.get(sa_name, time.time())
                                            # 从 relay 取工具调用次数
                                            from utils.subagent_full_logging import ToolCallLogger
                                            tool_count = ToolCallLogger._sa_counts_relay.get(sa_name, 0)
                                            print(f"✅ ═══ [{sa_name}] 返回完成 (工具调用 {tool_count} 次, 耗时 {elapsed:.1f}s)")
                                            if sa_name in _sa_start_times:
                                                del _sa_start_times[sa_name]
                                            if sa_name in ToolCallLogger._sa_counts_relay:
                                                del ToolCallLogger._sa_counts_relay[sa_name]
                                            # v8.2 P2: Triage Gate 输出 → 解析复杂度并更新动态预算
                                            if sa_name == 'triage-gate':
                                                complexity = _parse_triage_complexity(content)
                                                _set_case_complexity(complexity)
                                        except (json.JSONDecodeError, Exception):
                                            pass

                            # LLM 文本回复
                            content = getattr(msg, 'content', '')
                            if content and msg_role not in ('tool', 'system'):
                                if msg_name:
                                    print(f"\n📥 [{msg_name}] {content[:300]}{'...' if len(content) > 300 else ''}")
                                else:
                                    print(f"\n🤖 [{msg_role}] {content[:300]}{'...' if len(content) > 300 else ''}")

                            # reasoning_content（深度思考）
                            if hasattr(msg, 'additional_kwargs') and \
                               'reasoning_content' in msg.additional_kwargs:
                                reasoning = msg.additional_kwargs['reasoning_content']
                                if reasoning:
                                    print(f"\n🧠 [深度思考] {reasoning[:500]}{'...' if len(reasoning) > 500 else ''}")

                            # Token usage
                            usage = {}
                            if hasattr(msg, 'response_metadata') and msg.response_metadata:
                                token_usage = msg.response_metadata.get('token_usage', {})
                                if token_usage:
                                    usage = {
                                        "input_tokens": token_usage.get('prompt_tokens', 0),
                                        "output_tokens": token_usage.get('completion_tokens', 0),
                                        "total_tokens": token_usage.get('total_tokens', 0)
                                    }
                            if usage:
                                execution_logger.log_llm_response(content, role=msg_role,
                                                                  model=SUBAGENT_MODEL_NAME, usage=usage)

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

        except KeyboardInterrupt:
            print("\n会诊被用户强行终止。")
            execution_logger.log_agent_thinking("Session interrupted by KeyboardInterrupt", "system")
            _subagent_full_logger.finalize()
            break
        except Exception as e:
            error_msg = f"\n❌ 执行遇到严重错误：{e}"
            print(error_msg)
            import traceback
            execution_logger.log_error(str(e), "runtime_error", traceback.format_exc())
            _subagent_full_logger.log_error(str(e), error_type="runtime_error", traceback=traceback.format_exc())
            _subagent_full_logger.finalize()
            traceback.print_exc()
