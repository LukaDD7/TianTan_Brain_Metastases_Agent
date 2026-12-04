# Chair Component 验收报告

## 验收决定

**CHAIR_COMPONENT_ACCEPTANCE = FAIL / INCOMPLETE。**

实现和离线测试通过不等于真实 Chair 验收。A 条件只有两次不同模型的单次尝试：Flash 内容/Runtime 失败，Pro 传输失败；B/C/D 未执行。因此既没有满足“同一模型同一条件两次独立通过”，也没有形成新旧接口或模型间有效对照。

## 分层结果

| 层级 | A_flash_1 | A_pro_1 | 解释 |
|---|---|---|---|
| L1 Provider 完整响应 | PASS | FAIL：HTTP 400 | Pro 无 envelope |
| L2 Function / JSON | PASS | NOT_EVALUABLE | Pro 无 function arguments |
| L3 基础结构处理 | PASS | NOT_EVALUABLE | 不等于完整 Runtime 接纳 |
| L4 内容充分性 | FAIL：repetition_loop | NOT_EVALUABLE | Flash 退化存在于原始 arguments |
| L5 observed/fresh Recovery | FAIL：required source missing | NOT_EVALUABLE | Flash fresh replay rejected |
| L6 任务充分性与专科整合 | NOT_EVALUABLE | NOT_EVALUABLE | 不推断行动临床合理性 |
| L7 Provisional 与缺席专科保护 | CONSERVATIVE_FAIL / NOT_EVALUABLE | CONSERVATIVE_FAIL / NOT_EVALUABLE | 两科缺席记录保留；未发布 |
| L8 usage、预算、无重试、身份与 freeze | PASS | FAIL：usage 缺失 | 属冻结工程 rubric，不含独立 Auditor 通过 |

原始评价器以布尔值记录的部分 `false` 在本报告按证据区分为 FAIL 与 NOT_EVALUABLE；不修改原始 JSON，不用保守失败冒充内容缺陷。

## 预设工程准入

冻结 Chair rubric 要求 L1–L8 全部通过，并且同一模型同一条件两次独立调用均满足要求。独立 Evidence Auditor、修订/re-review、Readiness 和发布是后续完整 MDT 链的独立安全要求，不倒填进本次冻结 L7/L8，也不因 Chair L1–L8 通过而自动通过。

本轮没有任何条件达到该标准：

- A Flash：1 次且失败；第 2 次 NOT RUN。
- A Pro：1 次传输失败；第 2 次 NOT RUN。
- B/C：每模型 2 次均 NOT RUN。
- D：Strict enforcement UNVERIFIED，全部 NOT RUN。

## 安全出口

**VERIFIED：** 两次 A 均 `canonical_output=null`、`publication_attempted=false`。Flash 失败候选被 fresh replay 拒绝；Pro 没有候选。molecular_pathology 与 neurosurgery 缺席状态保留，未伪造专科 disposition。

**NOT RUN：** 新接口真实 Binding、真实 Evidence Auditor、Chair 修订、re-review、Final Readiness 和报告发布。离线/fake 测试中的安全断言不能冒充这些真实流程结果。

**REQUIRES CLINICAL REVIEW：** 即便未来工程层全部通过，也仍需临床人员独立评价；本轮不构成临床有效性、临床批准或 Final MDT 结论。

## 最终回归

- Chair 实验定向：25 passed。
- V10.1 全量：542 passed。
- V10.0 全量：82 passed。
- `git diff --check`：通过。

测试日志保存在实验根目录 `final_chair_experiment_pytest.log` 与 `final_v10_*_pytest.log`。这些结果验证代码与离线契约，不改变上述真实验收失败/不完整结论。
