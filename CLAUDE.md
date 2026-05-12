# TianTan Brain Metastases MDT Agent — AI 协作与开发协议

> **版本**: v8.5.3
> **更新**: 2026-05-10
> **宣言**: *"We build an intellectual Agent, not an LLM with skills."*

本项目致力于打造具备**自适应路由、统计冲突量化、形式化安全保障、自进化能力、视觉证据结晶化**的医疗多智能体系统，面向 Nature Medicine 等顶级期刊。

---

## 1. 核心开发理念
- **Clinical Logic First**: 任何技术实现必须先符合临床决策路径（Diagnostic Manifold Alignment）。
- **Traceability**: 所有结论必须在物理层对应到指南原文（CitedClaim）。
- **Safety as Invariant**: 安全性不是评测指标，而是不可逾越的硬约束（SI-001~015）。
- **Agentic reasoning**: 我们不只是在调用 LLM，而是在构建具备反思和辩论能力的智能体集群。

## 2. 交互与命令规范
- **默认操作**: 使用 `python3 interactive_main.py` 启动交互。
- **工具调用**: 严格遵守 `200` 次工具调用上限及 `15` 条安全不变量。
- **输出格式**: 始终通过 Pydantic Schema 返回结构化 JSON。绝不能在底层客户端强制使用 `response_format={"type": "json_object"}`，否则会破坏大模型的工具调用链路。
- **API 与环境变量**: 所有通过 Shell 被唤醒的独立子脚本（如 `query_oncokb.py`）必须内建 `python-dotenv` 加载逻辑，并兼容 Aliyun Bailian 等平台的计费与鉴权协议。
- **日志记录**: 运行日志必须使用 `run_{patient_id}_{timestamp}` 时间戳文件夹进行物理沙盒隔离归档，重要决策点记录在 `CHANGELOG.md`。

## 3. 架构组件 (Workflow States)

### 3.1 WS-1: 智能分诊门 (Triage Gate)
- **文件**: `agents/triage_prompt.py`
- **机制**: 对输入进行复杂度评估（Simple/Moderate/Complex），决定是否触发后续 MDT 流程。
*   **约束 (v7.2)**: 仅限文本分析，不具备影像原片识别能力。

### 3.2 WS-2: 航道隔离机制 (Stay in Your Lane)
- **机制**: 物理隔离专家权限。神外专家严禁给出具体放疗剂量建议，放射科仅做影像征象描述。
- **实现**: 不同的 SubAgent 对应不同的 Prompt 和 Toolset。

### 3.3 WS-3: LLM-as-Judge 进化管线
- **文件**: `evaluation/llm_as_judge.py`
- **机制**: 使用顶级专家共识作为 Ground Truth，对 Agent 输出进行多维评分（Clinical Accuracy, Safety, EBM Strength）。

### 3.4 WS-4: 统计冲突量化 (Conflict Quantification)
- **文件**: `tools/conflict_calculator.py`
- **机制**: 量化专家间的意见分歧度（Agreement Matrix），对 KDP (Key Decision Points) 进行加权投票。

### 3.5 WS-5: 形式化安全审计 (Safety Invariants)
- **文件**: `core/safety_invariants.py`
- **机制**: 15条规则（6 Critical / 4 Major / 5 Minor），Critical 一票否决提交
- **关键规则**: SI-001 (KRAS+抗EGFR), SI-002 (SRS≤24Gy), SI-006 (T790M→奥希替尼)

### 3.6 WS-6: 结构化辩论协议 (Structured Debate)
- **文件**: `schemas/conflict_schema.py` (DebateRecord/DebateResponse)
- **机制**: complex 病例触发最多 2 轮 Round-Robin 辩论，持反对意见的 SA 互发 rebuttal
- **价值**: 透明化冲突解决过程，可追溯

### 3.7 WS-7: 三要素自进化引擎 (Self-Evolution)
- **文件**: `core/arbitration_weights.py`, `core/experience_library.py`
- **机制三要素**:
  1. **Prompt Refinement** — 基于 R0 失败 Case 分析，修改 SA prompt 文件
  2. **Experience Library** — JSONL 存储历史 Case，检索相似经验注入 Orchestrator context
  3. **Arbitration Weight Tuning** — JSON 配置可进化仲裁权重，开发者通过 `adjust_weight()` 微调
- **进化不需要模型微调**: qwen3.6-plus 始终 API 调用，进化改变 prompt/context/规则参数

### 3.8 WS-8: 视觉证据结晶化 (Visual Evidence Crystallization)
- **文件**: `schemas/kg_schema.py`, `core/guideline_kg.py`, `core/vlm_kg_extractor.py`
- **机制**: VLM 输出从"一次性文本"升级为"可进化知识图谱"
  - 5 种节点: Decision / Treatment (含剂量分层) / Condition / Evidence / Footnote
  - 8 种边: LEADS_TO / REQUIRES / CONTRAINDICATES / SUPPORTED_BY / HAS_FOOTNOTE / FOLLOWS / UPDATES / CONFLICTS_WITH
- **集成**: pdf-inspector 先查 KG → 命中则跳过 VLM → 未命中则提取后写入 KG
- **价值**: 预期节省 70-80% VLM 调用，剂量查询从 ~5s 降至 <10ms。

### 3.9 WS-9: 分层审计协议 (Layered Audit)
- **文件**: `agents/orchestrator_prompt.py` (Phase 2), `agents/auditor_prompt.py`, `schemas/v6_expert_schemas.py`
- **机制**:
  - SA 输出的每条 `CitedClaim` 标记 `verified: bool`
  - Orchestrator 仅对 `verified=false` 做物理溯源预审
  - Auditor 跳过 `verified=true`，仅做 10-20% 随机抽检
- **价值**: 预期减少 60-70% Auditor 工具调用。

### 3.10 多模态混合云架构 (Hybrid-Cloud Multi-Model Backend)
- **文件**: `config.py`, `utils/llm_factory.py`, `.env`
- **机制**: 
  - **文本推理 (Serverless)**: Orchestrator 和 SubAgents 默认使用 Azure MaaS 端点的 `DeepSeek-V4-Flash`。引入 1800 秒长超时以应对 Azure 的 Reasoning 零流式缓冲（Silent Buffering）特性。
  - **视觉推理 (Native)**: VLM (`analyze_image`) 独占式引流至 Azure OpenAI 原生端点 (`gpt-4o-mini`)，借助 `AzureOpenAI` 客户端实现亚秒级图片解析。
- **价值**: 兼顾极致的医学推理深度与无感知的多模态解析速度，100% 运行于 Microsoft Azure 生产架构。

### 3.11 自适应委派与预算并发锁 (Adaptive Delegation & Thread Lock)
- **文件**: `agents/orchestrator_prompt.py`, `interactive_main.py`
- **机制**: 
  - **自适应委派**：Azure GPT-4.1-mini 后端无明显速率瓶颈时，Orchestrator 可按临床依赖关系自主选择并行、分批并行或串行调度；常见策略是先获取影像学/原发灶锚点，再按需并行神外、放疗、分子病理等专家。
  - **工具限额锁**：使用 `threading.Lock()` 包装预算超额检查器。当单个 SubAgent 并发输出多个工具调用（如同时执行多次 `analyze_image`），终端 `y/n` 审批界面不再发生并发重叠踩踏。

### 3.12 v7.2-v8.2 架构微调 (Architecture Refinement)
- **文本模态硬约束**: `triage-gate` 显式增加文本模态约束，严禁分析图像。
- **辩论轮次硬约束**: `MAX_DEBATE_ROUNDS = 2` 注入 Orchestrator 提示词，代码层面强制收敛。
- **CR-003 强化**: 跨 Agent 校验逻辑扩展，支持内科治疗线与神外/放疗 KDP 投票及 Rationale 的多维验证。

### 3.13 v8.5 Harness Tools (2026-05-09 Rollback)
- **文件**: `interactive_main.py`, `skills/mdt_harness_workflow_skill/`, `utils/run_dir.py`, `tools/aggregate_*.py`
- **机制**:
  - 保留 DeepAgents 作为生产 Agent Harness，不再启用 v9 PhaseRunner runtime。
  - 将确定性工程动作封装成 Orchestrator tools：`mdt_get_run_context`, `mdt_aggregate_sa_outputs`, `mdt_cross_agent_validate`, `mdt_aggregate_votes`, `mdt_calculate_conflicts`, `mdt_aggregate_claims`, `mdt_sample_audit_claims`。
  - Orchestrator 不再手写 `$RUN_DIR`、不读 `active_run_dir.txt`、不自行合并 votes/claims、不把统计阶段委派给 `general-purpose`。
  - `submit_mdt_report` 保留最终提交边界；代码级 citation verifier 默认降级为警告，Auditor 明确失败、9模块结构和 Critical Safety Invariants 仍是硬门。
- **目的**: 用 agent harness 的工具边界修复可靠性，而不是把临床工作流迁移到另一套 runtime。

### 3.14 Agent Skills 渐进式披露与 Source 目录规范 (Critical)
- **文件**: `interactive_main.py`, `skills/_agent_sources/*/`, `skills/*/SKILL.md`
- **背景**: DeepAgents 的 `skills=` 参数接收的是 **skill source 目录**，不是单个 skill 目录。source 目录必须包含多个以 skill name 命名的子目录，每个子目录下有 `SKILL.md`。
- **严重坑点**:
  - ❌ 错误: `skills=[/path/to/skills/pdf-inspector]`
    - 这会让 `SkillsMiddleware` 在 `pdf-inspector/` 下继续寻找子目录，通常发现 **0 个 skill**。
  - ✅ 正确: `skills=["/skills/_agent_sources/radiation-oncology/"]`
    - 该 source 目录下包含 `pdf-inspector/SKILL.md`, `pubmed-search/SKILL.md` 等 wrapper。
- **渐进式披露原则**:
  - Agent 启动时只能看到 YAML metadata: `name`, `description`, `path`。
  - `description` 必须短小明确，说明“做什么 + 何时触发”，不要塞完整 SOP。
  - wrapper `SKILL.md` 只能是轻量入口页；长协议保留在 canonical skill 文件，如 `skills/pdf-inspector/SKILL.md`。
  - 需要时由 Agent 读取 wrapper，再按 wrapper 指向读取 canonical skill 或具体 script/reference。
- **命名规范**:
  - wrapper skill name 必须使用 lowercase-hyphen，并与 wrapper 子目录名完全一致，如 `pubmed-search`, `oncokb-query`, `universal-bm-mdt`。
  - 不要在 wrapper name 中使用 underscore；DeepAgents 会警告并降低规范一致性。
- **当前挂载表**:
  - Orchestrator: `/skills/_agent_sources/orchestrator/`
  - Imaging: `/skills/_agent_sources/imaging/`
  - Primary Oncology: `/skills/_agent_sources/primary-oncology/`
  - Neurosurgery: `/skills/_agent_sources/neurosurgery/`
  - Radiation Oncology: `/skills/_agent_sources/radiation-oncology/`
  - Molecular Pathology: `/skills/_agent_sources/molecular-pathology/`
  - Evidence Auditor: `/skills/_agent_sources/evidence-auditor/`
- **维护规则**:
  - 新增或调整 skill 时，先更新 canonical skill，再为需要的 Agent 增加/修改 `_agent_sources/<agent>/<skill-name>/SKILL.md` wrapper。
  - 不要把所有 skill 暴露给所有 Agent；每个 Agent 只暴露本专科真正需要的少量 skill metadata。
  - 不要把 `universal-bm-mdt` 当工作流控制器；它只负责最终 9-module 报告格式。工作流由 `agents/orchestrator_prompt.py` 和 `mdt-harness-workflow` 控制。
- **回归检查**:
  ```bash
  /opt/anaconda3/envs/tiantan_mac/bin/python - <<'PY'
  from deepagents.backends import FilesystemBackend
  from deepagents.middleware.skills import _list_skills
  backend = FilesystemBackend(root_dir="skills", virtual_mode=True)
  for src in [
      "/_agent_sources/orchestrator/",
      "/_agent_sources/imaging/",
      "/_agent_sources/primary-oncology/",
      "/_agent_sources/neurosurgery/",
      "/_agent_sources/radiation-oncology/",
      "/_agent_sources/molecular-pathology/",
      "/_agent_sources/evidence-auditor/",
  ]:
      print(src, [s["name"] for s in _list_skills(backend, src)])
  PY
  ```
  每个 source 必须能列出预期 skill，且不应出现 name 与目录不匹配 warning。

### 3.16 v8.5.3 Runtime CPU/Hang 根因修复（任意模型卡死治理）
- **设计文档**: `docs/ROOT_CAUSE_HANG_AND_CPU.md`（必读）
- **触发**: GPT-5.4-mini/nano 等无 silent buffering 的 provider 仍高频出现 SA 卡住 + CPU 98%；v8.5.2 的 Renderer 治理未触及 Python 进程内的 O(N²) 路径。
- **根因（R1–R8）**:
  - R1 LangChain `AIMessageChunk.__add__` 对 partial tool_call JSON 不可变拼接 → O(N²)
  - R3 `stream_mode=["updates","messages"]` 双订阅放大跨线程派发
  - R4 `MemorySaver` 每步 `deepcopy` 整张 state
  - R6 `RetryMonitorCallback` 误挂在 `on_chat_model_start` + 无锁
  - R7 `safe_stream` 异常路径不显式 `close()`，KI 后 worker / SSE 残留
  - R8 Electron Renderer 单核 ANSI 解析
- **修复**:
  - F1 (默认): SubAgent `streaming=False`；`MDT_SA_STREAMING=1` 调试开
  - F3 (默认): `stream_mode` 仅 `["updates"]`；`MDT_STREAM_MESSAGES=1` 调试开
  - F4 (默认): `RetryMonitorCallback` 改 `on_llm_error` + 加锁 + per-agent
  - F5 (默认): 心跳 watchdog 10s 一次；`MDT_HEARTBEAT_INTERVAL` 可调
  - F6 (默认): SA 全量原始返回落盘 `run_dir/sa_outputs/<sa>_seq<N>_raw.json`
  - F7 (默认): 辩论轮次写 `run_dir/debate_log.jsonl`
  - F8 (默认): SqliteSaver；`MDT_CHECKPOINTER=memory` 可回退；缺包自动 fallback
  - F9 (默认): `safe_stream` finally `close()` + KI 路径关闭外层 iter + httpx pool
  - F10 (opt-in): `MDT_TERM_THROTTLE=1` 终端节流 200ms
- **撤销**: F2（`_extract_json_object` 偏移版本实测反慢 20×）
- **设计原则更新**:
  - **不追求实时 token 终端流**：本栈结构性 ~500μs/token vs OAI/Anthropic 官方 CLI ~5μs/token，差两个数量级。
  - **审计 = 落盘**: 终端只保留心跳供监控；所有 SA 全量 / reasoning_content / tool_calls / 辩论轮次必须写到 `run_dir/`，作为医学 ground truth。
- **回归**: 86 passed, 5 skipped（与 v8.5.2 baseline 一致）。

### 3.15 v8.5.2 Runtime CPU 与终端输出治理 (DeepAgents Rollback Line)
- **版本语义**: v9 PhaseRunner 是已回退的试验线；当前生产主线是 DeepAgents v8.5.x。不要把本修复记录为 `v9.0.x`。
- **CPU 事故根因**:
  - 旧 `interactive_main.py --runtime phase-runner ...` / DeepAgents stream 被 Ctrl+C 中断后，LangGraph worker 可能残留并长期占满 CPU。
  - 大量实时 token、工具调用、tool result preview 刷到 Electron 终端时，会让 IDE/Codex Renderer 接近满核；这不是医学推理本身的计算负载。
- **进程生命周期规则**:
  - CLI 中 Ctrl+C 必须终止整个 Python 进程边界，默认 `MDT_HARD_EXIT_ON_INTERRUPT=1`。
  - 不要把 `KeyboardInterrupt` 处理成普通 `break` 后返回主菜单，除非确认 DeepAgents/LangGraph 后台线程全部关闭。
- **可观测性规则**:
  - 默认终端精简输出；完整日志写入每个 case 的 `run_<pid>_<ts>/execution_log.jsonl`。
  - 调试时才开启详细输出：
    ```bash
    MDT_CONSOLE_VERBOSE=1 MDT_STREAM_ORCHESTRATOR_TOKENS=1 MDT_STREAM_SA_TOKENS=1 python3 interactive_main.py
    ```
  - 新增日志时优先追加 JSONL/审计文件，不要默认逐 token 或逐工具调用刷屏。
- **排查要求**:
  - 高 CPU 时同时检查 Python 进程和 Electron Renderer 进程。
  - 如果 Python 高 CPU，优先查残留 `interactive_main.py`、LangGraph checkpoint/stream 中断路径。
  - 如果 Renderer 高 CPU，优先关闭实时刷屏或重载 IDE/Codex 窗口。

---

## 4. 关键文件索引

### 4.1 必须了解的文件（修改前必读）
| 文件 | 角色 | 修改风险 |
|:-----|:-----|:-------:|
| `config.py` | 全局开关、模型选择、路径配置 | 高 (全局影响) |
| `interactive_main.py` | 系统心脏、DeepAgents 主入口与 harness tools | 极高 (慎重修改) |
| `core/safety_invariants.py` | 15 条临床安全死线 | 高 (关乎生命安全) |
| `core/schema_utils.py` | SA 出口结构化验证与 schema fallback | 中 (影响结构化输出稳定性) |
| `utils/run_dir.py` | active run_dir 注入与沙盒定位 | 高 (影响文件归档) |
| `agents/` | 专家 Prompt 工程、Agent 行为控制 | 中 (影响单一专家) |
| `tools/` | 物理世界接口 (PubMed, OncoKB, PDF) | 中 (影响工具精度) |

### 4.2 数据与结果
- `workspace/evolution/`: 存储自进化所需的 Prompt 片段和权重；`candidates/<timestamp>/` 存放 DSPy 候选
- `workspace/memory/`: Episodic Memory (SQLite) 数据库
- `workspace/analysis_output/`: 最终 MDT 报告输出
- `workspace/sandbox/run_<pid>_<ts>/`: DeepAgents 每次会诊的隔离沙盒（含 input/、sa_outputs/、execution_log.jsonl）
- `logs/`: 原始执行 Trace (用于审计和论文素材)

---

## 5. 开发建议 (Best Practices)
1. **先 Prompt 后代码**: 复杂的临床逻辑优先通过 `agents/` 中的 prompt 修正，而非修改 `interactive_main.py`。
2. **遵守 Pydantic**: 所有新增 schema 必须在 `schemas/` 下定义，严禁在 Agent 内部使用拼凑的字典。
3. **重视 Trace**: 如果 Agent 报错，请查看 `run_<pid>_<ts>/execution_log.jsonl` 获取完整的工具调用链路。
4. **版本隔离**: 所有的架构升级需在 `CHANGELOG.md` 记录，并根据需要创建 `git tag`。
5. **离线进化只在 `evaluation/` 下**: DSPy compile/promote 严禁在 `interactive_main.py` runtime 中调用；候选 prompt 写入 `workspace/evolution/candidates/`，经临床审批后方可覆盖 `agents/*_prompt.py`。
