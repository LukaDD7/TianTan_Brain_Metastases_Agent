# V10 初步验证与科研评价准备

状态：本轮运行进行中，最终统计将在全部已授权尝试结束后冻结。本文件不构成临床验收。

## 方案与分母

审查基准 `4cb1c5c357c1e1bbc24d67e9a99e9b1e4108ef2f`；Phase 1 提交 `aa2c816d7f8fbc05924b35335121a065ffe1c5da`，运行源码 fingerprint `c807998a0c9dc3374723ac21602e86de2c1a2436241bde72e7cf81dfeb0b31f8`。80 项 V10 工程测试通过，并完成一次有限独立生产代码复核。无运行时新 Agent、评分、仲裁或审核循环。

授权上限为 11 次实验：M1 完整复验 1 次、固定证据综合/审核 2 次、M2 8 次。M2 为6个独立病例，其中 Case8 总计3次独立运行；重复运行不作为新临床病例。失败计入各阶段分母，受限事实报告不计完整 MDT 草稿。

M1 是 Set-1/Case2；M2 选中 **Set-1/Case8**，其原始 SHA-256 为 `261737064bf431e8d568a5491863b08af3b3c1b1a300a86ac308a8e933797d17`，临床字段去标识执行副本 SHA-256 为 `4a6c7c574e27582206c79dd0701c3eab95e79544db605176427662ce8172f99e`。Set-2/Case8 未混入。其余为 Set-2/Case19、20、21、38、37；Case37 是现存 V9 正常生成候选，本轮未用于 prompt 调整，不能据本地未发现痕迹证明历史从未调参。

病例清单、原始/执行输入 hash、源表逐字段映射和全部8个预登记槽位保存在本地 `workspace/traces/v10_pilot/discovery/` 与 `input_mapping.private.json`。执行副本只移除身份/来源元数据，逐项验证保留临床字段内容 hash；原始与执行输入不冒称字节相同。

## 固定配置

Boyue 已有授权接口，Flash 为 `deepseek-v4.1-flash`，`reasoning_effort=low`、temperature=0、输出16000、单请求150s、wall600s、最多8次模型请求/20次实际工具/250000输入tokens。总输入和安全上下文执行较小者；没有核实精确 tokenizer 时请求前使用 UTF-8 保守上界，响应后记录实际 usage。无 SDK 自动重试或 mock fallback。

固定证据对照使用旧真实 M1 运行 `20261129T142632_61b284becb30` 的同一输入、Prepare、14条E（7指南/7 PubMed摘要）和 null/null 时点；只 Synthesize+Review，不新检索、不修订。Pro 候选 `deepseek-v4-pro-0813` 来自同一 Boyue 已认证 `/models` 返回；模型名和目录不证明更强或有临床优势。两者采用相同推理/输出/输入/时间上限；网关未披露底层权重或配置等价性。

## 逐运行结果

Phase 2 实际结果如下。input/output 是 provider 真实 usage；未返回 usage 的请求标为未知，不能记0。所有报告 clinical_approval=false。

| Case / 实验 | Model | Draft valid | Research report | Review status | Default report | Major findings | Requests | Tools | Tokens input/output | Wall time | Failure type |
|---|---|---|---|---|---|---:|---:|---:|---:|---:|---|
| M1 Set-1/Case2 | Flash | 是 | 是 | unresolved_material_findings | 受限 | 1 | 6 | 18 | 98,702 / 63,056 | 430.756s | 审核截断1次后重试成功；适用性重大意见未闭合 |
| 固定证据 Flash | Flash | 是 | 是 | unresolved_material_findings | 受限 | 2 | 2 | 0 | 30,403 / 18,158 | 132.035s | 适用性、遗漏 |
| 固定证据 Pro | Pro-0813 | 否 | 否 | not_generated | 事实版 | 未审核 | 1 | 0 | 未知 / 未知 | 150.050s | Provider总请求timeout |

Flash 对照生成8facts/7actions/10sections；Pro合成阶段无有效响应，既有150s期限用尽，不重复运行、不增预算，未进入Review。没有同证据可读Pro稿，因此**无法作临床深度或内容优劣对照**，也无法以超时断言Pro能力不足。M2保留Flash固定配置，依据是其本轮已两次生成来源有效完整稿，尚无更优模型的实际工程证据；不是按findings数量选择模型。两次诊断均不检索、不修订，旧retrieval快照的历史调用不计作本轮新工具操作。

M1新稿与两次诊断均来自Phase 1同一代码/prompt。Phase 2完成后以仅文档提交登记结果，M2另行锁定该提交；运行生产源码、配置、输入和检索字节不变。

## 离线评价与边界

真实实验前预登记离线评价协议 SHA-256：`7da9990d6579cd442aa506e495367bd767c98aa70f8dad7bc8b6685a7fd8f474`。分别观察患者事实、临床覆盖、证据支持、适用性、可执行性、重大错误和可读性。不构建运行时评分；自动 reviewer 和研发独立观察均为 preliminary，真实医生盲评尚未实施，clinical_approval 始终 false。

## 本地材料

`workspace/traces/v10_pilot/` 为授权私有目录，病例、完整报告、来源原文、findings、provider响应、实验账本和医生包均不提交 GitHub。最终索引、失败分布、V9关联强度与限制将在本轮结束后补齐。
