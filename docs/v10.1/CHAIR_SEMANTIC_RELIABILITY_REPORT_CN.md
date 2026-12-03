# V10.1 Chair 语义可靠性与受控模型对照综合报告

## 执行摘要

本轮从基线 `77ab523c45b986e5b82dc9c0b81a28a84efc84e9` 完成预算边界修复、Chair 内容充分性与局部恢复、独立审查、代码冻结和四次真实 Boyue 调用。实验代码冻结为 `9cf6cd08270a8c4b91757a58e0628a5d20e00008`；实验后仅做审查发现的定点修复，不修改原始实验回执。

核心结论：

1. **VERIFIED**：历史 B1 的“调/左”确为 Provider 原始 function arguments，不是 Runtime 生成；旧预算实现确实把实际输入高于点估计 78 tokens 错当成硬失败。
2. **VERIFIED**：新预算机制将点估计、硬预留、实报 usage 和剩余容量分开；四次真实调用均正常结算，没有预算误阻断或响应丢失。
3. **VERIFIED**：四次真实调用都完成 Function Call 和 JSON parse，但 Schema、Runtime、内容充分和专科处理完整均为 0/4。
4. **VERIFIED**：Flash 与 `deepseek-v4-pro` 都未达到 `CHAIR_FIXED_CASE_COMPONENT_PASS`；Pro 在本固定任务上没有减少退化或重复，且消耗更多输出和耗时。
5. **UNKNOWN / NOT SUPPORTED**：现有证据不能唯一区分模型、Boyue 网关/constrained decoding 与接口复杂度的因果贡献，不支持更换默认模型。
6. **NOT RUN**：本轮没有完整 MDT E2E、Final Chair、真实患者、外部临床检索或医生验收。

## 根本问题与已实施修复

### 1. 预算把预测值误当硬限制

历史 B1 输入点估计 10,208、实报 10,286，正偏差 78；旧实现报 `provider usage exceeded the calibrated context estimate` 并阻断后续 B2。该行为混淆了估算准确性与资源授权。

当前实现：

- dispatch 前按硬容量预留；每个物理 attempt 独立记账；
- 响应后按 Provider 实报一次性 settlement，释放已确认未使用预留；
- `estimate_deviation` 只作校准警告；
- `reservation_overrun`、`global_budget_overrun`、`remaining_capacity_insufficient` 分别记录；
- 已收到的 envelope、候选和 usage 始终保留，硬预算异常只阻止后续派发；
- missing usage/outcome unknown 保留不确定占用，不记零；未写出请求按确认未发送释放。

详见 `BUDGET_ESTIMATE_RESERVATION_AUDIT.md`。

### 2. 结构非空被误当作内容充分

新增 `mdt_v10_multi/content.py`，把 Structural Validity、Content Adequacy 与 Clinical Correctness 分开。单字、占位符、截断片段和重复循环进入 `DEGENERATE` 或 `NEEDS_REVIEW`；合理短临床表达不按统一字符数误伤。

CandidateRecovery 只开放目标字段；失败时隔离具体行动及必要依赖，保留其他有效内容，程序不补写临床行动。生产 disposition 覆盖只针对实际完成且有独立判断的专科，失败专科仍是缺失而非阴性意见。

独立审查又发现 `responsible_specialty` 单字漏检，实验后已补入同一检查并完成原 Reviewer 关闭。详见 `CHAIR_CONTENT_ADEQUACY_AUDIT.md`、`INDEPENDENT_REVIEW.md`。

### 3. 新接口仍不能稳定产生可接纳的 Chair Draft

四次固定新接口调用全部失败，说明本轮工作实现的是“可靠识别并隔离退化”，不是“可靠生成通过”。Flash 两次有较完整的行动正文但缺大量必填字段；Pro 两次出现严重单字退化，D2 还出现 3,358 项 risks 和大规模循环。

D1 的 reasoning_content 能详细规划合理行动，最终 arguments 却退化为单字，证明推理文本和结构化输出之间存在断裂；但仅凭现有对照不能判定是模型自身、Provider 网关、结构化约束或共同作用。

## 真实受控实验

- 输入：`SYNTHETIC_MDT_CASE_001` 与 Run 2 原始 P/E、上游交接快照；Molecular Pathology、Neurosurgery 保持 failed/missing。
- 模式：Provisional Chair Diagnostic，不是 Final MDT。
- 顺序：B1 Flash → D1 Pro → D2 Pro → B2 Flash。
- Comparator：实际存在的 `deepseek-v4-pro`，不是未上架的 `deepseek-v4.1-pro`。
- 除 model 外，Prompt、Schema、Function Definition、上下文和参数完全一致；`max_tokens=32768`、temperature=0、reasoning_effort=low，无 seed/top_p。
- 无自动重试、修复、重生成或重采样；两次 `/models` GET 不计模型 POST。

| 调用 | 模型 | Input | Output | 秒 | Schema / Runtime / 内容 / 专科处理 |
|---|---|---:|---:|---:|---|
| B1 | Flash | 10,383 | 11,404 | 44.664 | 均未通过 |
| D1 | deepseek-v4-pro | 10,367 | 12,816 | 179.584 | 均未通过 |
| D2 | deepseek-v4-pro | 10,367 | 27,382 | 336.980 | 均未通过 |
| B2 | Flash | 10,383 | 9,133 | 37.807 | 均未通过 |
| 合计 | 4 POST | **41,500** | **60,735** | **599.036** | **0/4 通过** |

Confirmed usage 为 4 POST / 41,500 input / 60,735 output；uncertain=0，活动预留=0。Pro 的 text tokens 未报告，不是零；价格与 monetary cost 为 UNKNOWN。完整逐次分析、重复指标限制和原始证据位置见 `CONTROLLED_MODEL_COMPARISON.md`。

## 十个必答问题

1. **历史 B1 单字来自哪里？** Provider 原始响应；envelope arguments 与 wire_arguments 逐字一致，Runtime 没有生成或裁剪。
2. **历史 B1 是否是预算误阻断？** 是，实际输入仅比点估计多 78，并未证明硬预算不足；该候选本身仍因内容退化应被拒绝，两个问题独立。
3. **修复后 Flash 两次能否完成？** 不能。0/2 组件通过；主要问题是 sequence/difference/disposition 必填缺失和专科处理未完成。
4. **高能力模型是否减少语义退化？** 没有。这两个 Pro 样本反而更严重。
5. **是否改善专科整合？** 没有。两臂有效专科覆盖均 0/2。
6. **是否减少重复？** 没有。D2 有明确极端循环。Flash 的冻结 repetition flag 含结构枚举假阳性，不能据此声称两臂正文循环等价。
7. **Token 与耗时差异？** Pro 合计 output 40,198、516.564 秒；Flash 20,537、82.471 秒；有效候选均为 0。
8. **是否有模型与 Provider 混杂？** 没有跨 Provider 混杂，但 Boyue 内部路由、checkpoint、量化与 constrained decoding 不可见，仍为 UNKNOWN。
9. **是否支持更换默认模型？** 不支持。既无通过率收益，也无效率收益；未改默认配置。
10. **问题分别属于哪里？** 预算误阻断、内容漏检和指标口径是已确认程序缺陷；原始单字/缺字段/循环是已观察输出问题；接口仍未证明可靠；模型、网关和 Schema 的具体因果份额仍 UNKNOWN。

## 验证状态

| 项目 | 状态 |
|---|---|
| 预算四类概念、一次性结算、硬预算与下游容量 | **VERIFIED（离线反例 + 四次正常在线结算）** |
| 正估计偏差、missing usage、unknown、重试故障注入 | **IMPLEMENTED BUT NOT FULLY VERIFIED（本轮真实样本未发生）** |
| Chair 退化检测、局部恢复、专科处置覆盖 | **VERIFIED（离线及真实退化识别）** |
| 审查后 responsible_specialty 补漏 | **IMPLEMENTED BUT NOT FULLY VERIFIED（离线关闭，无新增在线调用）** |
| 四次受控真实模型调用及输入/参数可比性 | **VERIFIED** |
| Flash 固定病例组件通过 | **0/2，未通过** |
| deepseek-v4-pro 固定病例组件通过 | **0/2，未通过** |
| 原始响应保存与失败候选安全出口 | **VERIFIED（parsed envelope 与原始 arguments；非字节级 HTTP 报文）** |
| 完整六专科/Pharmacy/Chair/Auditor E2E | **NOT RUN** |
| Final Report 与发布验收 | **NOT RUN** |
| 真实患者、外部临床检索 | **NOT RUN** |
| 临床正确性与医生验收 | **REQUIRES CLINICAL REVIEW / NOT RUN** |

## 回归与版本

- 冻结实验代码回归：**524 passed in 55.95s**。
- 审查后最终源码回归：**529 passed in 54.92s**，覆盖 V10.0/V10.1。
- 所有 Reviewer 直接查看代码与原始回执；已定位代码 P0/P1 均关闭，主要 Chair 组件可靠性验收仍未通过。
- 冻结实验提交：`9cf6cd08270a8c4b91757a58e0628a5d20e00008`。
- 最终交付提交及逐文件 SHA-256 见讨论包 `REVISION.json`、`SHA256SUMS.txt`；未 Push。

## 下一轮建议

1. 不把本轮结果包装成 Chair 成功，也不启动完整 MDT E2E；先针对“推理文本合理但 function arguments 退化”建立最小结构化输出对照，区分 Boyue 网关、Schema 子集和模型行为。
2. 优先减少实际 Provider Schema 的嵌套/动态约束组合并做固定响应 replay；任何新实验需重新冻结，不与本轮成功率混算。
3. 保持生产输出能力、六个专科、Pharmacy、Chair、Auditor 和 Readiness/Publication Gate，不以删除角色、降低任务或无限重试制造通过。
4. 只有在同一固定输入达到两次组件通过后，才讨论默认模型或下一轮完整合成 E2E；真实病例仍须单独授权和临床审查。
