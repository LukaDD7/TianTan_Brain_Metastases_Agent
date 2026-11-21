# Changelog (V9 LangGraph Refactor Branch)

本项目的所有 V9 架构重构变更都将记录在此文件中。

---

## [Unreleased] - 2026-11-19

### Clinical Agent Harness 减负与接口收敛

- 参考 DeepSeek Harness 的 scoped tool schema 与 deterministic tool-result pruning：专科改用 `create_clinical_agent` 组装，不注册通用 TODO、task、execute 或写文件工具及对应系统提示；imaging 仅保留只读影像文件能力，模型披露和 ToolNode 执行使用同一专科边界，evidence policy 继续兜底。sandbox 与 `/skills/` 使用一致的只读组合路由，`pdf-inspector` 协议只披露实际可用的页文本/页面工具。
- 新增只影响当次模型请求的旧证据结果投影：保留最近 12 条消息，对更早的 receipt 结果保留来源、短预览、准确句柄和 `next_read`。原始 checkpoint、receipts、结构化 Output 和图像内容不变；投影在唯一 summarizer 的阈值计算之前执行，同步/异步路径一致。
- `fetch_evidence_receipt` 的 v1 实际分页上限与公开默认统一为 12000 字符，`next_read` 和修复说明同步；实际读取的证据窗口可直接绑定引用，只有临床结论需要整节覆盖或聚合完整 section 时才继续读取，不再为组装引用强制翻完整个章节。
- Agent 注册层为 OncoKB、药物相互作用和围手术期查询提供窄 schema；原始函数及旧参数继续用于历史 citation replay。
- SA inner model 遥测通过 `metadata.agent_name` 记录真实专科，便于比较请求数、上下文大小、耗时和工具行为。
- Stage 1→Stage 2 交接将原始病历与上游评估分离；下游模型保留完整临床结论，但长证据原文改为带 `read_request` 的预览，恢复原 offset/section 后重读，不再重复携带 replay 参数和冗余 provenance。完整药品 section 聚合快照显式记录父来源和范围，从 section 起点连续恢复，避免 tail-first citation 只能恢复尾窗。原始 SA output 与最终 citation 不变。
- 专科修订预算按 base、reviewed、preflight 独立计数；prepare 持久化带请求哈希的授权快照，dispatch 不再用已变化的任务状态反推预算。awaiting exact-output review 优先且同批未生成请求可恢复原授权，不重复计费；legacy dispatch 不再执行未计数的 schema recovery。
- primary schema repair 只允许补齐已声明 `coverage_review.gap_ids` 的确定性子集，不允许借修复增删或替换临床对象；pharmacy 撤回支持分组 ID 和精确边界，pending/保留/驳回不会被误判为撤回完成。
- 最终执行指标分别记录 `sa_base_revision_count`、`sa_reviewed_revision_count` 和 `sa_preflight_revision_count`；真实 Case17 旧 checkpoint 回放确认两个专科可按一次 preflight 授权继续生成。
- Receipt 解析将完全相同的重复持久化行视为同一逻辑回执；checkpoint 读取按原始消息顺序恢复多 attempt，避免后续 ordinal 污染前一次 ID。无正文的失败标签不再提示无效章节读取，而是明确要求撤回 CitedClaim 并移入 obligations/findings/limitations；失败检索仍不能作为临床证据。
- Pharmacy 修订路由在恢复已持久化或新读取收据后重新计算当前任务，不再跳过 exact-output review 或重复追加 reducer 行。resolved verdict 严格绑定 Output ID/修订代际：同代重放保持幂等，新世代重新出现的 workflow/binding 缺陷会重开任务、保留旧 verdict 并审核新 Output；legacy 仅 Output ID 的同代 verdict 不再购买空任务 generation。
- 终稿执行失败优先于 SA 预算耗尽仲裁：结构化报告合同错误可按原有一次性授权重新生成，不再被提前误判为 SA repair budget exhausted；重试仍绑定请求 ID/attempt，再次失败确定性停止。
- 真实 Case17 receipt-dedup 对照运行约 76 分钟后仍未交付终稿：204 行 receipt 均为唯一 ID，pharmacy 最终 Output 通过审核，但未闭合任务从 39 降至 5；228 次模型请求、约 3324 万请求字符说明重复检索和全专科质量返修仍是主要性能瓶颈。
- 后续 report-execution 对照运行约 75 分钟、231 次模型请求、30,111,212 请求字符后仍未发布终稿。第三份报告虽在 checkpoint 中执行完成，但 primary 最新 Output 已因治疗史和剂量合同错误失效；旧报告和旧 complete receipt 被错误用于继续返修，绕过 SA completion 阻断。
- 报告节点现在统一拒绝失败、缺失或畸形的当前专科 Output，并在模型调用前作废旧报告、Gate、引用与时长派生状态；仲裁不得把来源执行失败改道为报告重写。Graph 级 schema recovery 要求显式 rejected-Output 可恢复证明，同一 checkpoint 已做过正式修复或只有后置校验错误时确定性停止，不重复购买修复。
- 畸形 Output 历史不再使 schema recovery 或 submitted review 崩溃；缺失记录后的同 finding 新 Output 必须重新进入 exact-output review，不能复用旧 resolved verdict。相关回归 317 passed；完整 V9 + evidence reliability 为 1195 passed、1 skipped、2 failed，两个失败仍是外置卷 symlink 未挂载的 batch-runner mkdir 错误。独立对抗审计已关闭本轮发现，但修复后的全新真实病例尚未运行，不能称为端到端交付通过。
- 终稿 claim 改为默认逐字交接、必要时单来源 derived：Python 自动记录来源 Output ID/代次、origin、父 claim 和修订 ID，模型不再填写 source agent、verified 或物理 replay 字段。审核指标在沿用原 SCR/EGR 规则与阈值的同时，分组报告 verbatim/derived/unclassified 的支持与失败数量。
- Orchestrator 的 REF map 保留完整 claim，SA Output 内嵌 citation 仅保留 REF 指针；上一轮 Case17 无模型回放中上下文由 159,914 降至 130,714 字符（-18.26%），52 条 claim 均恰好出现一次。旧终稿的 48 条 derived 中 20 条支持失败，仅作为风险定位，不代表新实现已提高 SCR。
- 缺来源代次、重复 active claim ID、claim/evidence level 内嵌额外 REF 均为结构失败；inline fatal 不能经仲裁错标阶段、warning admission、checkpoint 直接调用或 artifact 发布绕过。legacy citation merge 同样保留并校验不同 claim，audit reuse fingerprint 绑定来源代次和 origin。独立对抗审计三轮发现均已修复并复核闭合；本轮未启动新真实病例。
- 最终完整 V9 + evidence reliability 回归为 **1209 passed、1 skipped、2 failed**；两个失败仍为 `workspace/traces/batch_runs` 外置卷 symlink 未挂载导致的 batch-runner mkdir 错误，不能称为全套全绿。真实 SCR、总时延与端到端交付尚未验证。
- 真实 Case17 验证补全审核后恢复边的注册，terminal 与 artifact 共用 source-review closure；开放或损坏 ledger（包括 falsy 非字典值）不能发布。撤回披露接受与 Output 一致的“删除/移除”及字母数字分组 ID，同时否定、计划动作、跨 claim 保留和 ID 前缀边界继续 fail closed。保存的 r2 pharmacy 四项任务经一次真实独立审核全部 resolved，未重做检索。
- 三个独立真实 Case17 线程均未交付终稿或执行 Gate：r1 暴露恢复缺边，r2 暴露撤回披露误阻断，r3 因 pharmacy rev5 临床列表结构修复失败保留 5 项未闭合。故新 Orchestrator 的真实 SCR、血缘和端到端交付仍待验证；r2/r3 分别为 124/143 次模型请求、约 1552/2108 万请求字符，不能宣称性能或质量已经改善。最新完整回归为 **1212 passed、1 skipped、2 failed**，两个失败仍为上述既有外置卷问题。
- 后续 Case17 r4 在 123 次模型请求后因 pharmacy rev0 的非法证据 claim ID（`Unknown evidence claim_id ... ['ph_004], ']`）失败，没有终稿或 Gate。r5 记录 161 次模型请求、194 个 receipt 和 100 次 pharmacy 工具调用，21 项任务中 17 项 resolved、4 项 unresolved，仍无终稿或 Gate；这些旧运行中的问题不能当作当前源码已修复的证据。r6 在 arbitration 后的 SQLite commit 报 `sqlite3.OperationalError: database or disk is full`，无终稿或 Gate；当时工作目录 `df -h .` 约余 20Gi，仅记录实际异常，不据此臆测根因。
- 修订闭合现在只允许在独立模型 verdict 为 `resolved` 时附加机械缺失误判作为辅助证据，模型 `unresolved` 不再被机械结果覆盖。Local pharmacy patch 每个任务最多尝试两次，非法/越界 attempts 不能继续本地补丁；非逐字 quote、无效 schema 等补丁错误生成 failed revision 并进入仲裁，不使 graph 崩溃，也不提交 continuation receipt delta。同批存在上游专科修订时，pharmacy 等其新 Output join 后再执行，避免基于即将过期的 hash 白白生成并重复消耗预算。
- `core/local_pharmacy_patch.py` 已纳入运行 source fingerprint，但不加入旧 checkpoint 的 execution-only resume 白名单。上述边界定向回归为 **282 passed**，transport/fingerprint 文件为 **35 passed**；完整 V9 + evidence reliability 回归为 **1311 passed、2 skipped、2 failed**，两个失败仍为 `workspace/traces/batch_runs` 外置卷 symlink 未挂载导致的 batch-runner mkdir 错误，不能称为全套全绿。全新真实病例结果另见运行记录，未实测前不宣称 SCR、Gate 或端到端交付改善。
- 第二轮独立对抗复审提出的 3 个 P1、2 个 P2 已先做失败反例再修复：旧 checkpoint 中顶层机械 resolved 与嵌套模型 unresolved/blocked 的矛盾状态必须重审，terminal currentness 同步拒绝；local patch 只给实际选中的任务计 attempts，混合 capped/eligible 任务在普通预算耗尽后仍执行可用 patch，再进入仲裁；continuation/prompt/apply 共用 failed-revision 边界；aggregate join 保留 pharmacy 原授权，已提交代次不能借续跑重复生成或双扣预算。相关回归 **336 passed**，最新完整回归 **1317 passed、2 skipped、2 failed**，两个失败仍仅为上述外置卷 mkdir 问题；复审结论和全新 r7 尚待实测。
- 第三轮复审的两个组合 P1 也已建立失败反例并修复：上游差评先修复，deferred pharmacy 保留原授权但不使用 rejected context；local patch Output 不再冒充整篇 pharmacy 提交，local 不得抢跑已授权整篇续跑。质量修复保留被 pharmacy aggregate 遮蔽的上游差评任务，合并批次只给新上游修复计费。正评/负评延长 join 与 local 竞争相关回归 **338 passed**；完整回归 **1319 passed、2 skipped、2 failed**，两个失败仍仅为上述外置卷 mkdir 问题。
- 后续独立终审又复现连续差评仲裁单独释放 pharmacy、local 正评吞掉整篇授权，以及 local resolved 后续跑 full Output 未重新进入 exact review 三个 P1。修复后，无新上游授权时只保留 deferred marker 并允许 local patch；local resolved clinical task 在 full prepare 时迁移为以 local Output 为 baseline 的 pending task，full Send 携带原指令，full Output 重新审核且旧 verdict 进入 superseded history。最终独立复核无剩余 P0/P1/P2，定向回归 **339 passed**；完整回归 **1320 passed、2 skipped、2 failed**，两个失败仍仅为上述外置卷 mkdir 问题。
- **全新真实 Case17 r7 仍未交付**：独立 thread 运行 23,046.3 秒，记录 188 次模型请求、24,220,236 请求字符、179 个 receipt 和 92 次 pharmacy 工具调用；local patch 节点执行 1 次，但最终 latest-Output 指标为 0。19 项任务中 11 项 resolved、7 项 unresolved、1 项 pending。Pharmacy rev5 最终仍因 systemic bundle 引用非法 claim ID（`ph? — 无可用标签claim，见 evidence_obligations.ph_ob_apatinib`）失败，terminal 为 `missing_clinical_execution_provenance` 与 `submitted_revision_unresolved`，没有终稿 JSON/Markdown，Gate 1/2/3 与 SCR/EGR 均未执行。54 个源文件 hash 与当前工作树一致；`returncode=0` 只表示进程结束，不能称为临床交付通过。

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
