# TianTan Brain Metastases MDT Agent — V9 LangGraph Refactor Branch

> **版本**: v9.0.0-beta (LangGraph Branch)
> **更新**: 2026-06-03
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
- **独立病例评估输入**: 当前评估不采用 V1/V2/V3 序贯访问设定。每个 Excel `id` 作为一次独立访问；默认输入目录为 `patient_input/demo_set_a_field_packets/` 与 `patient_input/demo_set_b_field_packets/`。运行时记录 `patient_id`、`patient_source_file` 和兼容字段 `patient_visit_label=independent_case`，但不默认写入或使用 longitudinal context。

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

### 4.3 Clinical Evidence Retrieval 查询约定

- Agent-facing guideline access 是三件套：`list_evidence_corpora()`、`search_evidence(query, corpus_id, max_results)`、`fetch_evidence_passage(corpus_id,start_line,end_line)`。
- 这三个工具分别对应受控 `ls`、受控 `grep`、受控 `sed -n`。它们避免 raw bash/JSON 转义问题，同时保留医生式“先找资料、再翻上下文”的工作流。
- `search_evidence` 不再按 `intent` 拦截 `pk_data/trial_efficacy/gene_variant`。指南可以包含基因、疗效、PK、药物安全或 trial 背景；PubMed/OncoKB/drug label 是补充证据源，不是由 guideline tool 硬路由决定。
- Agent 必须先从 `list_evidence_corpora()` 选择具体 `corpus_id`，不要让 Python 通过 `tumor_context` 替 Agent 决定该看哪本指南。旧 `tumor_context` 调用只为 citation replay/兼容测试保留。
- `fetch_evidence_passage` 每次最多 100 行；这是 SWE-agent ACI 中 file viewer window 的同类约束。
- `search_evidence` 若超过 50 个唯一窗口，会返回 `stop.reason="too_many_hits"`，要求 Agent 改写为更具体的临床短语。不要把这种 refinement stop 当作 gate failure。

### 4.4 Citation Map 与报告渲染

- Orchestrator synthesis 前，Python 会把上游 SA `claim_citations` 映射为 `[REF-X]`，供 LLM 在正文和 `treatment_options.evidence_citation_ids` 中轻量引用。
- Orchestrator 只负责写 `[REF-X]`；Python 后处理会把 REF 映射回完整物理 provenance，并把正文中的 `[REF-X]` 替换为可读 citation label。
- 后处理必须合并 REF-only citation 与物理 citation：若 LLM 输出了 `citation="[REF-3]"` 或 `evidence_citation_ids=["REF-3"]`，最终 JSON 中应保留对应上游 citation 的 `tool_name`、`tool_args_json`、`source_core_summary`、`source_agent`、`evidence_level`，而不是保留临时 REF。
- 同一物理 citation 只能在最终 `claim_citations` 中出现一次；重复引用应通过正文编号复用，不应复制多条 provenance。
- Markdown formatter 还会把可读 citation label 编号为 `[1]...[n]`，因此最终 `report.md` 正文不应再出现 `[REF-X]`。底部 “完整物理可审计引用清单” 的 `REF-X` 是审计表编号，不是正文显示编号。
- 如果同一 citation 被连续重复引用，formatter 应折叠相邻重复编号，例如 `[5][5]` 渲染为 `[5]`。

### 4.5 预后评估与 Module 7

- Module 7 是 Orchestrator 的临床综合输出，不是 formatter 的模板输出。
- Deterministic prognostic context 只提供：
  - 原发灶类别是否有适用 GPA 模型；
  - 需要哪些变量；
  - 当前病历/SA 输出中哪些变量存在或缺失；
  - 若足够时，给出可审计分值与来源。
- Orchestrator 必须根据上下文写明：可计算、不可计算、或只可作定性预后判断。关键变量缺失时，应明确缺失 KPS/ECOG、年龄、脑转移数、颅外转移、分子亚型等，而不是编造分值或中位 OS。

## 5. 当前待解决问题与已知不足

本节是 V9 当前 backlog。后续 Agent 不应把下面的问题误判为“已完全解决”；除非有测试、case run 和代码 diff 证明，否则这些问题都应继续跟踪。

### 5.1 报告质量与临床综合深度

- **参考文献密度仍需批量验证**: 最新样本中引用数量有所改善，但仍未证明在全部 demo_set_a/demo_set_b 病例中都能达到医生可用报告的证据密度。尤其要观察 PubMed、指南、OncoKB、drug label、ClinicalTrials 是否被按问题需要调用，而不是只依赖 NCCN/OncoKB 少量引用。
- **PubMed 使用不足**: 多个报告中 Orchestrator 最终正文很少采纳 PubMed 信息。需要区分三种情况：
  1. SA 没有充分调用 PubMed；
  2. SA 调用了但没有结构化进入 `claim_citations`；
  3. Orchestrator 看到了但没有纳入正文或 `treatment_options`。
  排查时优先用 `scripts/query_session_state.py` 和 `scripts/dump_sa_trace.py` 看 SA tool calls、structured_response 和 Orchestrator prompt。
- **多方案结构仍需检验**: `treatment_options` 已作为结构存在，但医生版报告是否真正呈现 A/B/C 或首选/备选/应急路径，需要批量 case review。不能让“综合治疗推荐”变成单一拍板结论；应体现适应证、禁忌、监测、失败后路径和患者状态条件。
- **Module 8 优先级可能过度偏向“分子重检”**: 已移除 formatter 硬编码“分子重检计划（最高优先级）”，但 Orchestrator 仍可能因为 prompt 或证据分布而把分子补检放在首位。需要观察是否合理：若当前急性 CNS 局部控制是主问题，报告应体现局部治疗优先级；分子补检应作为系统治疗决策支持，而不是替代当前治疗路径。
- **报告结论可能过早收敛**: 当前目标是给医生足够多样且可审计的选择，不是让 Agent 替医生拍板。若输出只给一个方案，应检查 SA skill 是否仍有“找到即停止”“max search calls”一类早停倾向，以及 Orchestrator 是否被提示为“秘书式总结”而不是 MDT 主席综合。

### 5.2 Citation 与证据结构问题

- **正文实际引用 vs SA 完整证据池尚未分层**: 目前最终 `claim_citations` 可能携带所有正向 SA evidence，而不只正文实际使用的 citation。这有利于审计完整性，但会让 Markdown 底部引用表出现正文没有用到的药品标签或文献。后续应考虑结构上拆分：
  - `used_claim_citations`: 正文实际 inline 引用；
  - `evidence_pool`: SA 收集但未被最终正文采用的证据。
- **REF-X 映射仍需批量压力测试**: 已修复 REF-only citation 合并和去重，但还需要覆盖更多坏输入：
  - Orchestrator 写 `[REF-1][REF-1]`；
  - 正文写可读 label，但 `claim_citations` 写 REF；
  - `treatment_options.evidence_citation_ids` 写 `REF-1`，正文没写；
  - LLM 写不存在的 `REF-999`；
  - LLM 混用 `[REF-1]` 与 `[PubMed: PMID ...]`。
  对不存在 REF 的情况，应给 Orchestrator 具体返修信息，而不是直接把流程卡死。
- **Inline citation audit 仍可能误判显示层 label**: 已处理 `Drug label:` 等前缀，但 citation label 规范仍在演化。若未来出现 `FDA label`、`DailyMed`、`Local guideline`、`NCCN CNS` 等同义显示，audit 应标准化匹配，不能因展示文字变化误判为无 provenance。
- **EGR/SCR 双 1.0 仍可能被 auditor veto**: 之前出现过 EGR=1.0、SCR=1.0 但 `pass_threshold=false` 的情况。当前已有 failure arbitration，但仍需要保留回归测试：数值阈值通过时，如果 auditor 额外 veto，Gate 1 必须显示具体 veto reason，并交 Orchestrator 仲裁，而不是只打印 “FAIL”。

### 5.3 OncoKB 与外部 API 问题

- **OncoKB 命中质量未完全证明**: 已加入官方 API reference、参数说明和 fallback 参数，但仍需批量验证synthetic/de-identified demo cases中 `hugoSymbol`、`alteration`、`tumorType`、OncoTree code/name 的组合是否正确。不能只依赖 Python fallback 猜测 tumor type；SA 必须能根据官方文档调整请求。
- **OncoKB 空返回解释风险**: `success=true` 但无 `therapy_options` 或 level，不等于“没有治疗证据”。可能是 tumorType 命名、alteration 格式、endpoint family、reference genome 或 API coverage 问题。SA 必须写明查询尝试与限制，必要时补查指南/PubMed/CIViC/药品标签。
- **drug label 引用映射易产生噪音**: 药品标签适合支持禁忌、剂量、监测，但如果正文没有使用，最终引用表不应让医生误以为该药被正式推荐。该问题与 `used_claim_citations/evidence_pool` 分层相关。
- **live API rate limit 和网络失败需要明确状态**: 外部工具失败时应把 `rate_limited`、`auth_missing`、`network_error`、`empty_result` 区分开，不能统一写成 “N/A” 或“未查询到”。这些状态应进入 `source_core_summary` 或工具返回结构，便于 Orchestrator 判断证据强度。

### 5.4 预后评估与独立评估输入缺口

- **Module 7 新闭环需要重新跑病例验证**: 旧报告 rerender 不能证明预后评估已修复，因为 Orchestrator 原始 JSON 可能仍缺 `prognostic_assessment`。必须用新代码重新跑病例，检查 Module 7 是否由 Orchestrator 输出，且没有 formatter 硬编码 OS/DS-GPA。
- **Disease-specific GPA 仍是有限实现**: 当前 deterministic context 支持常见 DS-GPA 类别，但仍需持续校准：
  - 不同癌种 GPA required factors 是否完整；
  - 分子因素是否按最新模型纳入；
  - GI-GPA、breast-GPA、melanoma-GPA 等来源和分层是否足够精确；
  - 原发灶未知或罕见肿瘤时是否正确退回定性预后。
- **独立病例输入已成为当前评估前提**: 新输入由 `tools/patient_data_processor/scripts/build_source_packets.py` 生成，默认目录为 `patient_input/demo_set_a_field_packets/` 和 `patient_input/demo_set_b_field_packets/`。旧 `patient_input/demo_set_a/`、`patient_input/demo_set_b，0402/` 仅作历史对照，不能作为新评估默认输入。
- **序贯决策暂不启用**: `patient_session_index.json` 只保留为显式 opt-in 的 legacy 审计索引。当前评估不得把重复住院号解释为 V1/V2/V3，也不得自动读取同一患者历史报告注入本次 Orchestrator context。
- **输入字段泄漏控制仍需守住**: Agent 输入不得暴露 `入院诊断`、`出院诊断`、`诊疗经过`、`出院时间`、`病理诊断` 的字段名或内容；这些字段属于决策/结局信息。病理或分子线索若出现在 `现病史` 等允许原文字段中，则保留原文，由 SA 自行阅读判断。
- **病历事实抽取仍可能漏关键变量**: 年龄、KPS/ECOG、脑转移数、最大径、颅外转移、治疗线数、当前是否进展等仍依赖文本表达和 SA 输出。代码层只能提供保守抽取；不确定时必须保持 unknown，不能让 regex 或 prompt 默认补全。

### 5.5 Gate、Arbitration 与稳定性问题

- **普通质量问题不应硬停机**: 证据少、引用密度不足、局部字段缺 citation、SA 覆盖不足等应优先进入 Orchestrator preflight/failure arbitration，生成可执行返修指令。只有结构崩溃、无限循环兜底、严重安全不变量违规才应 hard block。
- **Orchestrator arbitration budget 需要继续校准**: 当前预算避免无限消耗，但可能在可修复 citation 问题上过早耗尽。后续应记录每次 arbitration 的 stage、reason、action、remaining budget，并在 report warning 中展示。
- **SA 二次委派能力仍需观察**: 已支持 specialist revision path，但需要验证 Orchestrator 是否能针对具体 SA 给出足够明确的返修指令，例如“radiation SA 补查 fSRT vs WBRT 剂量约束”“primary oncology SA 补查三线以后药物选择及禁忌”。
- **checkpointer/trace 不能成为隐藏黑盒**: SQLite trace 与 SA trace 已可导出，但需要确保每次运行都能恢复完整 state、messages、tool calls、tool results、structured_response。若某个 Agent 的内部推理或工具调用没有落盘，应优先修 trace recorder，而不是只看最终 report。

### 5.6 代码层已知不足

- **V9 runtime 仍是大文件主编排**: `core/v9_orchestrator_graph.py` 仍承担太多职责，包括 graph node、routing、citation post-processing、report IO、patient index、prognostic extraction。后续应逐步下沉到 `nodes/*/scripts` 和专门 helper，但不能在稳定性未验证前做大规模重构。
- **schema 兼容层仍有历史包袱**: `schemas/v6_expert_schemas.py` 仍是 V9 共享 schema 核心，名字来自旧版本。不要仅因命名删除；但新增字段必须同时更新 schema、formatter、node tests、SA skill。
- **formatter 与 citation post-processing 边界仍需收紧**: formatter 可以编号、去重、展示，但不能补 clinical content。若发现 formatter 根据字段缺失自行生成医学解释，应立即移回 Orchestrator/schema。
- **测试覆盖不等于 E2E 临床稳定**: 当前 unit surface 可通过，但 live LLM、live OncoKB、PubMed、drug label、复杂中文病历输入仍可能失败。每次改动都要区分 mock/unit 通过和synthetic/de-identified demo cases通过。
- **`.gitignore` 与测试目录冲突**: 一些新增 tests 曾被 `.gitignore` 泛规则覆盖，需要 `git add -f`。后续应检查 `.gitignore`，避免重要回归测试默认不入库。
- **worktree 仍有大量未提交 legacy 删除/归档噪音**: 当前提交没有纳入大量旧文件删除和 scratch/output/traces。后续做 legacy cleanup 时应单独提交，避免和 runtime bugfix 混在一起。
- **CHANGELOG 曾被大幅替换**: 当前 V9 分支的 `CHANGELOG.md` 已转为 V9 视角，历史 v8 changelog 内容不再完整保留在根文件。若需要保留完整历史，应明确迁移到 archive 文档，避免文档历史丢失。

### 5.7 下一轮建议验证清单

1. 用最新代码重新跑 demo_set_a 至少 3 个代表病例：NSCLC、GI、CRC/其他实体瘤。
2. 对每个 session 导出 `session_state.md` 和关键 SA trace，核查 PubMed/OncoKB/drug label 调用是否进入 `claim_citations`。
3. 检查最终 JSON 是否包含 `patient_id`、`patient_visit_label=independent_case`、`patient_source_file`、`prognostic_assessment`、多方案 `treatment_options`。
4. 检查最终 Markdown 正文是否无 `[REF-X]`、无 `[4][4]`、无 Python `None`、无 formatter 硬编码 Module 7。
5. 检查 citation table 是否区分正文实际引用和证据池；在正式实现分层前，至少人工标注该噪音风险。
6. 对失败 case 优先看 arbitration decision 和 revision requests，而不是只看最后 Gate FAIL。

## 6. 开发红线

### 6.1 分支与测试
- **禁止修改 main 分支**: 所有 V9 重构必须在 `v9-langgraph-refactor` 分支（worktree）中进行。
- **测试先行**: 修改路由或 Skill 后，必须运行对应的 `tests/test_v9_triage_e2e.py` 等。
- **状态追踪**: 所有的系统干预必须通过 `messages` 数组注入，严禁使用全局变量。

### 6.2 V8.5 Legacy 解耦红线（HARD BLOCK）

以下行为**一律禁止**，任何 Agent 读到此文档后不得绕过：

| 禁止行为 | 原因 | 正确做法 |
|---|---|---|
| `from interactive_main import *` 或任何符号 | `interactive_main.py` 是 v7.1/v8.5 入口，import 时启动 heartbeat 线程、v8.5 budget middleware、全局可变状态 | 将 SA 配置迁移到 `core/sa_configs.py` |
| 引用 `interactive_main.py` 中的任何变量（`imaging_sa` 等） | 同上 | 在 `core/sa_configs.py` 中按 v9 格式重定义 |
| 在图节点中使用全局可变状态（`_tool_call_count`、`_force_stop` 等） | 破坏 LangGraph 的无副作用节点假设，导致并发竞态 | 所有状态放入 `MDTState` |
| 硬编码数值 mock（`kendall_w=0.85`、`"Mock report from {agent_name}"` 等） | 掩盖真实错误，违反 Tripwire B | 接入真实实现或在 `problem.md` Anti-goals 中声明延期 |
| LLM 输出自由文本用于路由判断 | 不确定性引入决策路径 | 路由必须经过确定性 Python（`triage_resolver.py` 模式） |

### 6.3 Orchestrator 架构红线

- `node_orchestrator_review`（MDT 报告）= **单次 LLM 调用** + `with_structured_output(MDTFinalReport)`，禁止封装为 deep agent。
- `node_cross_validate` = **纯 Python**，禁止调用 LLM，必须调用 `tools/cross_agent_validator.py`。
- 每个 orchestrator 行为（triage、validate、debate、review）必须是独立 LangGraph 节点，不允许合并为单一 deep agent 节点。
- Formatter、gate、audit、post-processing 可以修正结构、引用和展示，但不得新增临床判断。任何治疗方案、预后判断、优先级排序、警示放行都必须来自 Orchestrator 或 SA 的结构化输出。

## 7. 推荐验证命令

核心图或 schema 变更后至少运行：

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m pytest -q \
  nodes/node_orchestrator_review/tests/unit/test_node_orchestrator_review.py \
  skills/universal_bm_mdt_skill/tests/test_format_report.py \
  tests/unit/test_v9_state.py \
  skills/prognostic_scoring_skill/tests/test_calculate_ds_gpa.py
```

如果修改 OncoKB、PubMed、drug label 等 live 工具，优先跑 mock/unit；只有在明确需要验证外部接口时再开启 live 测试标志。

当前病例端到端验证顺序：

```bash
# 先确认会跑哪些 leakage-controlled independent cases
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python scripts/run_field_packet_batch.py --input-dir patient_input/demo_set_a_field_packets
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python scripts/run_field_packet_batch.py --input-dir patient_input/demo_set_b_field_packets

# 确认列表后再执行；日志写入 workspace/traces/batch_runs/
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python scripts/run_field_packet_batch.py --input-dir patient_input/demo_set_a_field_packets --execute
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python scripts/run_field_packet_batch.py --input-dir patient_input/demo_set_b_field_packets --execute
```
