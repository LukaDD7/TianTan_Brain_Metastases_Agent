# Chair 内容充分性审计

## 结论与边界

**VERIFIED（离线最小反例与固定响应复放）**：冻结提交 `9cf6cd08270a8c4b91757a58e0628a5d20e00008` 已将结构合法性、内容充分性和临床正确性分开。非空字符串不再自动成为有效行动或理由；明显退化内容会被拒绝、定点修复或局部隔离，且不会由程序补写临床语义。

**VERIFIED（历史原始回执）**：上一轮 B1 的 `action="调"`、`rationale="左"` 直接存在于 Provider 原始 `wire_arguments`，不是 JSON parse、Pydantic construction、字段映射、裁剪或 Runtime normalization 产生。其 `finish_reason=tool_calls`，不能归因为输出截断。

本轮四次新接口调用的逐次结果见 `CONTROLLED_MODEL_COMPARISON.md`。工程接纳不等于临床正确；临床有效性始终为 **REQUIRES CLINICAL REVIEW**。

## 三层验收

| 层次 | 当前责任 | 通过不代表什么 |
|---|---|---|
| Structural Validity | Provider function/JSON Schema、Pydantic、引用和跨字段 Runtime 校验 | 不代表字段有实际意义 |
| Content Adequacy | `mdt_v10_multi/content.py` 的保守工程检查及任务充分性评价 | 不代表临床行动正确 |
| Clinical Correctness | 独立医生/临床审核 | 不由字符规则、行动数量或 Runtime 接纳替代 |

`assess_content()` 返回 `adequate`、`needs_review` 或 `degenerate`。后两者均形成带类别和模型可修复路径的 `Problem`，不会静默当作合格内容。

## 退化检测与短文本正例

当前检查覆盖：

- 空白、纯标点、纯数字或符号；
- 单字符中文、单英文 token；
- `TBD`、`N/A（待补）`、`具体原因：待定` 等占位表达及其常见包装；
- 以连接词、冒号、逗号或中文未完结尾的截断片段；
- 重复 24 字符 shingle 和重复句子，不要求 `finish_reason=length`；
- Chair 的行动、理由、无行动理由、时序、分歧、专科处置、决策缺口和不确定性，以及专科对应的关键内容字段。

中文不按统一最小字符数判断。`观察`、`禁食`、`停药`、`转诊`、`左侧` 在行动字段中返回 `NEEDS_REVIEW`，而不是被写成“临床错误”或自动通过；`复查脑部增强MRI` 可作为充分行动文本。`current_status`/`timeline` 对合理短事实采用不同阈值，但单字、占位符和重复循环仍不可接受。

该机制是保守启发式，不是完整的自然语言语义理解。边界含糊的短内容进入受限审核；是否充分仍可能需人工复核。

## 局部恢复与有效内容保留

实现位置：

- `mdt_v10_multi/recovery.py`：在 CandidateRecovery 中汇总内容问题，把问题映射到同一模型可见契约；修复只开放目标字段，原始终端响应和原始提交保持不变。
- 行动隔离只移除目标行动；混合引用保留仍有效的 action key。若某 sequence step 仅依赖被隔离行动，则该 step 一并隔离，避免悬挂引用。
- `no_action_reason` 是整稿互斥语义的一部分，不可通过删除该字段来“修复”空行动稿。
- 来源采纳在水合为规范对象后复验；若水合内容不合格，修复目标映射回模型实际看见的 `source_ref`，不向模型泄漏 Runtime 内部路径。
- 修复失败或预算不足时保留 rejected/isolated/incomplete 状态，不回退接纳原始退化内容。

## 专科意见处理完整性

`mdt_v10_multi/decision.py::independent_judgment_targets()` 只从本次实际完成、且具有独立判断内容的交接中提取目标。`assessment`、`proposed_actions`、`decision_gaps` 及放射计划、药学核对等独立判断需要至少一个有依据的 disposition；纯观察、限制说明、失败专科和 `not_applicable` 不会被伪造为阴性意见或强制处置。

 disposition 支持 `adopt`、`conditional`、`correct`、`decline` 和 `no_effect`。`no_effect` 仍须指向具体原始条目并解释为何不影响当前决策。生产路径的覆盖校验与模型修复共用同一来源快照；模型只看见 S 引用，不接触内部数组路径。

## 最小反例与回归证据

关键测试位于 `mdt_v10_multi/tests/test_chair_stability.py`、`test_semantic_contract.py`、`test_interface_recovery.py` 和 `test_chair_model_matrix.py`，覆盖：

- 单字行动/理由的定点修复及非目标字段保留；
- 修复失败后仅隔离坏行动及其必要依赖；
- 混合 sequence/decision-gap 引用保留有效 sibling；
- 占位符、截断、重复循环和中英文短表达；
- 短来源采纳的水合复验；
- 生产 disposition 覆盖、缺席专科豁免与模型可见修复；
- 退化专科内容阻止 Final Chair；
- 单字退化是工程验收失败，不被改写为临床否定结论。

冻结提交上的 V10.0/V10.1 全量回归为 **524 passed in 55.95s**，回执：`workspace/traces/v10_1_chair_semantic_reliability_20261204/frozen_9cf6cd0/full_regression.txt`。审查后补漏的最终源码为 **529 passed in 54.92s**，回执：`post_review_full_regression.txt`。

历史 B1 的零网络固定响应复放保存于 `frozen_9cf6cd0/b1_replay/post_fix_replay_result.json`：Provider POST=0，`budget_tripped=null`，但当前 Runtime 明确拒绝单字行动/理由及缺失的专科处置。原始历史回执未修改。

## 四次真实输出与审查后补漏

四次真实调用均被拒绝，内容充分和专科处理完整均为 0/4。Flash 两次主要缺少 sequence/disposition 等必填字段；Pro 两次直接在原始 arguments 中出现大量单字，D2 还出现 3,358 项 risks 和极端重复。详细证据见 `CONTROLLED_MODEL_COMPARISON.md`。

独立 Reviewer 发现冻结实现还漏检 `decision_gaps.responsible_specialty`：D1/D2 的单字责任专科曾可穿透。实验结束后已将该字段纳入检查，保留合理专科短名称并支持条目级定点修复/隔离。该 **P1 已由原 Reviewer 关闭**，但没有用新的 Provider 调用验证；原始实验结果未修改。

另修正了后续实验脚本的重复指标：action key、P/E/action refs、`role/roles` 和枚举不再算作正文重复。该修正不改变本轮任何原始指标或通过判定；Flash 的冻结 repetition flag 具有结构字段假阳性局限，D2 的大规模原始循环则独立成立。

## 未解决风险

- **IMPLEMENTED BUT NOT FULLY VERIFIED**：局部修复机制有离线覆盖，但本轮受控实验按冻结协议禁止自动修复，因此未用新的真实 Provider 修复请求验证该路径。
- 重复率和文本规则可能漏掉更复杂的语义空话，也可能把某些合理简短表达转入人工审核；它们不能替代临床评价。
- 新接口下模型仍在原始 function arguments 中生成退化内容时，Runtime 只能防止其进入有效稿，不能据此单独断定根因在模型、Boyue 网关或结构化输出约束。
