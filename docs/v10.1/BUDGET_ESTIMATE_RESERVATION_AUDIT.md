# Budget Estimate / Reservation / Settlement 审计

## 结论

**VERIFIED（离线反例与固定历史响应复放）**：governed Runtime 已把输入点估计、硬预留、Provider 实报和剩余容量分开。实际输入高于点估计只产生校准警告；只有真实硬容量或必需下游容量不足才阻止后续派发。已收到的 Provider envelope 和候选不会因估计偏差被删除。

真实四次调用的在线结算已完成：4 个逻辑请求、4 次物理 POST，confirmed input/output 为 41,500/60,735，uncertain 和活动预留均为 0，四次均 `budget_tripped=null`。详见 `CONTROLLED_MODEL_COMPARISON.md`；本文件不把离线复放写成 Provider 故障验证。

## 四个概念

| 概念 | 当前含义 | 不能承担的角色 |
|---|---|---|
| Point Estimate | `context_input_estimate`，用于上下文准入和校准观察 | 不是实际 usage，也不是全局扣账值 |
| Hard Reservation | dispatch 前为输入和完整输出能力保留的容量；物理 attempt 独立预留 | 不是预期消耗，不能在响应后当作实际 usage |
| Actual Usage | Provider 实报 input/output/reasoning/text tokens | 缺失时不得写成零 |
| Remaining Capacity | 全局限制扣除 confirmed、uncertain 和活动预留后的容量，并检查必需下游 | 不等于 point estimate 的差额 |

核心实现位于 `mdt_v10_multi/budget.py`：`before_request()` 建立逻辑请求；transport 在写前持久化后为每个物理 attempt 预留；`record()` 在响应后计算 `estimate_deviation`，调用一次性 `settle()`，再分别记录 `reservation_overrun`、`global_budget_overrun` 和 `remaining_capacity_insufficient`。

## 历史 B1 根因

原始 B1 回执确认：

- 输入点估计 10,208，Provider 实报 10,286，偏差 +78；
- 输出 3,461，其中 reasoning 3,192、text 268；`finish_reason=tool_calls`；
- 原始 wire arguments 中确为 `action="调"`、`rationale="左"`；这不是 JSON 解析、Pydantic、裁剪或 Runtime 生成的文字；
- 旧实现报 `provider usage exceeded the calibrated context estimate`，并使后续 B2 未执行。

因此，B1 同时包含两个独立问题：**模型原始内容退化**和**预算估算偏差误阻断**。`tool_calls` 不能归因于输出截断。

最新代码的固定响应零网络复放保存于：

`workspace/traces/v10_1_chair_semantic_reliability_20261204/frozen_9cf6cd0/b1_replay/`

复放使用同一冻结请求和同一原始 response ID，真实 Provider POST 为 0。结果为 `budget_tripped=null`；预算正常结算，但当前 Runtime 因单字行动/理由及专科处置缺失拒绝候选。这同时证明：预算修复不会把语义退化候选伪装成成功。

## 结算行为与最小反例

| 情况 | 当前行为 | 证据 |
|---|---|---|
| 实报比点估计多 78，硬容量充足 | 正常结算；`estimate_deviation=78`；校准警告；无 overrun | `test_point_estimate_deviation_is_a_warning_not_a_hard_failure` |
| 实报低于估计 | 正常结算并释放未使用预留；偏差为负 | `test_usage_below_estimate_settles_and_releases_unused_reservation` |
| 实报超过单次预留，全局容量充足 | 按实际值结算；记录 reservation overrun；检查下游 | `test_reservation_overrun_resettles_actual_usage_when_global_capacity_suffices` |
| 实报超过全局硬预算 | 记录 global overrun；阻止后续 dispatch；原响应和候选保留 | `test_global_budget_overrun_is_distinct_and_blocks_the_next_dispatch`、`test_global_overrun_preserves_valid_candidate_and_stops_clean_completion` |
| 全局未超，但必需下游容量不足 | 单独记录 remaining-capacity shortfall，阻止后续派发 | `test_actual_usage_can_leave_insufficient_required_downstream_capacity` |
| 已确认未写出 | 释放对应预留；不计物理 POST | `test_released_unsent_reservation_cannot_be_resurrected_by_settlement` |
| 已发送或发送状态不明、usage 缺失 | 保留 uncertain usage 和保守上界；不计为 confirmed 零消耗 | `test_missing_usage_retains_uncertain_upper_bound` |
| outcome unknown 后重试 | 新旧 attempt 独立预留、独立结算，旧占用不覆盖 | `test_outcome_unknown_and_retry_have_independent_reservations` |
| 重复 settlement | 直接报错；不重复释放 | `test_settlement_is_single_assignment_and_releases_only_unused_known_usage` |

`mdt_v10/llm.py` 的候选接纳发生在最终 `budget.record()` 之前；即使结算识别硬预算问题，原始响应、候选记录和 usage 仍保留。governed 模式的预算异常用于阻止后续请求，不把已经返回的有效临床候选改写成否定意见。

## 本轮实验的保守口径

四次实验输入硬预留为完整冻结 body 的 UTF-8 字节数加 2,048；这只是保守本地容量会计，不是 tokenizer 保证。每次输出硬预留保持 32,768，未提高上限。campaign 总输入预留为四次之和，最多 4 个逻辑请求和 4 个物理 POST，无恢复、重试或重生成预留。

预算报告分别保存 confirmed、uncertain、active reservations、estimated upper bound 和 remaining capacity。没有 Provider 可信价格，因此 monetary cost 始终为 **UNKNOWN**。

## 四次真实调用的结算边界

| 调用 | 点估计 input | 实报 input | 偏差 | 实报 output | 结果 |
|---|---:|---:|---:|---:|---|
| B1 | 10,691 | 10,383 | -308 | 11,404 | 正常结算 |
| D1 | 10,690 | 10,367 | -323 | 12,816 | 正常结算 |
| D2 | 10,690 | 10,367 | -323 | 27,382 | 正常结算 |
| B2 | 10,691 | 10,383 | -308 | 9,133 | 正常结算 |

四次原始响应均保留，候选是因结构/内容问题被拒绝，不是预算问题。每次 budget trace 均为一次 `reserved → dispatch_reserved → settled → usage_classified`，没有重复结算或释放；每次 attempt/run/response 身份独立。

本轮真实样本没有正 estimate deviation、missing usage、outcome unknown、unsent release 或 transport retry；这些场景仅由上述离线故障注入验证。两次 `/models` GET 不计模型 POST；冻结代码中的模型 POST 均经 governed transport，没有发现绕过路径。没有 Provider 后台日志或抓包，因此结论限于实际保存的回执和调用链。

## 验证边界

- 冻结提交：`9cf6cd08270a8c4b91757a58e0628a5d20e00008`。
- 冻结实验提交回归：**524 passed**，回执为 `frozen_9cf6cd0/full_regression.txt`；独立审查后定点修复的最终源码回归：**529 passed**，回执为 `post_review_full_regression.txt`。
- 上述测试和复放均为离线工程证据；不证明 Provider 永远遵守请求上限，也不证明临床正确性。
- 临床内容与真实医生验收：**REQUIRES CLINICAL REVIEW / NOT RUN**。
