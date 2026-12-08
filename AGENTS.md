# TianTan Brain Metastases MDT Agent · 协作协议

## Clean Core 开发

`mdt/clean-core` 以 `mdt_clean_core` 为运行入口。独立专科和会诊共用 R0 授权证据环境。每个角色各用一个会话。模型判断临床事实、证据适用性、分歧和行动条件。程序负责来源权限与时点、阶段调度、按实际送达校验引用标识、原答和回执配对，以及研究报告组装。

- 在真实请求和原答中定位问题，按 Prompt、上下文、模型能力、Runtime 的顺序选择最小修复。用同例复验，再用其他授权病例检查迁移。只有实际协作表明正文交接的信息不足时才扩展接口。
- 将 P、E 与专科意见分别提供给下游。各科须能返源核对，主席须保留每项行动的必要条件与可并行工作。各科独立交付少量临床正文，程序保存有效分节与原答并标明缺失。
- 记录实发请求、可用用量、角色结果及报告回放。引用标识绑定、临床判断和医生验收分别报告。当前研究稿标记 `REQUIRES CLINICAL REVIEW`，并显示正式 Evidence Auditor 审核状态。
- 保持 R0 和共用执行机制简洁。复杂 Schema、Action Graph、自动修复或动态工作流须有实际需求和独立验收依据。授权真实病例、原答和审阅索引保存在本地私有目录。

[Clean Core 运行说明](docs/clean-core/README.md)

## V10.1 历史协作协议

> **开发分支** `v10.1-development-loop`（基线 `c2fc2825`）
> **实施契约** [`TTBM_V10_1_MULTI_SPECIALIST_CONTRACT.md`](TTBM_V10_1_MULTI_SPECIALIST_CONTRACT.md)

医院交付需要独立运行 Imaging、Primary Oncology、Molecular Pathology、Neurosurgery、Radiation、Oncology Pharmacy、Evidence Auditor 和 MDT Orchestrator。实施改动后做一次独立对抗式复核，核对角色隔离、来源、失败路径和最终报告所对应的审阅。真实病例及运行材料留在授权本地环境。

## V10.1 开发运行

- 先用授权合成病例运行，检查真实输入、原答与失败位置，再修改并复验。开发入口为 `python -m mdt_v10_multi`，支持全链路、定点运行、续跑和离线回放。[运行方式](docs/v10.1/README.md)
- 开发授权覆盖本项目的合成调用、模型替换、复验及 E2E。默认观察模式直接派发，按实际传输进展、服务端限流和显式请求参数退避或停止。历史额度、审批、结算和研究阶段预检属于显式选用的历史实验路径。
- 如实记录实际用量、耗时、请求及错误。未回传用量或费用标为未知。续跑按原始 P/E、前序回执及当前稿件配对核验，标记为续跑或回放。
- 专科部分交接或失败后可执行下游调试。Readiness、药学核对、证据校验及独立同稿审核决定默认报告能否呈现综合决定。临床产物标记 `REQUIRES CLINICAL REVIEW`。

## Prompt-first, Code-second

本原则适用于本仓的 Agent 系统开发和优化，与 Capability-first Development 和 Agent-centric Interface Design 配套。先明确 Agent 应具备的能力、要做的判断及真实验收方式。

- 临床理解、证据适用性、事实与推断、专科判断、Chair 裁决和 Revision 的默认优化顺序为 **Prompt / Skill → 实际上下文与 Agent-facing Interface → 模型与推理策略 → Runtime / Code**。按真实失败定位选择改动，继续真实运行、观察、优化和复验。
- 先检查目标、角色边界、认知方法、证据和输出要求是否一致。优先删除陈旧、重复或冲突的要求，改善信息组织，提炼可跨病例复用的方法。示例服务于认知方法，避免把病例答案或逐次失败的特例写进指令。
- 临床运行时 Prompt / Skill 应教会 Agent 区分病历事实、推断和缺失，评价证据适用性，理解治疗暴露和时序，裁决冲突，制定行动前提并按独审意见实质修订。检查首答与修复实际发出的上下文，确认改动进入请求。项目开发 Skill 指导 Coding Agent，临床指令通过运行时入口进入模型上下文。
- 直接修复已确认的超时、无效扩容、错误状态转换、引用绑定、数据传递等工程缺陷。Runtime 负责标识、结构、状态、补丁合并、溯源、传输和必要的临床安全与发布校验，独立审核负责核实临床和证据判断。新增规则前核对能否由提示、上下文或确定性转换解决，以及代码是否能泛化。

这是日常开发的默认策略。根据证据选择验证范围，保留实际请求、原答和接纳结果。

## Agent-centric Interface Design

Agent-facing interfaces should reflect the semantic structure of the task, rather than the implementation structure of the system. **让 Agent 处理语义复杂性，让程序吸收工程复杂性。**

Any change to an Agent-facing interface must first evaluate whether the required information represents task semantics or leaks implementation details. Do not add model-facing fields merely because the Runtime requires them.

Before adding retries, prompts, or schema fields to fix an Agent output error, audit the interface contract, responsibility allocation, and validation boundary first.

| 原则 | 开发要求 |
| --- | --- |
| Semantic Abstraction | MUST 在实际任务对象旁提供语义、来源和本次可用的引用。MUST NOT 要求模型拼内部路径、定位数组下标或复制执行 ID。 |
| Deterministic Offloading | Runtime MUST 分配正式身份、绑定引用、维护状态并装配结构。Agent 判断证据适用性、先后依赖、采纳与不确定性。程序 MUST NOT 猜测临床事实。 |
| Contract Alignment | 首答、定点修复与本地验证 MUST 从同一请求快照取得允许值和工具参数。跨对象约束及安全验证 MUST 有可定位的验证边界。 |
| Representation Separation | 模型操作语义视图，Runtime 操作规范对象，持久层保存原答、映射、实际改动和审阅配对。适配器 MUST 可分别测试。 |
| Locality of Failure | MUST 检查来源、身份及依赖。独立条目可隔离并留存未核实原件。来源链、核心事实或整稿完整性损坏时 MUST 阻止接纳。 |
| Targeted Repair | MUST 一次收集可独立发现的问题，只开放必要字段，由程序合并并完整复验。MUST 记录尝试、应用、隔离、接纳和失败。 |

修改 Agent、工具、Schema、上下文、交接、身份、校验或失败恢复前 MUST 执行项目级 [agent-interface-audit](.agents/skills/agent-interface-audit/SKILL.md)。验证 MUST 覆盖实际请求、非法引用、同现多错、非目标字段保留、跨请求隔离和下游安全出口。历史原答、人工对照和医生验收分别计数。

## V10.1 Provider 调用与恢复

- Chair 默认使用 `ChairSynthesis` 临床语义接口。模型提交整体判断、独立专科判断处置、MDT 行动和未决问题。请求局部 `judgment_key` 指向独立判断，`adopt_judgment_key` 可精确采纳已有行动，`action_key/depends_on` 表达临床依赖。P/E 管理、采纳来源继承、正式 Action ID、时间线和对象装配由 Runtime 负责，药学执行核对由 Pharmacy 负责。`chair_assembly.py` 生成 canonical `MDTDraft`，再进入药学增量、独立审核、修订重审及 Readiness Gate。跨专科新综合的来源保持 unresolved，直到证据核对和同稿重审闭合。`chair_interface=legacy` 与 `chair_projection=False` 用于受控对照和历史回归，默认生产路径为语义接口加保留矩阵验证后的输入投影。
- 模型可见字段、嵌套对象、工具参数和交接视图须有明确的字段清单与规范对象映射。首答和定点修复使用同一来源快照。新增内部字段须测试实际发出的 Schema、提示与下游证据可见性。
- Transport Retry、Structured Repair、Full Regeneration、Semantic Revision 分别记载。传输重试维持本次逻辑请求内容，为每次发送分配独立尝试 ID。按错误类别、Retry-After、请求期限和重试上限决定是否重试。研究预算与下游预留适用于显式选择的管控模式。
- 传输记录保留指纹、已观察阶段、底层异常类型和 errno、状态码与经筛选的响应头。送达或处理不确定时标记 `outcome_unknown`。没有正式幂等保证时重发须标记 `duplicate_possible`。费用和用量只采信 Provider 实报。
- 传输失败时保留已取得的材料，禁止把缺席答复写成空模型输出、零问题独审或虚构意见。主席稿须与当前运行、稿件和独审台账指纹配对，禁止跨运行复用旧审核。失去配对的有效科研稿留在授权目录，默认报告限制发布。
- 观察模式按 Finding 修订。模型默认读取待改条目、直接依赖和相关 P/E，Runtime 合并局部改动、重算药学增量，并提交新稿独立重审。只要实质问题仍可依据当前来源修正且有进展，继续修订和重审。保留每轮尝试及最终选定配对。
- 验收分别记录禁网故障注入、Schema 本地检查、真实 Provider 合成组件与临床流程。真实病例与原始回复的使用范围遵从当轮授权。[传输审计](docs/v10.1/TRANSPORT_RELIABILITY_REPORT.md) · [Provider 验收](docs/v10.1/PROVIDER_SMOKE_TEST_REPORT.md)

## V10.0 单智能体参考基线

> **基线分支** `v10-minimal-mdt`
> **基线契约** `TTBM_V10_MINIMAL_REBUILD_CONTRACT.md`

独立 `mdt_v10/` 保留单智能体参考入口，临床研究基准为 `cf0c5bee6d5fe31cee78a4aac6656c82018a6d05`。M0 的 synthetic case/fake LLM/tool 仅用于工程验证（CLI 显式 `--test-mode`）。M1 已接入 Boyue 和真实检索，实际运行状态见 `docs/v10/IMPLEMENTATION_RECEIPT.md`。

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m mdt_v10.cli \
  -f mdt_v10/tests/fixtures/synthetic_case.txt --out /tmp/mdt-v10-runs --test-mode
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m pytest -q mdt_v10/tests
```

真实 provider、真实检索、代表病例与医生验收分别属于历史 M1–M3。以下协议适用于保留作历史基线的 V9 代码。

---

# V9 LangGraph 历史协作协议

> **版本**: v9.0.0-beta.3
> **更新**: 2026-06-03
> **宣言**: *"Separating Latent Judgment from Deterministic Logic."*

本 worktree 是 `v9-langgraph-refactor` 分支。当前目标是把脑转移 MDT Agent 稳定迁移到 **LangGraph 状态机**：临床判断由 SA 与 Orchestrator 完成，保存回执校验、结构校验、引用回填、状态合并和安全兜底由确定性 Python 完成。

核心架构标准是 **Thin Harness, Fat Skills**：runtime 不应把临床工作流藏在代码里；Skill 必须告诉 Agent 如何查阅指南、OncoKB、PubMed、药品标签、本地证据库，如何失败修复，如何写可审计的 `CitedClaim`。

---

## 1. 当前主线

- **默认入口**:
  ```bash
  PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python core/v9_orchestrator_graph.py
  ```
- **测试入口**:
  ```bash
  PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m pytest -q tests/unit nodes/*/tests/unit skills_orchestrator/triage_skill/tests/unit skills_sa/*/tests/unit
  ```
- **旧入口**: `interactive_main.py` 已归档到 `archive/v8_legacy/runtime/interactive_main.py`，不得作为 V9 runtime 使用。
- **旧文档/脚本**: v5-v8 文档在 `docs/archive/v8_legacy/`，旧维护脚本在 `archive/v8_legacy/scripts/`。
- **GitHub CLI**: `gh` 不是 runtime 前提。需要创建 PR 时才依赖 `gh`；普通 push 可使用 git CLI。
- **当前评估输入**: 默认使用 `patient_input/demo_set_a_field_packets/` 与 `patient_input/demo_set_b_field_packets/`。旧 `patient_input/demo_set_a/` 和 `patient_input/demo_set_b，0402/` 仅作历史对照，不应作为新评估默认输入。

## 2. 核心原则

- **Clinical Logic First**: 技术实现必须贴合脑转移 MDT 决策路径。报告应给医生提供多方案、条件、风险、监测和证据，而不是过早拍板。
- **Traceability**: 治疗、剂量、禁忌、监测、分子等级、预后评分和影像事实必须通过 `CitedClaim`、patient-record fact 或等价结构追溯到来源。
- **Safety as Invariant**: 真正不可放行的安全规则是硬门；普通证据不足、引用不足、覆盖不足应进入 Orchestrator 仲裁和 SA/报告修订，而不是直接终止。
- **Latent vs Deterministic**: LLM 负责临床特征提取、证据选择、冲突综合和报告行文；Python 负责路由、状态合并、工具执行、结构校验、引用回填、审计和兜底。
- **No Legacy Harness Coupling**: V9 runtime 不得 import `interactive_main.py`，不得依赖 `active_run_dir.txt` 或 v8 run_dir 聚合链路。
- **Formatter Is Not Clinician**: Markdown formatter 只能渲染结构化输出，不能新增治疗意图、预后分数、中位 OS、方案优先级或临床解释。

## 3. V9 架构组件

### 3.1 State-Centric Graph

- **文件**: `core/v9_state.py`, `core/v9_orchestrator_graph.py`
- **机制**: `MDTState` 是单一事实来源。
- **Reducer 规则**:
  - `messages` 使用 `add_messages`。
  - 追加型 list channel 可以使用 `operator.add`。
  - dict channel 必须使用显式 merge reducer，例如 `merge_dict_state`。
  - 禁止把 dict channel 交给 `operator.add`；这会在并行写入时触发 `TypeError: unsupported operand type(s) for +: 'dict' and 'dict'`。

### 3.2 Deterministic Triage

- **文件**: `skills_orchestrator/triage_skill/`, `schemas/v9_triage_schema.py`
- **机制**: LLM 只提取 `TriageIndicators`；`triage_resolver.py` 负责确定性映射到专科 SA。

### 3.3 Specialist Registry

- **文件**: `core/sa_configs.py`, `skills_sa/*_sa/SKILL.md`
- **机制**: 每个专科 SA 的 system prompt 来自 `skills_sa/*_sa/SKILL.md`，不再来自 `agents/*_prompt.py`。
- **原则**: SA Skill 必须足够厚，包含任务流程、工具参数、查询失败修复、证据密度要求、CitedClaim 输出规范。
- **请求视图**: `core/clinical_sa_middleware.py::create_clinical_agent` 使用专科专用 `create_agent` 组装，不注册 TODO、通用 subagent、shell 或写文件工具，也不注入对应通用系统提示；imaging 仅保留只读影像文件能力，非 imaging 的 `read_file` 只允许框架 run-local 临时产物。模型可见性与 ToolNode 执行层共用专科边界，evidence policy 继续兜底。
- **历史投影**: 最近 12 条消息保持原样；更早且带 evidence/receipt handle 的工具结果使用确定性紧凑投影，保留来源、句柄和 `next_read`。框架 `/conversation_history/`、`/large_tool_results/` 的旧 `read_file` 结果是例外：最新一个含已返回读取的 AIMessage 同批结果保留全文，其余旧批次即使位于最近 12 条内也使用带原读取参数的紧凑预览，避免重复重建历史；并行同批结果不得在模型首次看到前被裁成预览。该投影只改变当次模型请求，不修改 checkpoint、原始消息、图像、结构化 Output 或物理 receipts；只有正文被该投影省略的精确 receipt 读取可重放缓存正文，且这类恢复不计入重复循环轮数，正文仍可见的相同调用继续抑制并计入循环守卫。它在唯一 summarizer 的阈值计算之前执行，不新增第二个 LLM summarizer。同步和异步模型/工具路径都必须实现。
- **Stage 1→2 交接**: 原始病历与上游临床评估分别通过 `patient_input`、`clinical_context` 传递。v1 下上游输出保留完整临床字段和 claim，但长 `source_core_summary` 仅以带 evidence handle 的预览进入下游模型，执行参数和冗余 provenance 不进入该视图；下游引用省略文本前必须执行预览携带的 `read_request`，恢复原 offset、窗口和 section。原始 SA output 和最终 citation 数据不修改。

### 3.4 Orchestrator Review

- **文件**: `core/v9_orchestrator_graph.py`, `skills/universal_bm_mdt_skill/SKILL.md`
- **机制**: `node_orchestrator_review` 是单次 `with_structured_output(MDTFinalReport)` 调用，不封装为 deep agent。
- **职责**: Orchestrator 是 MDT 主席，负责综合 SA 输出、处理冲突、决定报告是否足够、生成多方案治疗路径和最终结构化 JSON。
- **权限**: 证据覆盖扫描、inline citation audit、Gate 1 失败等非崩溃问题应先交 Orchestrator 仲裁；代码层只做兜底，防止无限消耗或结构崩溃。

### 3.5 Citation Map 与物理溯源

- **输入端**: Python 将上游 SA 正引用映射为 `[REF-X]`，并在 Orchestrator context 中提供 REF 到完整 citation 的对照。
- **推理端**: Orchestrator 可以在正文和 `treatment_options.evidence_citation_ids` 中使用 `[REF-X]`，不需要手工复制长 provenance。
- **输出端**: Python 后处理必须把 `[REF-X]` 替换为可读 citation label，并把上游 SA 的 `tool_name`、`tool_args_json`、`source_core_summary`、`source_agent`、`evidence_level` 深拷贝回最终 `claim_citations`。
- **SA 引用草稿**: 五个临床 SA 的模型-facing `CitedClaimDraft` 只要求临床主张、真实 evidence handle、来源摘要、证据等级和审计类别；`verified/source_agent/tool_args/source_provenance/propagation_path` 等执行字段不暴露给模型。`core/specialist_output_hydration.py` 在提交边界恢复完整 `CitedClaim` 并用最终 schema 复验，Output 工具名称保持不变。患者事实必须显式使用 `claim_type="patient_observation"`，且只有在来源摘要为原始病历中具有临床信息量的原文子串时才标记为 `patient_record`，孤立词语、标点或外部来源标签不符合要求，否则按未绑定外部证据处理；其他证据等级只要没有执行来源也统一规范为 `unknown`，不得被文本启发式重新分类，REF 恢复不得把无执行来源声明改成 `N/A`，也不得覆盖 `unknown`；保存的空检索或失败回执不能再用模型摘要回填为有效正向证据；声明了 evidence handle 或 receipt ID 的引用必须先通过执行回执绑定，不能被患者事实分支豁免。默认与 pharmacy 模式都为这些 SA 记录并绑定真实执行回执；CLI 默认 `--evidence-reliability v1` 时启用 handoff v1，不再要求同时开启 pharmacy。无 pharmacy 的默认路径也会先独立审查已提交的 SA 修订，再进入 preflight；机械、临床和 SCR 源修复同样不依赖 pharmacy 标志。所有新运行保存源码 fingerprint，hydration 改动不能未经审查透明 resume。
- **Claim 交接**: REF map 是完整 claim 的唯一模型输入副本，SA Output 内嵌 citation 只保留 `claim_id/citation_ref`。模型默认逐字复制 source claim；审计给出精确 `replace` 时，模型只需保留目标 REF 并修订可见临床正文，Python 确定性绑定模型所见旧 claim（超长时使用带明确截断标记的投影），按规范化 REF、完整旧文 hash 与来源代次应用审核替换，preserved retry 必须使用 receipt 中完整 revision baseline 复核截断投影身份，模型不复制旧文或生成替换文本，截断投影不得直接进入终稿；目标 REF 完全缺失仍是结构失败。只有其他审计或临床综合确有需要时才写单来源 derived claim。模型只需提供 REF、claim、evidence level。
- **血缘**: Python 自动记录 `source_output_id/source_revision`、`claim_origin` 和 `derived_from_claim_ids`，审核指标分别统计 verbatim/derived 的支持失败。缺失代次、重复 active claim ID、claim/evidence level 内嵌额外 REF 属于结构失败，不能进入语义审核、warning admission 或终稿发布。
- **不变量**: 最终 JSON 不应保留只有 `[REF-X]` 的临时 citation；最终 Markdown 正文不应残留 `[REF-X]`。
- **审计**: Inline citation audit 检查正文可见引用是否能在最终 `claim_citations` 中找到有效执行回执和 provenance。`node_citation_verify` 只校验保存回执，不实时重跑工具；claim 语义审核按 claim、证据与患者记录指纹复用，报告级审核独立检查当前行文和临床安全。

### 3.6 Disease-Specific Prognosis

- **文件**: `skills/prognostic_scoring_skill/scripts/calculate_ds_gpa.py`
- **机制**: deterministic prognostic context 只提供模型适用性、所需变量、缺失变量和可计算分值；最终 Module 7 行文必须由 Orchestrator 写入 `prognostic_assessment`。
- **范围**: 支持 NSCLC、SCLC、breast、melanoma、GI、RCC 等脑转移疾病特异 GPA 思路。不能把所有患者套入 Lung DS-GPA。
- **缺失处理**: 缺 KPS/ECOG、年龄、脑转移数、颅外转移、分子亚型等关键变量时，应明确“无法可靠计算”，不得编造分值或中位生存期。

### 3.7 Patient Identity 与独立病例评估

- **当前模式**: 评估集中每个 Excel `id` 都是独立一次访问。不要按 `住院号` 合并，不要根据重复住院号推断 V1/V2/V3 序贯关系。
- **机制**: 运行时从 `--file` 和病历文本推断 `patient_id`、`patient_source_file`；`patient_visit_label` 默认是 `independent_case`，只是兼容字段名，不代表序贯 visit。
- **输出**: 患者身份元数据应写入最终 JSON/Markdown，便于医生核验病例来源。
- **索引**: `patient_session_index.json` 是遗留 opt-in 审计索引，默认不写入，也不得用于当前评估的 longitudinal context 注入。

## 4. 关键文件索引

| 文件/目录 | 角色 | 修改风险 |
|---|---|---|
| `core/v9_orchestrator_graph.py` | V9 LangGraph 主编排、Orchestrator review、failure arbitration、citation post-processing | 极高 |
| `core/v9_state.py` | 全局状态、reducers、trace 字段 | 高 |
| `core/sa_configs.py` | SA 注册表与工具/skill 暴露 | 高 |
| `core/clinical_sa_middleware.py` | 专科工具可见性、确定性历史投影、结构化完成边界 | 高 |
| `schemas/v6_expert_schemas.py` | SA 输出与最终报告核心 schema | 高 |
| `skills_sa/` | V9 专科 prompt、契约、测试 | 中高 |
| `skills/universal_bm_mdt_skill/` | Orchestrator 总报告 Skill 与 Markdown renderer | 高 |
| `skills/prognostic_scoring_skill/` | 预后评分适用性工具 | 中高 |
| `skills/molecular_evidence_tools/` | OncoKB、PubMed、drug label、ClinicalTrials 等工具 wrapper | 高 |
| `skills/oncokb_query_skill/reference/` | OncoKB 官方 API 文档与本地 wrapper 说明 | 中高 |
| `nodes/` | 独立 graph node 规格与测试 | 中高 |
| `tools/cross_agent_validator.py` | 跨 SA 一致性校验 | 中 |
| `tools/conflict_calculator.py` | KDP 统计冲突量化 | 中 |
| `scripts/query_session_state.py` | SQLite graph state 导出 | 中 |
| `scripts/dump_sa_trace.py` | SA deepagent trace 导出 | 中 |
| `workspace/traces/` | 本地运行产物，默认不作为代码变更提交 | 低 |

## 5. Skill 标准

### 5.1 Fat Skill Required

所有面向 Agent 的 Skill 至少应写清：

- **临床执行流程**: 如何读病历、提取决策变量、组织推理、生成首选/备选/应急方案。
- **工具契约**: 何时调用工具、参数如何填、返回字段如何解释、空返回不能推出什么结论。
- **外部 API 说明**: OncoKB、PubMed、DailyMed/openFDA、ClinicalTrials 等必须提供本地 reference 或官方文档摘录。
- **失败修复路径**: 查询失败、多关键词不同时命中、OncoKB 无 therapy_options、PubMed 检索太宽/太窄时，Agent 应如何调整。
- **证据输出**: 关键结论必须进入 `claim_citations`，并附 `source_core_summary`。
- **临床安全细节**: 药物推荐不仅要写疗效，还要写禁忌、肝肾功能、血液学、相互作用、围手术期和监测频率。

### 5.2 Agent 不需要背架构哲学

Skill 不应反复告诉 Agent “latent vs deterministic” 的哲学。Agent 需要知道的是：当前临床任务怎么做、工具怎么用、失败怎么修、输出怎么写。架构边界由 runtime 和工具设计保证。

### 5.3 OncoKB 使用约定

- V9 runtime 走 `skills/molecular_evidence_tools/scripts/api_tools.py::oncokb_query_skill`，base URL 为 `https://www.oncokb.org/api/v1`。
- Mutation 查询核心参数是 `hugoSymbol`、`alteration`、`tumorType`；`tumorType` 应使用临床肿瘤类型或 OncoTree code/name/main type。
- `nsclc_oncogene`、`cns_general`、`colorectal` 等是本地 `search_evidence` 的 `tumor_context`，不是 OncoKB `tumorType`。
- Agent-facing schema 固定为 `oncokb_query_skill(gene, alteration, tumor_type)`；`gene` 对应官方 `hugoSymbol`，`tumor_type` 对应 `tumorType`。endpoint、变异类型推断、常见 alias 和候选写法回退由实现内部完成；旧修复参数只供冻结历史实现使用。
- 如果返回 success 但无 level/therapy options，Agent 必须查看 `attempted_queries`，至多使用更准确的病历变异原文或本病例肿瘤类型补查一次；空结果不能解释为没有治疗证据。

### 5.4 Clinical Evidence Retrieval 使用约定

- 本地指南检索使用 `list_evidence_corpora()`、`search_evidence(query, corpus_id, max_results)`、`fetch_evidence_passage(corpus_id,start_line,end_line)` 三个 Agent-facing 工具。
- `list_evidence_corpora()` 是受控 `ls`；Agent 先看可用指南和 review corpus，再按临床问题选择 `corpus_id`。
- `search_evidence` 是受控 `grep`，不再按 `intent=pk_data/trial_efficacy/gene_variant` 拦截到 PubMed/OncoKB；指南里可以查基因、用药、PK、trial 或安全相关文字。
- `fetch_evidence_passage` 是受控 `sed -n`，每次最多返回 100 行物理文本，用于扩展上下文和生成可审计引用。
- `fetch_evidence_receipt(receipt_id, offset=0, max_chars=12000, section="")` 的公开默认值、实际窗口和 `next_read` 必须一致；显式传更小窗口仍然允许。分页增大不放宽引用约束：应读完的章节仍须连续覆盖，超长章节只可引用实际读取窗口。
- `drug_interaction_skill` 对 Agent 只暴露必填 `drug_a/drug_b`；`perioperative_safety_skill` 只暴露必填 `drug_name` 和可选 `procedure_type`；旧参数别名仅保留在原始工具函数中。
- 按 SWE-agent ACI 思路，`search_evidence` 如果命中超过 50 个唯一窗口，会返回 `stop.reason="too_many_hits"`；这不是失败，Agent 应缩窄 query 或换更具体的 corpus。
- 不要恢复按 `tumor_context` 自动推断 corpus 的新逻辑；旧调用形态只为兼容测试保留。

## 6. Legacy 边界

- `agents/` 已归档到 `archive/v8_legacy/agents/`。
- `skills/mdt_harness_workflow_skill/` 和 `skills/_agent_sources/orchestrator/mdt-harness-workflow/` 已归档到 `archive/v8_legacy/skills/`。
- `tools/aggregate_*.py` 和 `tools/audit_sampler.py` 已归档到 `archive/v8_legacy/tools/`。V9 优先通过 state、node 输出和 SQLite/checkpointer trace 获取数据。
- `utils/run_dir.py`, `utils/subagent_full_logging.py`, `core/budget_enforcement_middleware.py` 已归档到 `archive/v8_legacy/`。V9 新功能不应恢复这些依赖。

## 7. 开发红线

1. **每次实施改动后必须做独立对抗式审计**：调用一个具有独立上下文的 subagent，明确要求它先假设本次实现是错误的，沿上下游状态、路由、reducer、并发写入、任务身份、重试与终稿闭合路径挑错。主 Agent 必须逐条核实审计发现；确有错误时先修复并补回归，不能把 subagent 的“通过”直接当作真实病例通过，也不能用单元测试或 mock 冒充真实链路覆盖。真实病例耗时较长，因此提交冻结和重新运行前必须完成这一步，以代码审计降低返工成本。
2. 不要恢复根目录旧 `interactive_main.py`。
3. 不要从 V9 runtime import `interactive_main.py` 或旧 `agents/*_prompt.py`。
4. 不要把确定性路由、结构校验、安全不变量交给 LLM 自由发挥。
5. 不要让 formatter 生成临床判断。
6. 不要在病历未提供时硬填 KPS、治疗线、进展状态、病灶数量、最大径或中位 OS。
7. 不要把普通证据缺口设计成一键停机；优先交 Orchestrator 判断、修订或带警示放行。
8. 不要提交 `workspace/traces/` 的临时运行产物，除非明确要保存某个审计样例。

## 8. 推荐验证命令

修改 graph/state/schema/formatter/prognosis 后至少运行：

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m pytest -q \
  nodes/node_orchestrator_review/tests/unit/test_node_orchestrator_review.py \
  skills/universal_bm_mdt_skill/tests/test_format_report.py \
  tests/unit/test_v9_state.py \
  skills/prognostic_scoring_skill/tests/test_calculate_ds_gpa.py
```

修改 runtime 入口或完整流程后，再跑目标病例：

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python core/v9_orchestrator_graph.py -f patient_input/demo_set_a_field_packets/case_Case8_patient_demo_001_input.txt
```

批量跑当前 leakage-controlled field packets 时先 dry-run：

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python scripts/run_field_packet_batch.py --input-dir patient_input/demo_set_a_field_packets
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python scripts/run_field_packet_batch.py --input-dir patient_input/demo_set_b_field_packets
```

确认列表后再加 `--execute`。运行日志写入 `workspace/traces/batch_runs/`。

需要核查完整 state：

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python scripts/query_session_state.py --session <session_id>
```

需要核查某个 SA 内部行为：

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python scripts/dump_sa_trace.py --agent <agent_name> --session <session_id>
```
