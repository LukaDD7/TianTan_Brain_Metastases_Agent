# Chair 重设计与真实实验独立审查

## 审查方式与独立性

独立 Runtime Safety Reviewer（agent-24）直接检查代码 diff、原始 Provider/Runtime/预算回执、Strict verdict 和测试日志，不参与本轮主实现，不调用 Provider。审查要求先假设实现或报告有误，重点寻找放行、重发、预算、身份、缺席专科和结论外推问题。

此前独立审查还覆盖离线 R0–R4、Chair Recovery、实验可比性和预算冻结；真实回执阶段由 agent-23 独立复算 freeze/usage，由 agent-19 复核原始语义退化，agent-25 复核对照条件。本文件记录最终安全复核及整改，不能把 Reviewer 意见当作临床验收。

## 最终结论

**无 P0、无 P1。** 未发现失败候选进入 canonical Chair、Final、Auditor 通过或发布的路径；未发现自动重试、补发、Strict 授权绕过或预算缺失按零结算。主要报告没有宣称新接口、投影收益或模型比较已验证。

真实状态保持：Chair Component **FAIL / INCOMPLETE**；Strict enforcement **UNVERIFIED**；B/C/D 和完整 MDT E2E **NOT RUN**；临床批准和发布均为 false。

## 原始证据复核

### 停止与传输

A/Pro 的 `execution.json` 只有一个 model call、一个 HTTP 400 attempt，`transport_retries=0`、`physical_posts=1`，usage/response 均未收到。没有 Provider 后台账单，因此只能确认本地发送一次，实际远端 usage/费用 **UNKNOWN**。

历史 `results.json` 的停止 reason 确实把 HTTP 400 错写为 completed response 缺 ID；停止行为本身正确。补丁仅调整原因优先级，不修改 dispatch、接纳、预算或发布条件，历史文件未改。

### Flash 原始输出

Reviewer 直接解析 `provider_outputs.json` 的 function arguments 与 wire arguments，两者一致：顶层只有 `current_status`，条目只有 `statement`，缺 `p_refs`；statement 3,073 字，“终。”342 次、“中止。”294 次。Runtime rejected、canonical output=null。因此原始退化归因有直接证据。

### L7 与缺席专科

A context 没有显式 `synthesis_mode=provisional`，而冻结 L7 要求该标记；两份 failed 专科记录仍保留，未生成缺席 disposition，未发布。故 A 的 L7 是保守不可评价，不是专科丢失证据。报告未改写历史布尔分数。

### 预算与 Strict

Reviewer 复算：Strict 575+579=1,154；A/Flash 9,925+6,922=16,847；confirmed 总计 18,001；本地 POST 上限计数 4。A/Pro 预留 38,039+32,768，保守口径 88,808。A/Pro 实际 usage 和费用仍 UNKNOWN。

Strict plain/strict 都 HTTP 200 且都精确返回 sentinel，`paired_sentinel_change=false`，故只能标记 `ACCEPTED BUT ENFORCEMENT UNVERIFIED`。D 的 fail-closed 授权未绕过。

## P2 发现与整改

| 发现 | 风险 | 整改与复验 |
|---|---|---|
| OUTCOME_UNKNOWN 被文案确定为 failed | 传输归因不精确 | controlled 与 Strict 分别生成 unknown-outcome 原因；直接回归覆盖 |
| 新增三例最初只覆盖 controlled | Strict 同型分支证据不足 | 抽出 Strict `post_dispatch_stop_reason()` 并用于主循环，增加同三例直接测试 |
| Component 报告混排冻结 L7/L8 与后续 Auditor | 事后改变 rubric 口径 | L7 改为 Provisional/缺席保护，L8 改为 usage/预算/无重试/身份/freeze；Auditor 单列完整链要求 |
| 定向 22 passed 未单独归档 | 证据粒度不足 | 最终定向日志已保存，当前为 25 passed；全量日志另行保存 |

另修正：审计补丁不再提前称为“最终提交”；直接停止事件明确为 HTTP 400；E2E 报告统一写 B/C/D NOT RUN；Schema 文档区分冻结待发送 body 与 Provider 实际接收。

Reviewer 随后直接复核整改代码、测试与报告，确认上述四项 P2 全部关闭，未发现新的 P0/P1/P2；特别确认 Strict helper 保留 freeze→transport→response identity→budget/model/usage 的停止优先级，且不会清除已有 freeze stop。

## 最终回归证据

主 Agent 在 P2 整改后运行并保存：

- `final_chair_experiment_pytest.log`：25 passed；
- `final_v10_1_pytest.log`：542 passed；
- `final_v10_0_pytest.log`：82 passed；
- `git diff --check`：通过。

Reviewer 未把这些离线结果当作真实 Provider、Auditor、E2E 或临床通过。当前工作区的最终停止原因修复为 **IMPLEMENTED AND OFFLINE TESTED**，没有新真实调用来验证其线上行为。

## 安全边界

Reviewer 追踪生产链：无有效 draft 不会生成零问题 Auditor 通过；审核需与当前 run/draft 配对；不完整、未审核或 Final not ready 时默认不形成发布 decision；`clinical_approval` 固定为 false。生产失败可在授权本地目录写受限安全报告，这不等于临床报告发布。

所有新接口真实 Binding/Auditor/修订/re-review/Final Readiness 仍 **NOT RUN**，所有临床内容 **REQUIRES CLINICAL REVIEW**。
