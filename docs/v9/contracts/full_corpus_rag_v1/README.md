# 完整PDF共享证据库版本索引

当前工程实现：**TTBM-FULL-CORPUS-RAG 1.0.0-rc.1 / rc1.engineering.6**，2026-10-19。临床contract1.0.0-rc.1、报告payload3.0.0未变；全文manifest新增2.0.0，兼容原1.0.0选页manifest。临床质量尚未验收。

| 版本/记录 | 状态与入口 |
|---|---|
| 1.0.0-draft.1，2026-10-18 | [原算法契约](ALGORITHM_CONTRACT.md)，保留当时未接入runtime的状态 |
| 隔离词法原型，2026-10-18 | [原型结果](PROTOTYPE_RESULT.md)，不代表混合RAG |
| 1.0.0-rc.1，2026-10-19 | [编码前冻结Plan](implementation_20261019/PLAN.md)，含技术实施、职责和语义diff |
| 同版图像交接修正 | [补充契约](implementation_20261019/IMAGE_HANDOFF_CLARIFICATION.md) |
| rc1.engineering.6实际交付 | [实施与验证结果](implementation_20261019/IMPLEMENTATION.md)、[机器版本清单](implementation_20261019/implementation_manifest.json)、[精确源码diff](implementation_20261019/SOURCE_DIFF.patch) |

本版33篇、618页共享给7类相关SA，Agent按问题检索、追读和看原页。药学负责用药实施，原发肿瘤负责策略，独立审计负责来源支持性；库的访问权不替代各自责任。

补充诊断：[Case16原因、修复设计与验收](FAILURE_ANALYSIS_20261019.md)。复核证实成功标签回执仍在，故将“回执丢失”细化为长结果截断、错误事件回执复用、ID缩写及claim漏绑定；另记录审计scope/落盘缺口。该记录是拟议修复，不表示运行代码已经改变。

后续实施：[Evidence reliability版本、源码diff和实际验证](../evidence_reliability_v1/README.md)，工程rc1.engineering.7.1。原诊断保留为实施前记录，实际完成项与残余问题以新实施记录为准。
