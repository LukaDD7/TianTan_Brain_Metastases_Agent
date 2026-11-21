# V9 Harness Efficiency and Bounded Delivery Plan — 2026-11-15

## Objective

Reduce avoidable model/context/review work while preserving exact evidence, independent clinical review and truthful terminal delivery. The goal is a measurable live improvement in time-to-audited-report, not a larger retry budget or a lower quality threshold.

## Evidence from current runs

- Case17: pharmacy revisions 0–10, 235 pharmacy tool calls, largest recorded pharmacy prompt ~162k tokens, 23 report revisions.
- Case33: pharmacy revisions 0–8, task count 16→70, three report generations, third audit incomplete at two-hour timeout.
- Case21: pharmacy revisions 0–2, complete report and audit, EGR 0.982 / SCR 0.896, Gate 1 passed with later gates unexecuted.
- Current default DeepAgents 0.5.3 summarization without model profile starts at 170k tokens and keeps six messages. Large tool-result offload exists, but revision prompts repeatedly include full history and broad context.

## Non-negotiable boundaries

1. No automatic `resolved`, `direct`, clinical approval or citation manufacture.
2. Mechanical receipt/binding admission remains separate from independent exact clinical review.
3. Local patches must preserve all untouched fields, exact Output history and evidence provenance.
4. New/changed findings are reviewed; unchanged exact findings are not re-purchased for review.
5. Terminal `stop`, incomplete audit, unavailable Output and exhausted generation budgets cannot be bypassed.
6. Research reports may be delivered with explicit unresolved status; incomplete execution cannot be relabelled as passed.
7. Every live case uses an independent thread/SQLite/trace, reviewed commit, identical model routes and evidence manifest. Recovery and new frozen batch results are reported separately.

## Work packages

### P1 — Model-aware bounded compaction

- Supply the actual Boyue/DeepSeek model profile where supported.
- Add deterministic early tool-argument truncation and summarization settings.
- Preserve structured task identities and physical evidence handles in Python state, not free-text summaries.
- Do not stack a second DeepAgents summarizer.

### P2 — Targeted local pharmacy patch path

- Support bounded patches for evidence-handle/source-quote and narrowly scoped non-clinical execution corrections.
- Supply only the target field, relevant source/read instructions and existing output fragment, rather than the full clinical bundle.
- Reuse the existing structured Output and append a new exact generation; never mutate immutable historical records.
- Revalidate schema, physical binding and workflow projection before exact review.
- Do not use local patches to invent a dose, recommendation, prognosis or clinical conclusion.

### P3 — Task-scoped evidence projection

- Replace broad receipt-index repetition with finding/drug/source-filtered discovery metadata.
- Read full text only through actual `fetch_evidence_receipt` executions.
- Preserve append-only physical receipts and replay exact reads instead of re-querying when valid.

### P4 — Review and report audit reuse

- Preserve exact resolved/blocked verdicts for unchanged findings.
- Audit only changed report claims plus clinically affected context; retain identities and receipts for unchanged claims.
- Stop after repeated identical defects or non-improving audit cycles and save the truthful research/incomplete outcome.

### P5 — Runtime/resource controls and observability

- Keep `TIANTAN_SA_DEBUG=0` default; SQLite and physical receipts remain the audit trail.
- Store new runtime data under `/Volumes/LQ1000/TiantanBM_runtime`.
- Record per-node execution counts, prompt sizes where available, revision counts, receipt counts and terminal reasons.
- Avoid duplicate patient/context/receipt payloads and unbounded console logging.

## Verification ladder

1. Unit tests for context compaction, patch identity, untouched-field preservation, exact review routing, and fail-closed terminal behavior.
2. Synthetic end-to-end test: local patch → physical admission → independent review → report/audit or truthful terminal stop.
3. Real read-only replay of a saved failing case to confirm reduced prompt payload and no duplicate generation.
4. Live bounded case test with real LLM, recording actual execution/audit/report outcome and resource use.
5. Compare against same-case baseline only where model route/evidence/input are identical; otherwise label results as non-randomized reference, not causal proof.
6. Deliver a short doctor-question assessment only for fresh research reports, including unsupported judgments and remaining deficiencies.

## Implementation and verification status — 2026-11-16

- P1: model-aware DeepAgents compaction is registered; adapters without an optional writable `profile` no longer fall through to an unintended direct LLM call. Structured-output tests remain bounded.
- P2: evidence-handle and verbatim patient-quote local patches append exact Output revisions, preserve other clinical fields, and must pass mechanical admission followed by independent exact-output clinical review. A synthetic LangGraph test verifies one patch, one admission and one review with no whole-pharmacy regeneration.
- P3: initial and revision pharmacy contexts now use compact source/read discovery handles, with drug links derived from structured options, obligations and citation text. No full evidence text is included in the directory. `scripts/replay_pharmacy_projection.py` provides model/API-free replay of frozen state; physical receipts and source-hash inputs are unchanged.
- P5: graph nodes have concurrency-local execution counters; central LLM retries and provider watchdog callbacks record only request text character counts, duration where available, status/error class and available numeric token usage. Inner DeepAgent turns are counted at the callback boundary, not only at orchestrator fallback calls. `final_checks.json` contains bounded execution/revision/receipt counters and never prompt/report text.
- Replay of six available Case21 checkpoints is saved in `synthetic/harness_projection_replay_case21_20261116.json`. Example: `case21_closure_contract_20261105-case21-r1` reduced the legacy directory from 50,381 to 42,709 characters (168→53 projected receipts). A separate transport-retry terminal checkpoint grew to 82,178 characters for 33 open tasks (228→97 receipts), so P3 is not uniformly smaller and needs per-task observation in live runs.
- P4: `core/audit_reuse.py` binds per-claim verdict reuse to the exact claim evidence and clinical report wording. Changed/new claims receive independent audit; old partial/transport recovery remains on its exact-ID path. Graph tests cover unchanged verdict preservation, changed-evidence invalidation, complete/incomplete coverage and pending-only transport recovery. This is engineering reuse, not automatic clinical approval.
- Core unit tests: 610 passed, 1 skipped with two tests deselected because `workspace/traces/batch_runs` is a symlink to an unavailable external volume. Those two batch-runner tests are not claimed as passing.
- Pharmacy/evidence/report suites: 228 passed, 1 skipped; with the recommended orchestrator/state/prognostic tests, 256 passed, 7 skipped.
- **One bounded live synthetic probe** (`scripts/probe_live_pharmacy_patch.py`, `harness-local-patch-20261116-r3`) completed a real local patch (1,363 request characters) and independent exact-output review (3,384 request characters), preserving untouched fact checks and clearing mechanical binding. The independent reviewer returned `unresolved`, so terminal status remains `submitted_revision_unresolved`; no report or approval was manufactured. This verifies fail-closed live behavior, not a completed clinical case or universal patch acceptance. The probe ran from the reviewed base plus this working-tree implementation; its summary records that provenance explicitly.
- **Case21 bounded live run ended unresolved**: `harness-case21-worktree-20261116-r1` produced no report, pharmacy stage, audit or gate evaluation. The primary-oncology SA reached 231 recorded tool calls and three generations. Its V1 literal rejection, V2 treatment-history/reference defects, repeated 300-second stalls, broad structured-completion prompts (68,753/73,809 characters) and a 192,629-character clinical arbitration request were execution failures, not a clinical Gate rejection. A terminal `revise_sa` decision was dropped because no report existed. This run predates P4 and the direct formal-repair changes; it is not a clean frozen baseline or successful clinical case.
- **Formal repair implementation after that run**: `core/schema_repair.py` projects only the actual rejected Output and deterministic tool feedback, excludes evidence-body replay, and validates with the exact configured schema. `core/schema_recovery.py` allows one graph-scoped execution-only recovery after the ordinary budget, never for transport errors or pending exact reviews. `call_specialist` performs one direct structured correction without a new DeepAgent continuation; failure is terminal and success enters normal mechanical admission and independent exact-output review. Deterministic arbitration no longer sends the patient record for this machine-state decision. A LangGraph regression covers `revise_sa → direct correction → fresh valid Output → awaiting clinical review`, including the one-attempt stop.
- **Live Case21 checkpoint probe (2026-11-17)**: `scripts/probe_case21_schema_repair.py` uses a new thread and a re-keyed copy of the primary SA checkpoint, never resumes the old graph, never reruns evidence retrieval, and preserves original evidence provenance for binding. The corrected `harness-case21-schema-repair-20261117-r7` probe produced a schema-valid V2 Output in one direct repair, with **0 new SA tool calls**, `cns_penetrance_level=null` preserved, and a **76,767-character** structured request completed in **102.8 seconds**. Mechanical admission passed, physical evidence binding returned **0 findings**, and the independent exact-output reviewer returned `resolved` for the formal schema-repair task. The saved Output/review is in `synthetic/harness_case21_schema_repair_20261117_r7/`; source SQLite hashes were unchanged. A prior `r5` attempt failed closed on `APIConnectionError`, and `r6` was rejected as an evidence-scope probe error; neither is counted as success. This verifies the saved rejected-Output repair path, not a complete fresh case, pharmacy/report audit, Gate pass or universal clinical approval.
- Offline replay of Case21's 380-message primary trace produces a 64,009-character repair context with two deterministic feedback messages (1,343 characters), down from the earlier 95,806-character projection; the rejected clinical Output is retained intact. This is a prompt-size observation, not proof of model or clinical success.
- **Second live Case21 checkpoint probe**: `harness-case21-schema-repair-20261117-r8` again produced a valid V2 Output with zero new SA tool calls, zero binding findings and an independent `resolved` formal-review verdict. Provider-correlated telemetry records one **76,849-character** request completed in **107.3 seconds**, with provider-reported **41,016 prompt / 28,072 completion / 69,088 total tokens**. This is a large model output, not proof that request size is universally reduced or that provider token accounting matches local character counts. Full clinical and Gate approval remain unevaluated.
- **Early-rejection and transport follow-up**: the first still-rejected Output now enters one direct formal repair instead of resuming a full DeepAgent; an admitted Output cannot retrigger repair from stale rejection history. Scoped projections retain error paths and citation identities, remove evidence prose, fail closed on oversized structures, and require complete corrected Output validation. Provider retries use typed transport errors and suppress repeated large-request resends. Request IDs correlate start/terminal telemetry, duration and provider token usage when supplied. `tests/unit/test_harness_next_repairs.py` covers these boundaries; live first-error full-case behavior remains to be validated.
- **Full live Case17 execution**: `synthetic/harness_live_case17_20261118_r1/` used a new thread/SQLite/trace and the fixed Boyue/DeepSeek route. It ended unresolved after about 33 minutes, without a final report or Gates. The primary-oncology SA completed in one generation with 69 recorded tools (no Case21-style primary schema loop). Pharmacy completed two generations/84 tools and an exact 13-task review: 9 resolved and 4 unresolved. The saved task ledger then exposed an early-END routing defect. A bounded reviewed-local-patch route now avoids another whole-SA generation for eligible evidence/quote findings while retaining ordinary budgets for clinical findings.
- **Local Case17 probes**: `scripts/probe_case17_pharmacy_local.py` isolates unresolved pharmacy findings without rerunning the case. A one-finding patient-quote patch used a 1,028-character prompt and reached a complete independent review, but the reviewer correctly returned `unresolved`: the submitted quote was not demonstrated to be an original-chart substring. Deterministic continuation replay can clear physical binding, but does not itself establish clinical resolution. Withdrawn claims now require visible rationale/next-step disclosure instead of failing review projection merely because the claim is absent. These are fail-closed engineering checks, not a clinical approval. Next implementation work should replace free-model patient-quote guessing with exact source alignment and preserve one exact review per locally patched Output.
- No full batch has been run. P4 has no live full-case validation. Per-node budget/terminal-stop refinement and broader live case verification remain open; offline replay and synthetic live probes are not clinical or causal evidence. The required `/Volumes/LQ1000/TiantanBM_runtime` volume is unavailable, so probe artifacts are under this worktree's `synthetic/` directory. Checkpoint recovery still requires its reviewed-commit/source-fingerprint checks; this implementation is not implicitly authorized to resume an old Case21 checkpoint.

## Scoped tools and deterministic request projection — 2026-11-18

- DeepSeek Harness 的相关设计已核对：model-facing schema 与执行定义分离、按 agent scope 限制工具、先进行确定性 tool-result pruning 再决定是否需要摘要。这里复用这些边界，不引入其插件框架。
- 基线 Case17 (`harness-live-case17-20261118-r1`) 最终保存的 154 次完成模型请求累计 26,017,568 请求字符和 10,083,058 prompt tokens，其中 58 次请求超过 20 万字符；主要成本来自历史反复重放。primary/pharmacy 分别出现 32/33 次 receipt 翻页，并实际尝试通用 TODO、文件和 shell 工具。
- 本轮实施按专科隐藏无关工具，只对带证据句柄的旧 ToolMessage 做确定性请求视图投影，并保留精确恢复入口。原始 checkpoint 和 receipts 不修改，最近消息、Output、图像及 legacy 无句柄内容不投影。
- receipt v1 的公开/实际默认分页统一为 12000，显式 6000 的旧调用保持兼容；binding 的章节覆盖规则未放宽。OncoKB 与药物安全工具使用窄 Agent schema，旧签名仍供 replay。
- Stage 1→Stage 2 不再把上游 JSON 拼进 `patient_input`。v1 的下游模型视图保留临床字段和 claims，将可恢复的长 `source_core_summary` 截为 1200 字预览并保留 evidence handle，省略 replay 参数与冗余 provenance；原始输出和 receipts 不变，省略文本必须先重读再引用。
- 旧 Case17 trace 的无模型前缀回放（141 个 AI turn，仅消息、不含 system/tools）中，旧证据投影单独从 52,516,863 降至 38,551,907 字符（-26.6%）。Stage 2 初始任务包是另一主要瓶颈；放疗样例加入上游交接投影后从 254,963 降至 162,897 字符（-36.1%）。合并两类投影后，同一回放为 36,162,157 字符（-31.1%），超过 20 万字符的消息前缀从 110 个降至 81 个。这些是保存轨迹上的确定性视图测量，不是新病例的 provider token 或延迟结果。
- 后续同一 Case17 新 thread 运行只作为非随机对照观察；请求数、累计字符、prompt tokens、最终状态和临床审核分别报告，不把单元测试或单次模型运行称为严格因果证明。

### 独立对抗审计与第二轮修复

- 独立审计确认：旧组装中默认 summarizer 先于用户中间件；imaging 在 standard 模式缺少隐藏工具的执行阻断；上游非零 offset 预览若只保留 handle 会重读到错误窗口；省略短 hits 后 `truncated/read_required` 会被重置；三个自定义模型中间件缺少异步实现。主 Agent 逐项复现/核实，不接受“测试通过”代替审计。
- 修复后专科通过 `create_clinical_agent` 直接组装所需 middleware 和工具，不再注册通用 TODO/task/shell/写文件工具或其通用提示；隐藏工具即使被模型主动调用也会收到确定性 denial。同步和异步模型/工具路径一致。
- 唯一 summarizer 仍在，但确定性 history projection 现在位于其 token 阈值计算之前。真实 fake-model graph 回归证明：原始 60,000 字 receipt 投影后低于阈值时只发生一次结构化 Output 模型请求，不先进行 LLM 摘要。
- 上游长摘要预览携带最小 `read_request`，保留原 offset/max_chars/section；真实 receipt 回归逐字验证非零窗口的 text/hash 一致。hits 省略现在保持 `truncated=true`、`read_required=true`。raw patient/derived context、原始 Output、checkpoint 与最终 citation 仍不修改。
- 二次审计补全两个闭合缺口：完整 label-section 聚合快照由 binding 显式记录父来源、selector 与总字符数，下游从 section 起点连续执行 `next_read`；tail-first 的 17000 字反例已逐字恢复。普通单窗口仍保留原非零 offset，不用聚合规则猜测 raw-body 来源。
- imaging 的 sandbox 与 Skills 通过只读 `CompositeBackend` 使用一致的 `/skills/` 虚拟路由；`pdf-inspector` 改为实际可用的注册文档页文本/页面工具协议，不再披露 execute、analyze_image 或写文件步骤。同步/异步真实 agent 回归均验证 Skill 披露和正文读取，未开放通用执行权限。
- graph 不再与专科工厂重复组装 middleware；工厂是唯一组装点，避免 mock/替换边界及真实运行使用不同栈。直接 formal repair、checkpoint resume 与 fresh-Output 原回归保持通过。

## Revision authorization and schema closure — 2026-11-18

- Base、reviewed、preflight 修订分别记账。Reviewed 保留次数绑定到具体 owner/finding；只有该 owner 唯一一个差评任务时才允许省略 finding ID。Preflight 不再消耗 base，也不能授权同批普通请求。
- `node_prepare_sa_revisions` 写入带请求哈希、分类计数和原请求列表的授权快照；`dispatch_sa_revisions` 只执行匹配快照，不再通过减计数反推授权。旧 checkpoint 的无快照 dispatch 不会执行隐式、未计数的 schema recovery。
- Awaiting exact-output review 不会被 prepare 重开。若它暂时阻断同批其他 SA，review 后恢复原授权、过滤已闭合请求，不重复消耗预算；实际 generation  join 后清除快照。
- Primary 的 coverage review 修复仅允许填入已声明 gap ID 或删除未知引用，结果必须是原引用的原子集；对象列表和 citation 身份不可借 schema repair 改写。Pharmacy 撤回识别使用精确 ID 边界和 finding/分句关联，不自动替代独立临床审查。
- 独立对抗审计复测通过；相关回归为 320 + 106 passed。真实 Case17 旧 checkpoint 回放只消耗一次 preflight，base 保持 2，并向 pharmacy revision 1、primary revision 2 分发。新的完整病例用于验证实际 Output、后续 review、Orchestrator 和 Gates，进程退出码本身不作为临床闭合证据。

## Receipt loop, fresh revision recovery and review closure — 2026-11-19

- 重复调用键按真实 tool 函数签名执行 `bind + apply_defaults` 后规范化；revision seed 与 graph loop detector 共用同一实现。省略默认参数与显式传默认值不再被当成不同调用。scoped receipt reader 对精确重复读取返回终止性的 `duplicate_call_suppressed`，不会再次读取同一物理窗口。
- 专科循环检测从完整消息历史重算未完成 tool calls，兼容同一 assistant turn 的并行 ToolMessage。检测到 `ToolCallLoopDetected` 后进入有界 structured completion，不继续给 DeepAgent 追加同一工具循环。
- `json_regex` 不再直接满足专科 Output admission，避免 receipt JSON 被误当成药学 Output。普通 revision 的 schema recovery 只检查 `all_messages[len(prior_msgs):]` 的新增消息，旧 rejected Output 不再截获当前 raw-text/error 修订；完整历史仍用于 evidence workset。
- Structured completion 使用 180000 字符的总上下文上限，patient、revision、prior output、recent messages 和 workset 全部计入。过大 workset 按完整 source 省略并记录 `completion_context_omissions`，不截断 evidence handle。
- 实际读取的证据窗口即可用于引用绑定；只有临床结论确实要求整节覆盖或完整 section 聚合时才 continuation，不再为了组装引用强制读完整个章节。旧 whole-section 修订任务迁移为精确窗口修复，pharmacy 聚合 prompt 与 SA Skills 使用同一规则。
- 有旧 clinical verdict 时，新 revision baseline 绑定已审核 generation，旧 verdict 进入 `superseded_clinical_review` 并要求新 Output，避免同 identity 冲突重审。Submitted Revision Review 保存审核前任务基线，仅对历史合并后状态为 `complete` 的任务应用 verdict；冲突 review 保持 awaiting，不写入冲突 clinical review。
- Revision aggregate 删除使用可序列化的 `key=None` tombstone，仅对原 ledger 已存在的 key 生效；state reducer、checkpoint recovery、artifact、dispatch 和 currentness 均保留删除语义。`live_task_ledger` 不再把字符串/list 等损坏任务过滤掉，损坏项必须受控拒绝或计为 invalid/open，不能 fail-open。
- 独立对抗审计已逐项复核冲突 verdict、tombstone serde/recovery 和损坏任务 fail-open，未发现新的高优先级阻断。定向恢复/审核/收口回归 **195 passed**；完整 V9 **1047 passed, 1 skipped, 2 failed**；证据可靠性 **124 passed**。两个失败均为既有 `workspace/traces/batch_runs` 外置卷未挂载导致的 batch-runner mkdir 错误，与本次代码路径无关，不能称为完整套件全绿。
- **真实 Case17 首轮验收未交付**：新 thread `harness-live-case17-receipt-loop-fix-20261119-r1` 约 53 分钟、162 次记录模型请求后以 `submitted_revision_unresolved` 结束，没有 report 或 Gate 结果。Radiation 正常完成；pharmacy 记录 64 次模型请求、123 次工具调用（含 Output 工具），重复读取受到 `duplicate_call_suppressed` 和 loop detector 限制，但最终仍有 39 个未闭合任务。终态保存在 `synthetic/harness_live_case17_receipt_loop_fix_20261119_r1/`；returncode=0 只表示脚本结束。
- 对该 checkpoint 的实物核查发现两个独立 harness 缺陷：state 的 194 行 receipt 只有 174 个唯一 ID，完全重复行使 `resolve_handle` 误报 12 个 `unknown_or_ambiguous_run_handle`；同一读取有多个 attempt 且只有后一次被持久化时，旧恢复器用后续 ordinal 重放前一次，无法恢复原 ID。另有 7 个不是物理丢失，而是模型把无正文的失败标签包装成 CitedClaim，违反既有 Skill，应移至 obligations/findings/limitations 并清除 evidence links。
- 修复后 resolver 按唯一 receipt ID 解释重复持久化行；checkpoint 读取在独立顺序 replay store 中重建 attempt，再经正文、参数、身份和父回执校验后准入。失败标签返回明确的 `retrieval_failure_is_not_clinical_evidence` 修复指引，不放行临床证据。原始 194 行真实 checkpoint 离线重绑定从 19 个错误降为上述 7 个可执行 disclosure 错误，衍生 workflow 错误从 29 降为 27；这不是新病例或临床闭合证据。
- 后续独立对抗审计继续发现并重开了路由边界：已持久化 receipt 的 delta=0 路径不得跳过 exact review；无 receipt 恢复时刷新后的 workflow finding 不得丢失；旧世代 resolved verdict 不得遮蔽新世代同名 matrix/binding 缺陷；legacy 仅 Output ID 的同代 verdict 不得触发空任务 generation。修复统一使用 Output ID/修订代际判断，跨代重开保留 `superseded_clinical_reviews`，同代重放保持幂等。
- 最新定向回归 **218 passed**；完整 V9 + evidence reliability **1183 passed, 1 skipped, 2 failed**。两个失败仍为 `workspace/traces/batch_runs` 外置卷未挂载的 batch-runner mkdir 错误。独立审计逐项复现上述边界，终审未发现剩余 P0/P1；这只是代码与合成反向场景结论，不等于真实病例通过。
- **真实 Case17 receipt-dedup 对照已结束但未交付**：`harness-live-case17-receipt-dedup-fix-20261119-r1` 约 76 分钟、228 次模型请求、33,239,462 请求字符；204 行 receipt 有 204 个唯一 ID，重复持久化未复现。Pharmacy rev3 成功且独立审核完整，未闭合任务从 39 降至 5（32 resolved），但首轮报告 Gate 1 为 EGR 0.933 / SCR 0.588，触发六专科、20 个质量返修请求。第二次报告请求因 `systemic_assessment.treatment_history.7` 的“末次给药不等于永久停药”合同校验失败，最终无报告、无 Gate 2/3，`final_artifact_status=unresolved`。终态位于 `synthetic/harness_live_case17_receipt_dedup_fix_20261119_r1/`；脚本 returncode=0 不代表交付。
- 上述失败暴露了确定性路由优先级错误：无报告且 SA 预算耗尽时，SA exhaustion 分支先于已有 report execution recovery 返回，导致可重试的 `structured_report_contract_failure` 被误停。修复后仅非 `report_execution` 失败进入 SA exhaustion；终稿恢复仍严格绑定 request ID/attempt，一次性重试失败则停止，不扩大预算。新增回归覆盖 SA base/reviewed 均耗尽时的首次恢复与二次失败停止。
- 真实旧 checkpoint 离线调用新仲裁得到 `revise_report → node_orchestrator_review`（`orchestrator_final_report:2`、attempt=1、仲裁 LLM 0 次），未恢复旧 graph 或续跑旧线程。独立对抗审计未发现 P0/P1，并验证真实节点连续两次失败严格停止、成功报告不受陈旧授权影响、非报告 SA schema recovery 保持不变。定向回归 **283 passed**；完整 V9 + evidence reliability **1184 passed, 1 skipped, 2 failed**，两个失败仍为外置卷未挂载导致的 batch-runner mkdir 错误。新 thread `harness-live-case17-report-execution-fix-20261119-r1` 的端到端结果见下节；pharmacy 重复检索和全专科质量返修仍是未解决的性能瓶颈。

## Source execution guard and recovery closure — 2026-11-19

- **Report-execution 对照仍未交付**：`synthetic/harness_live_case17_report_execution_fix_20261119_r1/` 运行 4500.381 秒，记录 231 次模型请求、30,111,212 请求字符和 203 个唯一 receipt。第三份报告的 execution receipt 为 complete，但只存在 checkpoint，没有发布 JSON/Markdown。Gate 1=false、Gate 2/3=null，EGR=0.9167、SCR=0.5577；任务账本 31 项中 29 项仍 open，终态原因为 `missing_clinical_execution_provenance` 与 `submitted_revision_unresolved`。
- 根因不是终稿 schema recovery 本身：primary 最新 rev2 的 `PrimaryOncologyOutputV2` 校验失败，包括把末次给药写成永久停药以及两个剂量缺单位/证据；质量返修期间旧 `final_report` 和旧 complete execution receipt 仍被当成可修改的当前报告，因而绕过 `sa_completion_passed=false`，继续购买第三份报告和审计。该线程没有证据证明新终稿 schema recovery 被触发。
- SCR 低分也不能归因于物理回放丢失：23 条计零 claim 中 19 条物理回放 verified，18 条为 `semantic_support_status=partial`，另外 5 条虽 direct 但 `patient_applicability=uncertain`。主要问题是 claim 混合来源事实、推断和未覆盖内容；不能通过放宽 SCR 或全量重查解决。
- 报告、失败阶段推断、仲裁路由和 terminal/artifact checks 现在共享 unavailable-source 语义，覆盖失败、缺失和畸形 Output。报告 guard 在任何报告模型调用前作废旧报告、Gate、citation/inline audit、duration 等派生状态；来源执行失败只能走精确 SA 修复或有界停止，不能改道 `revise_report` 或 admission。
- Graph 级 schema recovery 只在 `schema_recovery_available=True` 时授权。当前正式路径会显式记录该证明；同一 checkpoint 已做 formal repair、fallback 没有 rejected Output、primary/pharmacy 后置校验失败及 legacy 无证明记录均 fail closed。畸形历史在 recovery plan 和 submitted review 前过滤，不再造成 `TypeError/KeyError/AttributeError`。
- 缺失 Output 记录与同 finding 旧 resolved task 的组合不再复用旧审核结论：任务重开为 pending，新 generation 必须进入 awaiting exact-output review；旧 complete review 下 terminal reason 保持 `submitted_revision_unresolved`，artifact checks 不通过。新 generation 经独立 resolved review 后仍可正常闭合，不会永久卡死。
- 真实失败 checkpoint 的无模型回放确认：报告模型调用 0、旧报告清除、阶段为 `sa_completion`；因该 checkpoint 已做过 formal repair，仲裁 `stop → END`，不重复购买修复。部分删除 primary Output 的内存探针同样零模型阻断并生成 primary 修复请求。独立对抗审计逐项复核并关闭了缺失/畸形来源、重复恢复、错误阶段、陈旧派生状态、后置校验、review 崩溃和旧 resolved verdict 误闭合问题。
- 当前定向回归 **317 passed**；完整 V9 + evidence reliability **1195 passed, 1 skipped, 2 failed**。两个失败仍仅为 `workspace/traces/batch_runs` 外置卷 symlink 未挂载导致的 batch-runner mkdir 错误，未修改 symlink，也不宣称全套全绿。以上均为代码、合成反例和离线回放结论；本轮修复后的全新真实 Case17 尚未运行，端到端交付仍待验证。

## Orchestrator claim lineage and synthesis deduplication — 2026-11-19

- 本切片不增加 Plan 节点、模型调用或全量 SA 前置语义审核。Orchestrator 默认逐字复制单 REF 的 source claim，只有审计反馈或必要临床综合才生成单来源、原子化 derived claim；source agent、verified、Output 代次、origin、父 claim 和 replay provenance 都由 Python 管理。
- `_python_metrics.claim_origin_metrics` 使用既有 SCR 支持规则分别统计 verbatim/derived/unclassified 的 total/supported/failed，不改变 EGR、SCR 或 0.85 阈值。Audit reuse fingerprint 同步绑定 Output 代次与 origin。
- Synthesis REF map 是完整 claim 的唯一副本；SA Output 中的已索引 citation 仅保留 `claim_id/citation_ref`，未索引对象保留原文。旧 Case17 checkpoint 无模型回放：52 条来源 claim 均具备 claim ID、Output ID 和整数 revision，SA→Orchestrator 上下文 **159,914 → 130,714 字符（-18.26%）**，每条 claim 在新上下文中恰好一次。
- 同一旧终稿按新指标为 52 条 claim：48 derived、3 verbatim、1 unclassified；20 条 derived 支持失败，旧 SCR=0.5577。这是改写风险基线，不是新模型输出的质量结果。
- 独立对抗审计发现并完成三轮修复：fatal 不得被仲裁 warning/错标 stage/checkpoint 直接调用绕过；重复 active ID 不得崩溃或静默去重；临时 claim/evidence level 不得内嵌额外 REF；legacy 自动追加也必须保留并校验血缘；terminal/artifact 再次 fail closed。最终复核未发现剩余阻断问题。
- 最终完整 V9 + evidence reliability 回归为 **1209 passed、1 skipped、2 failed**；两个失败仅为 `workspace/traces/batch_runs` 外置卷 symlink 未挂载导致的 batch-runner mkdir 错误，未修改 symlink，也不宣称全套全绿。
- 验证边界：当前结论来自单元测试、确定性路由/节点反例、SQLite 无模型回放和独立代码审计；未启动修复后的真实病例、真实模型或编译图 checkpoint resume，不宣称 SCR、总时延或临床交付已经改善。

## Live Case17 verification and remaining pharmacy blockers — 2026-11-19

- 连续启动三个独立新线程，输入均为 `case_Case17_patient_715725_input.txt`，模型路线与知识截止一致，没有自动病例重试或旧 graph 续跑。**三轮均未生成终稿，Gate 1/2/3 均未执行，因此新 Orchestrator 的真实 SCR、血缘和端到端交付仍未得到验证。**
- r1 (`harness-live-case17-claim-lineage-20261119-r1`) 运行 2218.215 秒，先出现多次 `APIConnectionError`，随后在两项审核完成、同批 primary 修订待恢复时因 `node_submitted_revision_review → node_prepare_sa_revisions` 未注册而 `KeyError` 崩溃。已补生产 graph 边和回归；真实 checkpoint 无模型回放只恢复 primary，修订预算不增加。
- r2 (`...-r2`) 运行 2536.316 秒，124 次记录模型请求、15,515,952 请求字符、6,173,044 prompt tokens，14 次请求超过 20 万字符。相对上一轮 75 分钟/231 请求/30,111,212 字符的运行，观测到约 44% 时间、46% 请求数和 48% 请求字符下降，但轨迹不同且未交付，不能作因果或优化成功结论。
- r2 最终 30 项任务闭合 26 项，剩余 4 项 pharmacy 审核在模型调用前被 `withdrawal_disclosure_required` 阻断。实物核查显示 SA 已删除三条无正文 claim 并披露原因和限制，机械解析却只认“撤回/withdraw”，且不支持 `ph_c17/ph_c18/ph_c19` 全前缀分组。修复同时覆盖“未删除/计划删除”、跨 claim 保留、字母数字 ID 边界和旧数字组，独立对抗复核无剩余 P0/P1。
- 对 r2 保存状态执行一次**独立真实审核探针**，不续跑 graph、不重做检索：4/4 resolved、0 开放任务、1 次新审核请求。该探针只证明披露接口和保存任务可闭合，不是完整病例通过，也没有修改原 checkpoint。
- r3 (`...-r3`) 运行 2633.565 秒，143 次模型请求、21,075,113 请求字符、8,135,480 prompt tokens，36 次请求超过 20 万字符。Pharmacy rev1/rev5 两次被 `Schema repair cannot add, remove, or replace a clinical list` 拒绝；终态 rev5 为 failed，仍有 5 个 unresolved 任务，涉及 SG/Dato 身份与章节覆盖及患者原句。来源失败被确定性阻断在报告模型调用之前，不能再通过 warning arbitration 生成报告。
- 最新完整 V9 + evidence reliability 回归为 **1212 passed、1 skipped、2 failed**；两个失败仍仅为外置卷 symlink 未挂载导致的 batch-runner mkdir 错误。运行 receipt 的 source hash 清单当前未包含 `core/local_pharmacy_patch.py`，r2/r3 working-tree fingerprint 因而相同；后续运行溯源需把该执行依赖纳入指纹。
- 下一步不是继续无差别整例重跑：应先处理 pharmacy 多代 Output 的合同修复范围与任务稳定性，再用同一真实病例验证。当前 18.26% 仍只是旧报告上下文的无模型缩减测量，不能替代真实终稿指标。

## Initial implementation slice

Start with P1 compaction configuration and P2 for evidence-handle/source-quote repairs. Keep broader local clinical patches, audit reuse and new batch execution behind separate reviewed changes. Do not launch a new full ten-case run before the slice has unit and bounded live verification.

## Pharmacy revision closure and live r4–r7 evidence — 2026-11-19

- **r4 未交付**：123 次记录模型请求后，pharmacy rev0 因 `Unknown evidence claim_id ... ['ph_004], ']` 失败，没有终稿或 Gate。
- **r5 未交付**：161 次记录模型请求、194 个 receipt、100 次 pharmacy 工具调用；21 项任务中 17 项 resolved、4 项 unresolved，没有终稿或 Gate。这里记录的是旧运行的实际失败，不把源码中的后续修复倒算为 r5 已成功。
- **r6 未交付**：pharmacy 在 arbitration 后的 SQLite commit 报 `sqlite3.OperationalError: database or disk is full`，没有终稿或 Gate。当时 `df -h .` 显示工作目录约余 20Gi；该空间观察不能单独解释 SQLite 异常，因此不推断根因，也不删除旧 DB/运行目录清障。
- `deterministic_closure_resolution` 现在仅在模型 verdict 为 `resolved` 时允许附加机械缺失误判作为辅助闭合证据；模型 `unresolved` 保持未闭合，不能被 `deterministic_mechanical_absence` 覆盖。
- Local pharmacy patch 每任务最多尝试两次。负数、布尔、非整数及已达上限的 attempts 均不获新补丁授权，之后只能进入既有的受限修订或仲裁路径。
- 非逐字 quote、无效 schema 等 local patch 输入/结构错误不再使 graph 崩溃：生成 `status=failed`、`extraction_method=error`、`error_type=LocalPharmacyPatchValidationError` 的新 revision，任务保持 unresolved，workflow 进入 failure arbitration，terminal 包含 `missing_clinical_execution_provenance`；失败时不提交 continuation receipt delta。
- 同批有非 pharmacy 上游修订时，dispatch 只发送上游 Send；pharmacy 请求保留在 authorized dispatch marker，由 resumable revision recovery 在新上游 Output join 后继续，避免使用即将过期的上游 hash 生成并重复消耗修订预算。
- `core/local_pharmacy_patch.py` 已加入 source hashes，修复 r2/r3 fingerprint 未覆盖该执行依赖的问题；它没有加入 `EXECUTION_ONLY_RESUME_SOURCES`，不能借此恢复旧 checkpoint。
- 定向修订、补丁、路由与 pharmacy 合同回归为 **282 passed**；transport/fingerprint 回归为 **35 passed**。完整 V9 + evidence reliability 回归为 **1311 passed、2 skipped、2 failed**；两个失败仍仅为 `workspace/traces/batch_runs` 外置卷 symlink 未挂载导致的 batch-runner mkdir 错误，未修改 symlink，也不宣称全套全绿。
- 第二轮独立对抗复审没有直接放行：新提出旧 checkpoint 矛盾机械闭合、跨任务 attempts、混合 capped/eligible 死路、prompt/continuation 异常逃逸和 aggregate join 清除续跑授权，共 3 个 P1、2 个 P2。主 Agent 为五个问题建立六个反例，确认修复前全部失败。
- 矛盾旧闭合现在迁移为 awaiting exact review，旧 negative verdict 保留在 superseded history，terminal currentness 在迁移前同样 fail closed。Local patch 通过 `attempt_keys` 只给实际选中的任务计费；普通预算耗尽的混合任务仍可执行剩余 local patch，达到 cap 后进入仲裁，不再直接 END。
- Continuation、prompt、model patch 和 apply 的 `ValueError/TypeError/KeyError` 均在同一 failed-revision 边界内，失败不提交 continuation receipt delta。Aggregate join 保留原 dispatch marker；续跑按 `checked_revision > baseline_revision` 排除已提交代次，只恢复真正未生成的请求。真实 join 回归覆盖上游新 Output、completion gate、exact review、预算不变及 pharmacy 实际 dispatch。
- 第二轮相关回归 **336 passed**；完整 V9 + evidence reliability **1317 passed、2 skipped、2 failed**，两个失败仍仅为外置卷 symlink 未挂载导致的 batch-runner mkdir 错误。再次独立复审与全新 r7 病例结果在完成实测后补充；单元测试、离线回放和旧 checkpoint 均不能替代真实终稿/Gate 交付。
- 第三轮独立复审继续发现两个组合 P1：上游差评后 pharmacy 错用 rejected context，以及 local patch 吞掉整篇续跑授权。修复后，上游差评请求与原 deferred pharmacy 合并但只对前者计费；pharmacy aggregate 不再遮蔽上游修复；local Output 不算整篇 pharmacy 已提交，存在 resumable 整篇请求时 dispatch 优先整篇生成。回归覆盖预算耗尽、local 竞争、上游负评→二次生成→正评→pharmacy 原授权执行，相关测试 **338 passed**；完整 V9 + evidence reliability 为 **1319 passed、2 skipped、2 failed**，两个失败仍仅为上述外置卷 mkdir 问题。
- 修复后的独立终审继续否决放行，复现三个后续 P1：连续 negative 且上游预算耗尽时 arbitration 仍单独释放 deferred pharmacy；local Output 正评 resolved 后原 direct full 授权被丢弃；保留授权后 full Send 的 `revision_tasks` 为空、full Output 仍沿用 local closure 而不进 exact review。三类路径均先建立失败反例再修复。
- 最终实现在没有新非 pharmacy 上游生成时保留原 dispatch marker、清空当次 requests 且不增加预算计数，只允许 eligible local patch 或停止；rejected upstream 下 dispatch 兜底禁止 pharmacy-only 整篇生成。Resolved local clinical task 在 full prepare 时保存旧 verdict、以 local Output 为 baseline 重建 pending task；full Output 经 gate 绑定新代次并进入 exact review，正负 verdict 均不再借用 local closure。最终独立复核明确无剩余 P0/P1/P2；定向回归 **339 passed**，完整 V9 + evidence reliability **1320 passed、2 skipped、2 failed**，两个失败仍仅为上述外置卷 mkdir 问题。该结论不替代真实终稿、Gate、SCR/EGR 验证。
- **全新真实 Case17 r7 未交付**：`harness-live-case17-identity-budget-20261119-r7` 使用独立 DB/trace、零自动病例重试，运行 23,046.3 秒，记录 188 次模型请求、24,220,236 请求字符、9,651,021 prompt tokens、179 个 receipt 和 92 次 pharmacy 工具调用。Local patch 节点实际执行 1 次，但最终 latest Output 不是 local patch，故终态 `local_pharmacy_patch_count=0`。
- r7 终态 19 项任务中 11 项 resolved、7 项 unresolved、1 项 pending。Pharmacy rev5 的 bounded structured completion 仍因 systemic bundle 引用非法 claim ID（`ph? — 无可用标签claim，见 evidence_obligations.ph_ob_apatinib`）失败，arbitration 最终 stop；execution reasons 为 `missing_clinical_execution_provenance` 和 `submitted_revision_unresolved`。没有终稿 JSON/Markdown，Gate 1/2/3 均未执行，因而没有本轮 SCR/EGR 结果，也不能宣称端到端交付改善。Receipt 的 54 个源文件 hash 与当前工作树完全一致；`returncode=0` 仅表示进程结束。终态实物位于 `synthetic/harness_live_case17_identity_budget_20261119_r7/`。
