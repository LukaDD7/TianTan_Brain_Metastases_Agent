# Evidence reliability版本索引

当前工程：1.0.0-rc.1 / rc1.engineering.7.1，2026-10-19。新运行contract1.1.0-rc.1、最终payload3.1.0。临床质量结论以真实运行和医生验收为准。

2026-10-20增量：rc1.engineering.8，[审计修订闭环及验收](REVISION_CLOSURE_20261020.md)、[本轮源码版本清单](implementation_manifest_20261020.json)。历史冻结文件保持原样。

当前增量rc1.engineering.8.1：[逐claim审计完整性修复及真实补审结果](AUDIT_IDENTITY_REPAIR_20261020.md)、[最终源码清单](implementation_manifest_20261020_engineering8_1.json)。工程723项通过；Case2完整验收仍未通过。

- [编码前冻结算法契约与Plan](ALGORITHM_CONTRACT.md)
- [ACI兼容补充契约](ACI_HARDENING_CONTRACT.md)
- [实施、语义diff和验收记录](IMPLEMENTATION.md)
- [机器版本清单](implementation_manifest.json)
- [源码差异](SOURCE_DIFF.patch)
- [上轮失败归因](../full_corpus_rag_v1/FAILURE_ANALYSIS_20261019.md)

2026-11-27 起当前运行仅支持 `--evidence-reliability v1`，引用校验只读取保存回执，不实时重跑工具，也不接受无 handle 的参数匹配恢复。历史协议或精确源码重现使用冻结快照；不同 source fingerprint 必须使用新 thread。最小证据链与增量审核见 [实施方案](../../MINIMAL_EVIDENCE_AUDIT_PLAN.md)。
