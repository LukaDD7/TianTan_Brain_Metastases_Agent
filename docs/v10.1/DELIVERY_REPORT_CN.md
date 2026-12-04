# V10.1 Chair 真实验证交付

## 验收决定

**Chair Component 未达到初步工程准入。** 在同一合成病例完成 8 个计划槽位，收到 7 份符合 JSON 和发送 Schema 的原答。七份关键叙述均退化，原答经生产 Runtime 复验后拒收。Flash-B2 为 HTTP 408，Provider 处理及用量 **UNKNOWN**。四个单元均为 0/2。完整 MDT E2E 和真实同稿 Evidence Auditor 审阅为 **NOT RUN**，临床正确性为 **REQUIRES CLINICAL REVIEW**。 [六问结论](CHAIR_REAL_VALIDATION_REPORT_CN.md) · [逐槽验收](CHAIR_OUTPUT_ACCEPTANCE_MATRIX.md)

**VERIFIED** Chair 首答及结构修复的 Schema 移除了 P/E 引用填写、药学工作流和执行参数结构。新综合的来源保持待核实，精确采纳按原关系继承，药学临床意图进入 Pharmacy 核对。R3 保留交接中的关键临床信息并降低实报输入用量。新接口和投影对生成可靠性的独立增益为 **UNKNOWN**。 [接口职责](CHAIR_INTERFACE_RESPONSIBILITY_FINAL.md) · [实验对照](CHAIR_CONTROLLED_EXPERIMENT.md)

## 执行与预算

本轮使用 Boyue 实际核验的 `deepseek-v4.1-flash` 和 `deepseek-v4-pro`。全局上限为 250,000 tokens，实报 84,227，408 占用保守预留 40,796，剩余容量 124,977，活动预留 0。计划内独立槽位已执行完毕，未触发全局停机。八次生产 Readiness 均保持 `incomplete`，保留分子病理和神经外科缺席状态。 [预算结算](CHAIR_BUDGET_SCHEDULER_FIX.md)

## 本地提交与验证

分支为 `v10.1-chair-real-validation`，从 `5483ac494bfd162063ba81569d1f7c1d5063b0a4` 开始，上游基线为 `ccb339a60c3ba6fb37f36ca7d12b2a15f2d76b57`。交付提交哈希和工作区状态以讨论包的 `GIT_COMMITS.txt` 与 `GIT_STATUS_AT_DELIVERY.txt` 为准。历史实验及原始回执保存在原路径。

| 验证 | 结果 |
| --- | --- |
| V10.1 全量禁网回归 | 582 通过，4 条冻结上游药学对象序列化警告 |
| V10.0 全量禁网回归 | 82 通过 |
| Chair、Scheduler、语义和传输定向回归 | 101 通过 |
| 独立对抗式复核定向回归 | 138 通过 |
| 冻结 SHA-256 与真实收发配对 | 45 个文件、10 个实验工件、77 个历史输入文件及八槽回执核对通过 |

独立复核发现并离线关闭六项 P2。整改涵盖严格解析、结算及重复身份评分一致性、定点修复范围和历史行动发布兼容。真实实验使用冻结快照，冻结后的整改为 **IMPLEMENTED BUT NOT FULLY VERIFIED**。 [独立复核](INDEPENDENT_REVIEW.md)

## 讨论包

本地讨论 ZIP 存于 `workspace/交付/v10_1_chair_real_validation_20261204.zip`。包内包含七份报告、相对基线的补丁、受影响源码、冻结运行文件、合成输入快照、原始发送体与响应体、用量与指纹、独立复核和禁网回归回执。四次历史 A 作为独立参考随包保存。根目录 `SHA256SUMS` 校验包内文件，外置 `.zip.sha256` 校验压缩包。收发内容来自本轮和所列历史合成实验，凭证保留在本地配置中。
