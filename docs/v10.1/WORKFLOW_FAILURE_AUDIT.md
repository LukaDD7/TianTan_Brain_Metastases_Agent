# 工作流故障、恢复与定点修复

**VERIFIED（禁网注入）。** 故障进入生产 `Run.execute` 的 HTTP 返回、读取异常、函数参数或已投递交接视图，随后检查 Chair 实收内容、原件、选稿、独审配对和默认报告。没有向真实 Provider 故意断连。基线为 `76426788e88b57db0c6f2a72916a9807bf169b2f`。[故障实现](../../mdt_v10_multi/tests/test_workflow_failures.py) · [血缘反例](../../mdt_v10_multi/tests/test_workflow_lineage.py) · [逐边验收反例](../../mdt_v10_multi/tests/test_workflow_trace.py) · [运行回执](receipts/workflow_synthetic_20261203.json)

## 整条链路的失败出口

| 场景 | 注入与最小反例 | 实际下游、持久化与发布结果 |
|---|---|---|
| A 上游专科失败 | Imaging POST 返回 401 | `TRANSPORT_FAILED`、failed，候选为空，缺席不是空模型回答；Chair 收具名 `opinion=null`，其余专科继续；报告 incomplete，默认 decision 为空且列出影像科缺失 |
| B 药学失败 | Oncology Pharmacy 返回 401 | RX 目标保留、checks=[]，此空集合表示未取得核对；药学角色 failed；Chair 不收到虚构药学结论；报告 incomplete，不发布综合决策 |
| C Chair 失败 | Chair 返回 401 | 无 initial draft；Auditor not_attempted，模拟网关未被调用；selected_draft=null、review_status=not_generated；科研稿仍保留六科 |
| D 独审失败 | Auditor 返回 401 | initial draft 保留；ReviewRecord.findings=null、review_status=unavailable、问题数量未知；不进入 Revision，默认决策受限。成功重审无新增问题才可为 [] |
| E Revision 失败 | 修订 POST 返回 401；或修稿后重审返回 401 | 前者不应用任何 edits；后者保存修稿及失败重审原件，但选回初稿/初审。科研稿不再把未选 edits 显示为本稿已应用；Action/Sequence 仍取同一稿 |
| F 跨运行污染 | A/B 共用初始 Boyue 适配器；改患者/语料，B 回送 A 的函数名和旧审核 | B 的来源与 query/passage cache 独立；旧函数名被拒，旧意见不入 Chair；`audit_matches` 拒 A 的 run，发重审前即抛错；B 不沿用 A 的成功报告 |
| G 传输重试 | Revision 首发 RemoteProtocolError，下一物理尝试成功 | 同一逻辑 ID、冻结 POST/Schema、不同 attempt_id；首发 outcome_unknown、重发 duplicate_possible。仅接纳一候选、应用一次 edits、重审一次；工具没有随重发重跑 |
| 输出截断 / 坏 JSON | Imaging 返回 length、不完整参数、错误函数名；或两次 length | 不完整回答的 value=null，候选 rejected，sentinel 不进入其他角色。首个失败可用一次 regenerate；二次失败则本科缺席。无无限循环，不与 Transport Retry 合计 |
| 失败补丁 | 首答有一个可独立隔离的坏 proposed_action，补丁 length/坏 JSON/401/读取中断 | 仅重验首个完整回答，保留有来源的独立影像观察，坏 action 隔离并保留原文；角色 partial，默认受限。核心观察损坏、越权身份/来源、错函数、多 choices 均不走此回退 |
| delta 作用域 | 初稿需核对 A2，修订撤回/换组分/另加行动，或弃用修稿 | 活跃稿所需的核对决定限制；旧 RX 不按 A2 字面值绑定新药；撤回目标的隔离不再限制无关稿；歧义 RX 仍保守限制；未选原件留存 |

上述 A–E 的 terminal 故障不产生虚构 usage、零问题独审或空成功输出。预算不足和未发送状态有独立异常与台账语义；它们不冒充模型拒绝。跨运行顺序重用由本轮反例验证，并发重用另由原有 `test_concurrent_runs_with_shared_initial_adapter_are_isolated` 覆盖。

## 已确认的缺陷及修复

以下是工程反例，未使用真实病例。临床风险栏说明潜在影响；不存在本轮已证实的临床伤害。每项均有自动化反例。

### D1 · P1 · 药师新发现和矛盾状态在交接中丢失

- **位置/路径：** `pipeline.Run.specialist / Run.execute → pharmacy.supplement_reconciliation → pharmacy_coverage → chair/audit`。
- **触发：** Prepare、Primary Oncology 均成功但只记录药物 X；药师又记录 X 同日暂停与新药 Y。
- **原行为：** 仅在上游缺席时 supplement；已有 RX 不含药师新增报告，新药无 RX，冲突未降级。原药学 output 与另行补充的 reconciliation 还可能分离。
- **预期/修复：** 在药师接纳校验内始终合并实际事件，原 RX 身份保持，新事件分配新目标；新药 unreviewed、矛盾 conditional，落盘 opinion、reconciliation 与下游一致。not_applicable 却报告需核对 episode 也拒绝。
- **风险/验证：** 用药遗漏和假核对可能影响后继安全判断；`test_pharmacist_new_and_conflicting_events_reach_chair_and_audit`、`test_pharmacist_cannot_close_na_with_a_new_recent_episode` 验证。

### D2 · P1 · 补丁不可用导致整份有效观察丢失；回退须守身份边界

- **位置/路径：** `Run.generate → StructuredLLM.generate → CandidateRecovery.submit`。
- **触发：** 首答观察有来源，一个独立建议字段非法；唯一补丁截断或运输失败。
- **原行为：** 整科没有有效输出，独立正确观察不能交给后继。
- **预期/修复：** 只允许对首个完整原答作本地完整复验和隔离；不可隔离错误不接纳。保留尝试、原文、补丁失败、实际隔离和回退原因。检查可读的失败补丁是否越出字段/来源/身份权限。Provider parser 拒绝多 choices、legacy function_call、错名或多工具的歧义响应。
- **风险/验证：** 有效事实损失影响完整性；错误身份回退可能污染来源，所以必须拒绝。`test_unavailable_local_patch_preserves_independent_validated_content`、`test_unavailable_patch_cannot_clear_identity_or_core_fact_failure` 同时验证正反边界。

### D3 · P1 · delta 旧 RX 无释义或误指改药后的同名行动

- **位置/路径：** `Run.review_changes → LocalReferences.pharmacy_view → audit_inputs`。
- **触发：** delta 输入含上游药师 RX001，但只列当前 RX003；或修订保留 A2 却把其 Inkwing 换为 Lakewing。
- **原行为：** 旧引用没有对应目标；界面按行动 ID 添加旧 target 的 action_ref，可能向独审暗示错的核对对象。引用语法可以合法。
- **预期/修复：** 请求携带 `prior_pharmacy_targets`；响应 Schema 仍仅准核对当前 RX。只有原目标与本次完整 scope 相等时添加行动链接，正式行动 ID 不足以证明药学等价。
- **风险/验证：** 误导药学确认和审核；未把该反例夸大为已自动发布错误用药。`test_delta_context_resolves_prior_rx_without_accepting_them_as_new_targets` 与 `test_revision_uses_pharmacy_scope_of_selected_draft` 验证。

### D4 · P1 · 已撤回/未选目标的 delta 隔离污染当前发布状态

- **位置/路径：** `non_specialist_isolations → audit_inputs / finalize`；历史入口 `review_snapshot`。
- **触发：** 两个 RX 的提交顺序相反，一个 check 失效，后续撤回该目标；或失败 delta 仅属于未选修稿。
- **原行为：** 所有 delta 隔离和失败无条件并入当前门槛，限制本来不依赖它的有效稿件。
- **预期/修复：** 从提交的明确 RX 绑定原目标，依据所选稿活跃范围传限制；允许单 RX 附注，歧义不猜。失败重审回落时还原原稿的 delta 状态。历史重放检查相同 run/input/stage/draft 后重建同一作用域。
- **风险/验证：** 主要造成有效决策无法交付；不放宽仍活跃的不确定目标。`test_delta_quarantine_follows_selected_scope` 覆盖活跃、撤回、弃稿、分目标、附注与歧义六分支。

### D5 · P1 · 科研报告的修订/药学核对与选稿不一致

- **位置/路径：** `finalize → selected_delta_checks → render_markdown`。
- **触发：** 修稿重审失败，或同一 A2 替换组分；另一情形是撤 A2 后新增相同组分 A3，审核确认兼容核对。
- **原行为：** 研究稿仍附未选修稿的 edits 或原 delta 检查，读者可能将其理解为当前稿的修改和核对。
- **预期/修复：** 仅展示所选稿 edits；delta 检查只显示确切 scope、已独立确认的兼容继承或仍适用的安全反对，注明当前行动。未采用检查和修稿留角色/drafts 原件，默认 report 的 selected_review_stage 明确初/重审。
- **风险/验证：** 审阅配对展示误导；`test_failed_second_review_preserves_attempt_but_excludes_unselected_edits`、`test_research_delta_checks_identify_selected_component` 验证换组分、改措辞、新行动和 unsafe 继承。

### D6 · P1 · Markdown 丢失影像原陈述与不确定性

- **位置/路径：** `render._specialty_lines / _patient_line → report.md / research_review.md`。
- **触发：** ImagingLesion 的 location/appearance 无法替代 `statement='性质待定'` 和 `certainty='uncertain'`。
- **原行为：** JSON 有该内容，Markdown 只显示位置/外观/日期，读者看不到不确定性。
- **预期/修复：** 原 statement、certainty、日期/部位/比较与 P 同时显示；formatter 不新增诊断。
- **风险/验证：** 展示损失会造成确定性误读；`test_render_retains_imaging_statement_certainty_and_selected_review` 检查两个实际文件。

### D7 · P2 · 本地路径泄漏到模型；工具时序无法重建

- **位置/路径：** `fields.evidence_handoff → Run.context`；`GlobalBudget.tool → execution.json`。
- **原行为/修复：** 绝对本地指南路径进入临床视图，现在用注册 E 加实际窗口表示，规范 provenance 原封不动；工具只有 elapsed 无 started_at，现在加开始时间用于合并时间轨迹。
- **边界/验证：** 不改变证据摘录或规范来源；不将时间戳视为临床证据。`test_guideline_locator_projection_preserves_original`、`test_local_evidence_path_remains_only_in_canonical_provenance`、`test_tool_receipts_order_work_on_both_sides_of_prepare`。

## 恢复与计量

Transport Retry 只重发冻结的一个逻辑 POST，单次 send 最多三次物理尝试并受错误类别、Retry-After、阶段 deadline、全局重试与下游预留约束。丢响应时不能承诺 Provider 未执行，`duplicate_possible` 明确这一点。本地候选只接纳一次。[transport.send](../../mdt_v10_multi/transport.py)

Structured Repair 与 Full Regeneration 共享每阶段最多第二个逻辑调用：完整但可定位的首答用限定字段补丁；无可用完整首答则再生成。Semantic Revision 是独立 `revise` 阶段，需原稿与初审配对，之后重审。新增失败补丁回退不发第三次请求；它不补造语义，只验证并隔离首答的独立错误。[Run.generate](../../mdt_v10_multi/pipeline.py) · [CandidateRecovery](../../mdt_v10_multi/recovery.py)

校验生产器和验收器也分别受反例挑战：八个轨迹篡改测试要求“局部格式正确但下游内容不一致”不能获得验收。故障矩阵证明的是已注入路径；真实服务断连恢复、真实长输出、长病例语义覆盖、未列出的时序组合仍是 **UNKNOWN / NOT RUN**。这不是临床有效性结论。

独立 Reviewer 独立重跑 303 项 V10.1 测试，另写 12 项反例及归档一致性检查，均通过；未发现可复现的新增 P0/P1/P2 缺陷。主 Agent 已核对反例、JUnit 和审查时源码摘要，确认没有待闭合 finding。覆盖和未验证边界见 [最终工程审计](V10.1_FINAL_ENGINEERING_AUDIT.md)。
