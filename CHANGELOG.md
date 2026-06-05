# Changelog (V9 LangGraph Refactor Branch)

本项目的所有 V9 架构重构变更都将记录在此文件中。

---

## [v9.0.0-beta.4] - 2026-06-03

### Agent-Evidence Interface 与输入治理

#### 1. Clinical Evidence Retrieval 改为 corpus-first
- `list_evidence_corpora()` 改为 Agent-facing 受控 `ls`：返回当前可见指南/review corpus，Agent 自行按临床问题选择 `corpus_id`。
- `search_evidence` 改为 `search_evidence(query, corpus_id, max_results)`，对应受控 `grep`；旧 `search_evidence(query, tumor_context, intent, max_results)` 只保留为 citation replay/兼容入口。
- `fetch_evidence_passage(corpus_id,start_line,end_line)` 对应受控 `sed -n`，行范围上限从 80 调整为 100 行，便于 SA 像医生查指南一样扩展上下文。
- 删除旧 `intent=pk_data/trial_efficacy/gene_variant` 自动 STOP route；指南工具不再阻止 Agent 在指南中查基因、用药、trial、PK 或安全相关内容。
- SA guideline scope 放宽为可见全 corpus，避免按本地 `tumor_context` 过早拦截跨指南检索。

#### 2. SWE-agent ACI 风格检索护栏
- 参考 SWE-agent 的 summarized search 和 100-line viewer 思路：`search_evidence` 超过 50 个唯一候选窗口时返回 `stop.reason="too_many_hits"`，提示 Agent 缩窄 query，而不是返回长列表。
- 搜索窗口先做确定性词法匹配，再优先保留 exact phrase / all-token 高置信窗口，降低长句被部分词命中误判为过宽的风险。
- 新增回归测试覆盖 `too_many_hits`、100 行 fetch cap、真实 sandbox 中泛词 refinement 与具体临床短语命中。

#### 3. Corpus catalog 自动发现
- `corpus_catalog.py` 支持自动发现 `workspace/sandbox/Guidelines/**/*.md` 下未手工登记的 Markdown 文件，作为 review-tier `auto_*` corpus 暴露给 Agent。
- 避免指南更新后必须同步修改工具代码；人工 metadata 仍用于核心 practice guidelines 的优先级和范围标注。

#### 4. 输入数据预处理方向
- 当前评估默认使用 leakage-controlled independent-case field packets：
  `patient_input/demo_set_a_field_packets/` 与 `patient_input/demo_set_b_field_packets/`。
- 旧 `patient_input/demo_set_a/` 与 `patient_input/demo_set_b，0402/` 仅作历史对照；不得把重复住院号解释为 V1/V2/V3 序贯访问。
- Agent 输入不得暴露 `入院诊断`、`出院诊断`、`诊疗经过`、`出院时间`、`病理诊断` 等决策/结局字段。
- 新增 `scripts/run_field_packet_batch.py`，默认 dry-run，显式 `--execute` 后按 field-packet 输入串行运行 V9 graph，并将日志写入 `workspace/traces/batch_runs/`。

## [v9.0.0-beta.3] - 2026-05-29

### 报告稳定性、预后评估与引用闭环修复

#### 1. 疾病特异预后评估闭环
- 新增/重构 `skills/prognostic_scoring_skill/scripts/calculate_ds_gpa.py`，将预后评分从单一 Lung DS-GPA 思路改为疾病特异 GPA 适用性检查。
- 支持 NSCLC、SCLC、breast、melanoma、GI、RCC 等脑转移预后模型的适用性判断；GI 覆盖胃癌、贲门/GEJ、食管癌、结直肠癌等别名。
- 工具输出 `applicable`、`can_calculate`、`score_system`、`required_factors`、`missing_factors`、`factor_points`、`score`、`median_os_months` 与来源，避免在变量缺失时强行生成分数或 OS。
- `node_orchestrator_review` 注入 `Deterministic Prognostic Context`，要求 Orchestrator 填写 `prognostic_assessment`；formatter 只负责渲染，不再硬编码治疗意图、DS-GPA 或中位生存期。
- 修复年龄和颅外转移抽取：支持 `年龄 61`、`61岁`、`肺及颅内转移`、`双肺多发转移`、肝/骨/淋巴结等表达。
- 新增预后评分单元测试，覆盖 GI-GPA、缺失变量、未知原发灶不强行套用评分等场景。

#### 2. LangGraph State reducer 修复
- 新增 `core/v9_state.py::merge_dict_state`，用于 dict channel 的并行写入合并。
- `deterministic_skill_results` 从 `operator.add` 改为 `merge_dict_state`，修复并行节点写 dict 时的运行时崩溃：
  `TypeError: unsupported operand type(s) for +: 'dict' and 'dict'`。
- 新增 `prognostic_context` state 字段，保留 deterministic prognostic context 供 trace 与后续审计使用。
- 新增 state reducer 回归测试，明确 list append 与 dict merge 的边界。

#### 3. REF-X Citation Map 后处理修复
- 修复 `_merge_report_citations`：当 Orchestrator 输出临时 `[REF-X]` citation 或 `evidence_citation_ids` 时，Python 后处理会解析回上游 SA 的完整物理 citation。
- 最终 `claim_citations` 不再保留 REF-only 临时条目；会深拷贝对应物理字段，包括 `tool_name`、`tool_args_json`、`source_core_summary`、`source_agent`、`evidence_level`。
- 增加 citation identity 去重，避免同一物理 citation 同时以 `[REF-X]` 和真实 label 出现在最终 JSON。
- 保留 Markdown 层相邻重复引用折叠，例如 `[4][4]` 输出为 `[4]`。
- 新增 Orchestrator review 单测，覆盖 REF 临时条目解析、物理 citation 合并与 deterministic prognostic context prompt 注入。

#### 4. 原发肿瘤 SA 不确定性建模
- `PrimaryOncologyOutput.kps_score` 允许 `null`，避免病历未提供 KPS 时渲染为 Python `None` 或诱导 Agent 编造。
- `PrimaryOncologyOutput.treatment_line` 允许 `null`，新增 `treatment_line_certainty` 与 `treatment_line_summary`。
- 更新原发肿瘤 SA Skill：不得因为患者进入 MDT 就默认“进展”；治疗线数只有在开始/停止序列和进展/换药原因清楚时才可精确计数。
- Markdown 渲染对 `unknown/ambiguous` 治疗线显示“未能精确判定”，而不是硬填数字。

#### 5. Markdown 渲染边界收紧
- Module 7 仅渲染 Orchestrator 输出的 `prognostic_assessment`，不再由 formatter 自行生成临床解释。
- KPS 缺失时显示“未提供”，不再显示 `None`。
- `prognostic_assessment` 纳入正文 citation 编号化范围。
- 新增 formatter 单测，覆盖无硬编码预后、Orchestrator 预后文本渲染、治疗线不确定展示、KPS 缺失展示。

#### 6. 文档与协作协议
- 更新 `CLAUDE.md`、`AGENTS.md`：固化 Thin Harness / Fat Skill、REF-X citation map、state reducer、预后评估、治疗线不确定性、患者序贯索引等当前协作规则。
- 明确 formatter、gate、audit、post-processing 不得新增临床判断；临床判断必须来自 SA 或 Orchestrator 结构化输出。
- 明确 `gh` CLI 不属于 runtime 前提；推送可用 git CLI，PR 创建才需要 GitHub CLI。

## [v9.0.0-beta.2] - 2026-05-27

### 稳定性与证据系统升级

#### 1. OncoKB Fat Skill 与工具修复
- 将 OncoKB 官方 API Info 本地化到 `skills/oncokb_query_skill/reference/oncokb_api_info_official_2026-05-14.md`。
- 新增 `skills/oncokb_query_skill/reference/oncokb_tool_request_implementation.md`，向 Agent 披露 V9 runtime 实际请求代码、endpoint families、认证 base URL 与可调整参数。
- 明确 OncoKB `tumorType` 必须使用临床肿瘤类型或 OncoTree code/name/main type，禁止把本地 `search_evidence` 的 `tumor_context`（如 `nsclc_oncogene`、`cns_general`）传给 OncoKB。
- `oncokb_query_skill` 增加可控修复参数：`endpoint_hint`、`alteration_candidates`、`tumor_type_candidates`、`reference_genome`，允许 SA 在不手写 URL/JSON 的情况下修正 endpoint、alteration 和 tumorType。
- 分子病理 SA 与原发肿瘤 SA 的 Skill 已更新：OncoKB 空结果不得直接解释为“无治疗证据”，需查看 attempted queries 并在必要时补一次修复查询。

#### 2. Fat Skill 方向固化
- 更新 `CLAUDE.md`：明确 “Thin Harness, Fat Skills” 是当前开发标准。
- Skill 不再向 Agent 灌输架构哲学，而应提供临床执行流程、工具契约、外部 API 参数说明、失败修复路径和 CitedClaim 写法。
- 强化分子病理与药物安全任务：靶点缺失时应补充分子检测建议；涉及药物推荐/备选/排除时应补充禁忌、监测、肝肾功能、血液学与围手术期安全信息。

#### 3. Citation Map 与报告引用后处理
- Orchestrator 前置 SA citation map，将上游 `claim_citations` 映射为轻量 `[REF-X]`，降低 LLM 复制长 provenance 的负担。
- Python 后处理负责将 `[REF-X]` 替换为可读 citation label，并从上游 SA cache 深拷贝完整物理字段到最终 `claim_citations`。
- Inline citation audit 保留为一致性检查：正文可见引用必须能在结构化 `claim_citations` 中找到可回放 provenance。
- Inline citation audit 兼容后处理显示前缀，例如 `Drug label: <source>` 会匹配结构化 citation 中原始 `<source>`，避免因显示层美化导致误判。
- Markdown formatter 会将可读 citation label 编号为 `[1]...[n]`；最终正文不保留 `[REF-X]`，底部完整物理引用表中的 `REF-X` 是审计编号。
- 修复 Markdown 中相邻重复正文引用的展示问题，例如 `[5][5]` 会折叠为 `[5]`，不改变 JSON provenance。
- 修复最终 Markdown 的展示模板：`overall_confidence` 也纳入正文引用编号化；`local_cns_penetration_db` 等本地 CNS 药物库标签会被编号化；Module 2 专科原始证据列表会过滤内部证据缺口占位并去重。
- Module 8 不再硬编码“分子重检计划（最高优先级）”，改为中性标题“分子检测与证据补全”。真正的方案优先级以 `mdt_consensus` 与 `treatment_options` 为准。
- Module 4 不再使用旧模板硬编码 KDP 仲裁行；Markdown 现在渲染真实 `treatment_options` 与 SA `kdp_votes`，避免出现伪造的 `Level 4 / 0.88 / 1.2 cm` 等模板值。

#### 4. Trace 与 SQLite 审计工具
- 既有 `scripts/query_session_state.py` 可从 `workspace/traces/mdt_sessions.db` 读取主图完整 state、SA 聚合输出、审计结果和最终报告；默认写入对应 session 目录的 `session_state.md`，需要终端同步输出时使用 `--print`。
- 新增 `scripts/dump_sa_trace.py`，可从 `workspace/traces/sa_traces/<agent>.db` 只读导出每个 SA deepagent 的内部 messages、tool calls、tool results 和 structured_response，便于核查 Agent 实际推理轨迹与工具使用。
- 新增患者身份元数据：运行时从 `--file` 命名或病历文本推断 `patient_id`、`patient_visit_label`、`patient_source_file`，写入最终 JSON/Markdown，并维护 `workspace/traces/patient_session_index.json`，为同一患者多次来访的序贯决策检索提供稳定入口。

#### 5. 门控策略调整
- SA 证据不足、引用密度不足等质量问题优先交由 Orchestrator preflight review 仲裁并生成明确返修指令。
- 硬终止只保留给结构崩溃、无限消耗兜底和不可放行的安全不变量；普通证据缺口应进入修订循环或带警示放行。

## [v9.0.0-beta] - 2026-05-13

### 架构彻底重构 (The "Skillify" Major Refactor)

> **触发**: 复盘 v8.5.x 系统不稳定性，引入 Garry Tan 的 "Latent vs. Deterministic" 范式与 10 步 Skillify 清单。
> **目标**: 废除 `interactive_main.py` 的庞大同步循环，转向 LangGraph 驱动的异步状态机架构。

#### 1. 核心框架演进
- **LangGraph State Machine**: 建立 `core/v9_orchestrator_graph.py`。使用有向无环图 (DAG) 编排 MDT 全流程。
- **Deterministic Reducers**: 在 `core/v9_state.py` 中引入 `operator.add` 和 `add_messages`。并行节点（如多个专科 SA）的输出现在可以安全地在 State 中自动合并，消除了原本分散的全局变量和文件查找逻辑。
- **Memory Persistence**: 集成 `MemorySaver` checkpointer，支持会话状态的持久化与断点续传。

#### 2. 分诊层 (Phase 0) 治理
- **路由逻辑下沉**: 创建首个标准 Skill `skills_orchestrator/triage_skill/`。
- **Latent 剥离**: Orchestrator (使用 gpt-5.4-nano) 仅负责提取临床指征 (`TriageIndicators`)，不再自主决定召唤哪些专家。
- **Deterministic Resolver**: 引入 `triage_resolver.py`。用纯 Python 代码实现指征到专家的强制映射逻辑（如：有占位效应必唤神外）。

#### 3. 专家层 (Specialists) 集成
- **Agent-as-Subgraph**: 修改 `call_specialist` 节点，支持通过 `.invoke()` 拉起 `deepagents` 编译的独立子图。
- **Unified A2A Context**: 所有 SA 的输出 JSON 均被自动包装为 `AIMessage` 并追加到全局 `messages` 数组中。Orchestrator 合成报告时直接读取上下文消息，无需再进行文件搜索。
- **鲁棒解析**: 增强了对 SA 返回内容的 JSON 提取逻辑，支持从 `tool_calls` 和文本 Markdown 块中安全提取结构化数据。

#### 4. 质量与验证 (Test-Driven Development)
- **E2E 临床测试**: 新建 `tests/test_v9_triage_e2e.py`。首次实现了包含 LLM 认知断言的集成测试，覆盖了复杂病例与 CUP 病例的自动分诊准确性。
- **隔离开发**: 通过 `git worktree` 建立了 `TiantanBM_Agent_V9_LangGraph` 独立工作区，确保重构过程不污染 `main` 分支。

#### 5. Legacy 产物整理 (2026-05-14)
- **旧入口归档**: 将 v8 DeepAgents 入口 `interactive_main.py` 归档至 `archive/v8_legacy/runtime/`，避免与 V9 LangGraph 主入口混淆。
- **旧脚本归档**: 将旧 cleanup / batch / smoke / diagram 脚本集中到 `archive/v8_legacy/scripts/`。
- **旧文档归档**: 将 v5-v8 架构、运行参数、批量测试、路线图文档集中到 `docs/archive/v8_legacy/`。
- **新增 V9 布局说明**: 新建 `docs/v9/REPO_LAYOUT.md`，明确 Active V9 Surface、Shared Clinical Core 与 Transitional Debt。
- **新增清理审计**: 新建 `docs/v9/LEGACY_CLEANUP_AUDIT.md`，记录已归档、已移出 active tree、暂时保留的 legacy 边界。
- **根 TODO 重置**: 将旧 v8.2 TODO 归档为 `docs/archive/v8_legacy/TODO_v8_2.md`，根目录 `TODO.md` 改为 V9 LangGraph backlog。

#### 6. Legacy 清理第二轮 (2026-05-14)
- **AGENTS 协议切换**: 根 `AGENTS.md` 改为 V9 LangGraph 协作协议，默认入口指向 `core/v9_orchestrator_graph.py`。
- **旧 Prompt 层归档**: 将 `agents/` 移至 `archive/v8_legacy/agents/`；V9 SA prompt 以 `skills_sa/*/SKILL.md` 为单一来源。
- **Prompt Registry 迁移**: `evaluation/prompt_registry.py` 改为哈希 `skills_sa/*/SKILL.md` 与 `skills_orchestrator/triage_skill/SKILL.md`，不再动态导入旧 `agents/*_prompt.py`。
- **v8 Harness Skill 归档**: 将 `skills/mdt_harness_workflow_skill/` 与 `skills/_agent_sources/orchestrator/mdt-harness-workflow/` 移至 `archive/v8_legacy/skills/`。
- **v8 run_dir 聚合器归档**: 将 `tools/aggregate_claims.py`, `tools/aggregate_sa_outputs.py`, `tools/aggregate_votes.py`, `tools/audit_sampler.py` 移至 `archive/v8_legacy/tools/`。
- **旧 setup/diagram 脚本归档**: 将 `scripts/setup_workspace.py` 与 `scripts/render_research_problem_diagram.py` 移至 `archive/v8_legacy/scripts/`。
- **v8 runtime helper 归档**: 移除 `utils/llm_factory.py` 对 `utils/subagent_full_logging.py` 的兼容导入，并将 `utils/run_dir.py`, `utils/subagent_full_logging.py`, `core/budget_enforcement_middleware.py` 移至 `archive/v8_legacy/`。
- **共享工具 CLI 去 run_dir 化**: `tools/cross_agent_validator.py` 与 `tools/conflict_calculator.py` 的 CLI 不再读取 `active_run_dir.txt`，调试时必须显式传入 JSON 文件。
