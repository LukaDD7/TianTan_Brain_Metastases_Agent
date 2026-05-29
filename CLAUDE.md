# TianTan Brain Metastases MDT Agent — V9 LangGraph Refactor Branch

> **版本**: v9.0.0-beta (LangGraph Branch)
> **更新**: 2026-05-29
> **宣言**: *"Separating Latent Judgment from Deterministic Logic."*

本项目正在进行从 v8.5 (Native Python Loops) 到 **v9.0 (LangGraph State Machine)** 的深度重构。核心目标是实现 "Thin Harness, Fat Skills" 架构：runtime 只负责状态机、工具注册、物理审计和安全兜底；临床工作流、工具使用策略、API 参数规范、查询失败后的修复路径必须写入 Skill，让 Agent 能像专科医生一样逐步查阅、核对和修订。

---

## 1. V9 核心架构 (LangGraph)
- **State-Centric**: 整个 MDT 流程由 `core/v9_state.py` 中的 `MDTState` 驱动。
- **Reducers**: `messages` 使用 `add_messages`；追加型 list channel 才能使用 `operator.add`；dict channel 必须使用显式 merge reducer，例如 `merge_dict_state`。禁止把 dict 交给 `operator.add`，否则 LangGraph 并行写入会触发 `TypeError: unsupported operand type(s) for +: 'dict' and 'dict'`。
- **Deterministic Routing**: 路由逻辑（如 Triage）从 LLM 提示词下沉到 Python 脚本 (`triage_resolver.py`)，LLM 仅负责临床特征提取。
- **Agent-as-Subgraph**: 每个专科专家（SA）被封装为 `deepagents` 编译的子图，通过 `.invoke()` 实现黑盒执行。

### 1.1 当前稳定闭环（2026-05-29）

- **预后评估闭环**: Module 7 的临床行文必须来自 Orchestrator 的 `prognostic_assessment` 字段；Markdown formatter 只渲染，不得硬编码治疗意图、DS-GPA 分数、中位 OS 或单癌种模板。
- **Disease-Specific GPA**: `skills/prognostic_scoring_skill/scripts/calculate_ds_gpa.py` 只做“适用性、缺失因素、可计算分值”的确定性上下文，不直接替代 Orchestrator 临床判断。支持 NSCLC、SCLC、breast、melanoma、GI、RCC 等疾病特异模型；原发灶不支持或关键变量缺失时必须输出 missing factors，不得强行套 Lung DS-GPA。
- **治疗线数不确定性**: 原发肿瘤 SA 可以把 `treatment_line` 设为 `null`，并用 `treatment_line_certainty` 标记 `exact/approximate/ambiguous/unknown`。不得因为患者来 MDT 或已有多线治疗就默认“进展”或默认某一线数。
- **引用映射闭环**: Orchestrator 可以使用 `[REF-X]` 轻量引用；Python 后处理必须把 `[REF-X]` 解析回上游 SA 的完整物理 provenance，并在最终 `claim_citations` 中去除临时 REF-only 条目。最终 `report.md` 正文不应残留 `[REF-X]`。
- **Inline Citation Audit**: 正文中的可见引用必须能映射到最终 `claim_citations`；显示层前缀（如 `Drug label:`、`PubMed:`、`Local:`）可以被标准化匹配，但不能凭空制造 citation。
- **患者序贯索引**: 运行时应记录 `patient_id`、`patient_visit_label`、`patient_source_file`，并维护 `workspace/traces/patient_session_index.json`，为同一患者多次来访的序贯决策提供入口。

## 2. 交互与命令规范
- **运行环境**: 必须在 `tiantan_mac` conda 环境下运行。
- **启动命令**: `PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python core/v9_orchestrator_graph.py`
- **开发原则**:
  - **Skillify 10-Step**: 创建新功能必须遵循 10 步清单（含单测、E2E 测、路由注册）。
  - **Latent vs. Deterministic**: LLM 负责临床提取、证据选择、冲突综合和报告行文；Python 负责状态路由、工具执行、结构校验、引用回填、审计和安全兜底。
  - **Fat Skill Required**: 不得把架构哲学写成 Agent 负担。Skill 必须告诉 Agent 该如何完成临床任务：分步流程、何时查指南/OncoKB/PubMed/药品标签、如何处理空返回、如何写 CitedClaim。

## 3. 关键组件索引 (V9)
- `core/v9_state.py`: 全局状态定义（单事实来源）。
- `core/v9_orchestrator_graph.py`: LangGraph 编排骨架。
- `core/sa_configs.py`: SA 配置注册表（替代 `interactive_main.py` 中的 SA dict）。
- `skills_orchestrator/triage_skill/`: 遵循 develop-skill 10-Gate 规范的首个 Skill。
- `schemas/v9_triage_schema.py`: 用于 Latent 提取的 Pydantic 模型。
- `tools/cross_agent_validator.py`: 纯 Python 交叉一致性校验器。
- `skills/molecular_evidence_tools/scripts/api_tools.py`: V9 分子证据工具注册实现，包括 OncoKB、drug label、ClinicalTrials、PubMed。
- `skills/oncokb_query_skill/reference/`: OncoKB 官方 API Info、本地 wrapper 请求形状、参数修复说明。
- `skills/universal_bm_mdt_skill/scripts/format_report.py`: 最终 Markdown 报告渲染、正文引用编号、完整物理引用表输出。
- `skills/prognostic_scoring_skill/scripts/calculate_ds_gpa.py`: 疾病特异 GPA 适用性与缺失因素计算。
- `scripts/query_session_state.py`: 从 SQLite trace 导出完整 graph state，默认写入 session 目录 `session_state.md`。
- `scripts/dump_sa_trace.py`: 从 SA trace SQLite 导出 deepagent 内部 messages/tool calls/tool results。

## 4. Skill 开发规范
All new skills under `skills_orchestrator/` MUST be developed via the
`/develop-skill` meta-skill at `../shared-agent-skill/develop-skill/`.
Before merging any new skill, run:

    python ../shared-agent-skill/develop-skill/scripts/validate_skill.py \
        skills_orchestrator/<new-skill>

Exit code 0 is required for merge.

### 4.1 Fat Skill 标准

每个面向 Agent 的 Skill 至少应包含：

- **临床执行流程**: Agent 应按什么顺序阅读病历、抽取决策变量、查询证据、生成可选方案。
- **工具契约**: 每个工具何时调用、参数如何填写、返回值哪些字段可用于结论，哪些空返回不能被过度解释。
- **外部 API 说明**: 涉及 OncoKB、PubMed、DailyMed、ClinicalTrials 等外部系统时，Skill 必须提供本地 reference 或官方文档摘录，避免 Agent 只能猜参数。
- **失败修复路径**: 查询失败、无命中、返回无 level/options、指南多关键词匹配失败时，应提示 Agent 调整 query/endpoint/候选命名，而不是直接停止。
- **CitedClaim 规范**: 所有治疗、剂量、禁忌、监测、分子等级、影像事实都必须能回到 `claim_citations` 或 patient-record fact。

### 4.2 OncoKB 查询约定

- V9 runtime 走 `skills/molecular_evidence_tools/scripts/api_tools.py::oncokb_query_skill`，base URL 为 `https://www.oncokb.org/api/v1`。
- Mutation endpoint 的核心官方参数是 `hugoSymbol`、`alteration`、`tumorType`；`tumorType` 应使用 OncoTree code/name/main type，不得传本地 guideline corpus id。
- `nsclc_oncogene`、`cns_general`、`colorectal` 等是本地 `search_evidence` 的 `tumor_context`，不是 OncoKB `tumorType`。
- 若 OncoKB 返回 success 但无 `therapy_options` / level，Agent 应查看 `attempted_queries`，必要时用 `endpoint_hint`、`alteration_candidates`、`tumor_type_candidates`、`reference_genome` 做一次更清晰的修复查询。

### 4.3 Citation Map 与报告渲染

- Orchestrator synthesis 前，Python 会把上游 SA `claim_citations` 映射为 `[REF-X]`，供 LLM 在正文和 `treatment_options.evidence_citation_ids` 中轻量引用。
- Orchestrator 只负责写 `[REF-X]`；Python 后处理会把 REF 映射回完整物理 provenance，并把正文中的 `[REF-X]` 替换为可读 citation label。
- 后处理必须合并 REF-only citation 与物理 citation：若 LLM 输出了 `citation="[REF-3]"` 或 `evidence_citation_ids=["REF-3"]`，最终 JSON 中应保留对应上游 citation 的 `tool_name`、`tool_args_json`、`source_core_summary`、`source_agent`、`evidence_level`，而不是保留临时 REF。
- 同一物理 citation 只能在最终 `claim_citations` 中出现一次；重复引用应通过正文编号复用，不应复制多条 provenance。
- Markdown formatter 还会把可读 citation label 编号为 `[1]...[n]`，因此最终 `report.md` 正文不应再出现 `[REF-X]`。底部 “完整物理可审计引用清单” 的 `REF-X` 是审计表编号，不是正文显示编号。
- 如果同一 citation 被连续重复引用，formatter 应折叠相邻重复编号，例如 `[5][5]` 渲染为 `[5]`。

### 4.4 预后评估与 Module 7

- Module 7 是 Orchestrator 的临床综合输出，不是 formatter 的模板输出。
- Deterministic prognostic context 只提供：
  - 原发灶类别是否有适用 GPA 模型；
  - 需要哪些变量；
  - 当前病历/SA 输出中哪些变量存在或缺失；
  - 若足够时，给出可审计分值与来源。
- Orchestrator 必须根据上下文写明：可计算、不可计算、或只可作定性预后判断。关键变量缺失时，应明确缺失 KPS/ECOG、年龄、脑转移数、颅外转移、分子亚型等，而不是编造分值或中位 OS。

## 5. 开发红线

### 5.1 分支与测试
- **禁止修改 main 分支**: 所有 V9 重构必须在 `v9-langgraph-refactor` 分支（worktree）中进行。
- **测试先行**: 修改路由或 Skill 后，必须运行对应的 `tests/test_v9_triage_e2e.py` 等。
- **状态追踪**: 所有的系统干预必须通过 `messages` 数组注入，严禁使用全局变量。

### 5.2 V8.5 Legacy 解耦红线（HARD BLOCK）

以下行为**一律禁止**，任何 Agent 读到此文档后不得绕过：

| 禁止行为 | 原因 | 正确做法 |
|---|---|---|
| `from interactive_main import *` 或任何符号 | `interactive_main.py` 是 v7.1/v8.5 入口，import 时启动 heartbeat 线程、v8.5 budget middleware、全局可变状态 | 将 SA 配置迁移到 `core/sa_configs.py` |
| 引用 `interactive_main.py` 中的任何变量（`imaging_sa` 等） | 同上 | 在 `core/sa_configs.py` 中按 v9 格式重定义 |
| 在图节点中使用全局可变状态（`_tool_call_count`、`_force_stop` 等） | 破坏 LangGraph 的无副作用节点假设，导致并发竞态 | 所有状态放入 `MDTState` |
| 硬编码数值 mock（`kendall_w=0.85`、`"Mock report from {agent_name}"` 等） | 掩盖真实错误，违反 Tripwire B | 接入真实实现或在 `problem.md` Anti-goals 中声明延期 |
| LLM 输出自由文本用于路由判断 | 不确定性引入决策路径 | 路由必须经过确定性 Python（`triage_resolver.py` 模式） |

### 5.3 Orchestrator 架构红线

- `node_orchestrator_review`（MDT 报告）= **单次 LLM 调用** + `with_structured_output(MDTFinalReport)`，禁止封装为 deep agent。
- `node_cross_validate` = **纯 Python**，禁止调用 LLM，必须调用 `tools/cross_agent_validator.py`。
- 每个 orchestrator 行为（triage、validate、debate、review）必须是独立 LangGraph 节点，不允许合并为单一 deep agent 节点。
- Formatter、gate、audit、post-processing 可以修正结构、引用和展示，但不得新增临床判断。任何治疗方案、预后判断、优先级排序、警示放行都必须来自 Orchestrator 或 SA 的结构化输出。

## 6. 推荐验证命令

核心图或 schema 变更后至少运行：

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m pytest -q \
  nodes/node_orchestrator_review/tests/unit/test_node_orchestrator_review.py \
  skills/universal_bm_mdt_skill/tests/test_format_report.py \
  tests/unit/test_v9_state.py \
  skills/prognostic_scoring_skill/tests/test_calculate_ds_gpa.py
```

如果修改 OncoKB、PubMed、drug label 等 live 工具，优先跑 mock/unit；只有在明确需要验证外部接口时再开启 live 测试标志。
