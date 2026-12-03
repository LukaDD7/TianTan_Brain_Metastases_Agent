# V10.1 Budget-aware Runtime 与真实 Provider 验收：中文综合报告

> 本文记录上一轮两次完整合成工作流。后续 Chair 稳定性、Readiness 与 Flash/Pro 组件对照见 [本轮中文综合报告](CHAIR_STABILITY_REPORT_CN.md)；两轮实验均未达成完整 MDT 工程闭环。

## 执行摘要

本轮从 `6565f069905c963ea3a7e05e2b74da86a3a9bd68` 开始，完成历史资源画像、预算调用链审计、governed Runtime、两次真实 Boyue 合成工作流、逐请求数据流审计和定点修复。**两次真实运行都未形成合格 Chair 稿，独审未执行，故不能宣称完整 MDT 工程闭环，更不能宣称临床有效。** 最终报告均安全保持 incomplete、无综合 decision、无临床批准。

详细证据： [历史画像](HISTORICAL_RUNTIME_PROFILE.md) · [预算架构](BUDGET_ARCHITECTURE.md) · [真实 E2E](REAL_PROVIDER_E2E_REPORT.md) · [接口发现](RUNTIME_INTERFACE_FINDINGS.md)。

## 最终报告要求的 17 项回答

1. **历史完整 MDT 的真实资源需求是什么？**
   **VERIFIED（本地历史样本）。** 28 次真实运行恢复 212 条物理请求记录；9 次九阶段完整工作流每次 11–14 请求，输入 400,542–585,360、输出 139,989–160,542 tokens，耗时 869.1–1,087.0 秒。九次合计 4,318,548 输入、1,322,726 输出。不同代码版本不能直接当作同一总体，P90 只是小样本描述。

2. **哪些阶段最消耗输入和输出？**
   **VERIFIED。** 九次完整运行中，药学及增量合计 1,366,065 输入、316,904 输出；独审及重审 1,050,150 输入、228,819 输出；主席及修订 939,595 输入、197,679 输出。Prepare 输入较短但历史单次输出最大 23,563；Case20 的独审曾触及 32,768 并截断。

3. **上一轮 E2E 为什么被预算阻断？**
   **VERIFIED。** `scripts/v10_1_workflow_audit.py` 的外置 `LIMITS['output_tokens']=30000` 与首个生产 Prepare 的 32,768 比较，在 `prepare.first_post` 前停止。不是 Boyue 拒绝，也不是当时 `run_mdt` 已存在的全局守卫。调用链和代码位置见预算报告。

4. **旧预算架构有哪些实际缺陷？**
   **VERIFIED（代码与离线反例）。** observe/bounded/外置审计脚本口径分离；bounded 的 16,000 单请求与 128,000 累计输出是历史项目决定，不是已证实的 Boyue 限制；旧生产路径没有统一全局预留。新实现审查又发现自定义 Provider 绕过、released 预留复活、下游逻辑数未预留、governed 工具配额不硬执行、条件路径未计恢复池，以及真实复验证实的恢复池重复预留。确认写前失败与 unknown 的旧计量口径也不清晰。

5. **新预算机制如何解决这些缺陷？**
   **IMPLEMENTED BUT NOT FULLY VERIFIED（最新组合）。** governed 在请求前建立逻辑和逐 attempt 物理预留，按已确认/不确定占用、必需下游和共享恢复池检查输入、输出、总 tokens、逻辑数、物理数、重试和时间；响应后一次结算并释放已知未用额度。Provider 注入在 Run 和 run_mdt 两处受限。最终复核还统一了下游输入与 Preflight 口径，并消除条件 revise/re_review 的重复预留。真实运行已覆盖正常结算、预算拒绝和写前失败；所有运行后修复只有离线反例、固定合成回复重放和回归，未做第三次在线全流程。

6. **是否保留生产级模型输出能力？**
   **VERIFIED。** 两次所有真实请求体均为 `max_tokens=32768`，governed 不采用 bounded 的 16,000 限制。真实仍有 6 次 length，证明没有靠压低上限制造通过，也证明 32,768 不是充分性保证。

7. **全局预算是否真正有效？**
   **VERIFIED（本地 dispatch Gate 和保守上界）；远端绝对计费上限 UNKNOWN。** 每个 StageBoyue attempt 在写前落盘并预留后才可进入 HTTP；运行锁防止并发超预留，所有请求/结算身份可对账。Provider 若不遵守 max_tokens 或 usage 不可知，无法证明远端数学硬上限；实报越界会停止后续 dispatch。通用 Campaign 的跨进程持久锁 **NOT IMPLEMENTED**；本轮第二次通过第一次最终上界显式扣除授权，未冒充持久 Campaign。

8. **Missing usage 和 outcome_unknown 如何结算？**
   **VERIFIED（离线故障注入）；最终写前释放在线 NOT RUN。** 有完整 usage 才进入 confirmed；已发送/状态不明或响应缺 usage 保留输入估计与完整输出预留，不记零。重试用新 attempt 独立预留并标 duplicate_possible。最终代码只释放可证明未进入 REQUEST_WRITING 且 outcome_unknown=false 的 attempt。两次真实已写请求 usage 完整；第二次一个 TLS 写前失败在冻结旧回执中仍保守列 uncertain。

9. **实际发起多少逻辑请求和物理 POST？**
   **VERIFIED。** 第一次 14 逻辑、14 POST；第二次 11 逻辑、11 个传输 attempt，其中 10 个进入 REQUEST_WRITING 并获得 HTTP 200，1 个在 TLS CONNECTED 阶段停止。合计 25 逻辑、24 个实际写入 POST、25 个保守预算物理名额；传输重试为 0。第二次 Chair 恢复实际发出，第一次 Chair 恢复未发出。

10. **实际使用多少输入、输出 Token 和时间？**
    **VERIFIED（Provider 实报范围）。** 合计确认输入 144,934、输出 271,033、总 415,967，其中 reasoning 42,750；在线耗时合计 1,403.958 秒（约 23.40 分钟）。含第二次写前失败旧预留的 estimated upper bound 为 157,675 输入、303,801 输出。价格与成本 **UNKNOWN**。

11. **六个专科、主席、药学和独审是否完整执行？**
    **VERIFIED：未完整完成。** 第二次 Imaging、Primary Oncology、Radiation、Pharmacy completed；Prepare、Molecular、Neurosurgery、Chair failed；Evidence Auditor 未执行。第一次仅 Prepare 和 Pharmacy completed，Chair 失败，独审未执行。条件药学增量、修订、重审均无有效主席稿而未触发。任何“阶段被调用”均未冒充“角色完成”。

12. **哪些 Agent 仍需修复？**
    **VERIFIED（当前两次样本）。** Chair 的长重复 statement/无行动理由、Neurosurgery 的无来源 assessment 与重生成截断最稳定；Prepare 第二次有 fallback 语义错误；Primary 第二次有空/重复 episodes；Imaging/Radiation 有长收尾和跨角色内容；Pharmacy 第一次虚构检索表述并扩成 15 个伪用药核对对象。空 episode 和非药物 target 的 Runtime 接纳缺口已定点修复并离线重放，但模型语义风险未消失。Molecular 第二次只有传输失败，不能评价其修复后的模型表现。上述模型问题不都能靠程序补丁解决。

13. **是否发现新的接口负担或职责错配？**
    **VERIFIED：四项契约缺口已修复，另有明确边界风险。** specialty_details 的 Prompt/Validator 矛盾已修复并固定重放；空 episode 现被内容校验拒绝；药学 reconciliation 必须显式区分 medication 与 information_gap，Runtime 不再给后者建药物 target。正文内 P/E 与条目级 refs 不必完整对应仍是真实样本显示的接口/语义边界。Chair 长重复是否由 Schema 导致为 **UNKNOWN**，没有仅凭 token 数再增中间层。

14. **是否发生跨阶段信息丢失？**
    **VERIFIED（已接纳对象范围）：未检测到程序性丢失。** 以相同 REF/RX 快照重算，下游 upstream_opinions 与规范输出一致；输出 hash、请求 Schema、Provider usage 和函数身份一致。模型自身重复、空条目和来源归属不充分不是“Runtime 丢字段”，仍 **REQUIRES CLINICAL REVIEW**。Chair 之后没有有效对象，审核链未得到真实覆盖。

15. **最终报告和审核状态是否一致？**
    **VERIFIED。** 两次均无 draft、无审核记录，`review_status=not_generated`、`selected_review_stage=null`、`decision=null`、`clinical_approval=false`。独审未完成没有变成空 findings 或通过；预算失败没有变成临床否定意见。

16. **本轮发现并修复了哪些真实代码问题？**
    **VERIFIED（离线）/ IMPLEMENTED BUT NOT FULLY VERIFIED（最新真实组合）。** 修复 specialty_details 误拒、Provider 注入绕过、released 复活、下游逻辑/输入预留、工具与条件恢复计量、恢复池重复预留、确认写前失败结算、空 treatment episode 和非药物 reconciliation target；新 manifest 增加逐文件源码指纹。原始证据、最小反例和修复后回执在 `receipts/`；两次真实运行均保持原样，历史运行的精确未提交源码仍不可倒推。

17. **是否具备进入真实病例正式复验的工程条件？**
    **NOT RUN（真实病例）；准入条件未满足。** 必需角色和 Chair/独审尚未在真实合成全流程完成，最新预算组合也未在线复验。需要新的明确授权，先完成同一合成 fixture 的受控全流程，再评估真实病例；不得因预算治理已存在而跳过这一门槛。真实医生临床验收 **NOT RUN / REQUIRES CLINICAL REVIEW**。

## 授权与数据边界

- 本轮只启动两次完整合成工作流，没有自动无条件第二次，也没有第三次重采样。第二次用于 specialty-details 修复和 Chair 恢复可用性的受控复验。
- 两次实际及预算包络均低于 80 POST、1,500,000 输入、1,000,000 输出、120 分钟的外层上限；未扩大授权。
- 外部临床检索未启用，24 次实际模型 POST 均针对同一合成 fixture；历史真实患者原文、Prompt 和回复没有写入新报告或讨论包。
- 工程状态、合成内容一致性和真实医生临床验收分别记录。货币成本始终 UNKNOWN。

## 验证材料

- `receipts/historical_request_profile.csv`、`historical_stage_summary.csv`、`historical_run_summary.csv`
- `receipts/real_synthetic_chain_audit.json`、`real_synthetic_wire_shape.json`
- `receipts/recovery_reservation_before.json`、`recovery_reservation_after.json`、`specialty_details_fixed_replay.json`
- `receipts/real_synthetic_final_review_replay.json`：24 个空 episode 拒绝、药学语义分类、1024/1536 条件预算边界及当前验收入口 Preflight
- 两次完整合成运行目录、Budget Trace、Provider envelope 和最终 incomplete report
- 独立 Reviewer 原文、两轮定点复核、主 Agent 逐项核实及 **410 passed in 138.12s** 的 V10.0/V10.1 全量测试回执随讨论包提供

**最终状态：真实执行 VERIFIED；完整闭环 IMPLEMENTED BUT NOT FULLY VERIFIED（两次均未达成）；最新修复 IMPLEMENTED BUT NOT FULLY VERIFIED；真实病例正式复验 NOT RUN 且准入条件未满足；临床有效性 REQUIRES CLINICAL REVIEW。**
