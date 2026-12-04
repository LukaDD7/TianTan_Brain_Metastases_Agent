# V10.1 Chair 真实 Provider 受控实验报告

## 1. 最终结论

**VERIFIED：** 真实实验已按既定停止规则提前结束，共发生 **4 个物理 POST**：Strict 探针 2 个、Chair A 条件 2 个；无自动重试、定点修复、补发、fallback 或完整 E2E。已确认 Provider usage 为 **18,001 tokens**，但 `A_pro_1` usage 缺失，故全实验实际总 usage 仍 **UNKNOWN**，不能把缺失记为零。

**Chair Component 未通过：** `A_flash_1` 收到完整响应，但原始生成已有重复循环且 Runtime 拒绝；`A_pro_1` 为 HTTP 400，无响应 envelope、response ID、usage 或候选。B/C 全部 **NOT RUN**，D 因 Strict enforcement 未验证而 **NOT RUN**，完整合成 MDT E2E **NOT RUN**。

**UNKNOWN：** 新接口是否优于旧接口、输入投影是否有增量收益、Strict 是否改善 Chair、Flash 与 Pro 谁更稳定、Pro 的 HTTP 400 远端具体原因、Provider 内部网关路由、实际总 token 与费用。两次 A 调用不足以支持模型排名或统计显著性结论。

## 2. 冻结与可比性

真实请求冻结代码为 `2e83b680f9c53ac61f84250c1f9bbdc1ccca6ccf`。冻结后审计补丁只修正后续运行的停止原因优先级及测试/报告，**没有修改历史回执，也没有用补丁代码冒充新真实调用**。

- 输入：`SYNTHETIC_MDT_CASE_001`，仅合成数据。
- 模型：`deepseek-v4.1-flash`、`deepseek-v4-pro`，均为 `/models` 实际返回的精确 ID；没有替换成不存在的 `deepseek-v4.1-pro`。
- 参数：`temperature=0`、`reasoning_effort=low`、`max_tokens=32768`、`stream=false`、相同 tool_choice 和 endpoint。
- B/C 的冻结 Provider Schema 完全相同；D 仅比 C 多 `function.strict=true`。
- B：14,299 chars / 22,377 bytes / 估计输入 6,618 tokens；C：12,545 chars / 20,487 bytes / 估计输入 6,145 tokens。估计只用于预留，不是 Provider usage。
- 冻结完整性独立复算：controlled source 44/44、artifact 28/28；strict source 45/45、artifact 6/6；历史输入 77/77、16 个 Chair body 全部匹配。

原始根目录：`workspace/traces/v10_1_chair_cognitive_redesign/real_provider_2e83b68/`。

## 3. 计划与实际执行

| 条件 | 接口 / 输入 | 每模型计划 | 实际执行 | 状态 |
|---|---|---:|---|---|
| A | legacy / 原始完整输入 | 2 | Flash 1、Pro 1 | **PARTIAL / FAILED** |
| B | semantic / 原始完整输入 | 2 | 0 | **NOT RUN** |
| C | semantic / Ready-to-reason 投影 | 2 | 0 | **NOT RUN** |
| D | C + 显式 strict | 2 | 0 | **NOT RUN** |

执行顺序从 `A_flash_1`、`A_pro_1` 开始。Pro 的非重试传输失败触发停止，后续 10 个 A/B/C 请求均未发送。Strict 探针先于主实验执行，2 个 POST 不计入 12 个主要逻辑请求，但计入全局 18 POST 上限。

## 4. 两次 Chair 原始结果

| 指标 | A_flash_1 | A_pro_1 |
|---|---|---|
| run_id | `20261204T063921_b9a268d32555` | `20261204T064003_5c1fef6025bc` |
| 物理 POST | 1 | 1 |
| HTTP / transport | 200 / COMPLETED | 400 / TRANSPORT_FAILED (non_retryable) |
| elapsed | 42.341985 s | 31.785259 s |
| response / function | 有 / 匹配 | 无 / NOT_EVALUABLE |
| finish_reason | `tool_calls` | null |
| input / output | 9,925 / 6,922 | 缺失 / 缺失 |
| reasoning / text | 4,402 / 2,519 | 缺失 / 缺失 |
| confirmed total | 16,847 | UNKNOWN |
| canonical output | null | null |
| publication | false | false |

### A_flash_1：原始生成退化，不是 Runtime 裁切

Provider 原始 function arguments 顶层只有 `current_status`，条目只有 `statement`，原始即缺 `p_refs`。statement 长 3,073 字，含“终。”342 次、“中止。”294 次。由此可区分：

- Function envelope、JSON object：通过；
- 原始内容充分性：`repetition_loop` REJECT；
- fresh current-code Runtime replay：`required source is missing from submitted content`，候选 rejected；
- L6 行动集合：**NOT_EVALUABLE**，不能将不可评价写成“行动合理”或“模型没有行动能力”。

这证明退化在 Runtime 处理前已经存在；模型解码、Provider 工具层与网关各自贡献仍 **UNKNOWN**。

### A_pro_1：传输失败，不是模型内容失败

HTTP 400 后没有完整响应，不存在可用于 Schema、语义、专科整合或行动评价的 function arguments。非重试分类只禁止再次发送，不解释远端 400 根因。`L8.no_retry_or_repair=false` 是该失败记录的保守标志，不表示发生重试；attempt ledger 只有一个物理请求。

## 5. L7 补充审计：保守失败不等于专科丢失

原始 `A_flash_1` 与 `A_pro_1` 的 L7 `pass=false`，但同时记录：

- `missing_records_preserved=true`；
- molecular_pathology 与 neurosurgery 均为 failed/missing；
- `absent_specialist_dispositions=[]`；
- `publication_attempted=false`。

A 使用 legacy context，缺少新接口显式 `synthesis_mode=provisional`，因此 L7 是 **CONSERVATIVE_FAIL / NOT_EVALUABLE**，不是“Chair 编造缺席专科意见”或“缺席记录被删除”的证据。本报告不重写历史分数，也不把它转换成通过。

## 6. 停止原因勘误与定点修复

冻结 `controlled/results.json` 中后续 NOT_RUN 的 reason 为 `completed response lacked a Provider response ID`，但实际触发事件是 `A_pro_1` HTTP 400。代码原先先检查 response ID，再检查 transport status，造成**文案归因错误**；实际停止行为正确，未额外 POST。

最终补丁在以下两个文件把 `TRANSPORT_FAILED/OUTCOME_UNKNOWN` 放到 completed-response ID 检查之前：

- `scripts/v10_1_chair_controlled_experiment.py`
- `scripts/v10_1_chair_strict_probe.py`

controlled 与 Strict probe 分别新增参数化回归，覆盖 HTTP 失败、OUTCOME_UNKNOWN 和 HTTP 200 缺 ID 三种情况；未知结局不会被确定描述成 failed。历史 JSON 保持原样；正确实验解释以本节为准。

## 7. 预算结算

| 项目 | 数值 |
|---|---:|
| 全局硬上限 | 18 POST / 250,000 confirmed tokens |
| 实际 POST | 4 |
| Strict confirmed usage | 1,154 |
| Chair confirmed usage | 16,847 |
| 合计 confirmed usage | 18,001 |
| usage 缺失 | `A_pro_1` |
| A_pro 保守预留 | input 38,039 + output 32,768 |
| 含该预留的保守口径 | 88,808 |
| 实际总 usage / 费用 | UNKNOWN / UNKNOWN |

Preflight 在发送前通过；预留不是实际消耗。本次直接停止事件为 A/Pro HTTP 400；其 usage 同时缺失，后续 dispatch 必须保持阻断，且不得按零消耗结算。

## 8. 可复核证据

- 主结果：`controlled/results.json`、`summary.json`、`execution_status.json`
- 预算：`campaign_preflight.json`、`campaign_budget.json`、`campaign_usage_settlement.json`
- 模型选择：`live_model_selection.json` 与 `live_discovery/`
- 两次原始材料：`controlled/invocations/<run_id>/`
- 冻结请求：`controlled/<condition>/<model_slot>/request_body.json`
- Strict：见 `PROVIDER_STRICT_CAPABILITY_REPORT.md`
- 最终测试：根目录 `final_v10_1_pytest.log`、`final_v10_0_pytest.log`

所有真实 Chair 内容均为合成测试；临床意义 **REQUIRES CLINICAL REVIEW**，且本轮没有任何临床批准或发布结论。
