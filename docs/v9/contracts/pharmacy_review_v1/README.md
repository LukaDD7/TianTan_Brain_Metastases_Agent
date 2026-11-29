# 药学协作与独立审计契约

晚间更新：[API重试、139秒长请求诊断、超时配置修复与实际V3研究报告](RETRY_20261018.md)。工程迭代为rc1.engineering.4；报告已生成，临床质量仍未通过。下文及原implementation_manifest保留engineering.3交付时点快照；本次增量以retry_manifest_20261018.json为准。

2026-10-18：已按先contract、再实现的顺序完成工程候选版。最终报告payload为3.0.0，契约为TTBM-MDT-PHARMACY 1.0.0-rc.1，内部工程迭代rc1.engineering.3。应用release不变，`--pharmacy-review-v1`显式启用并隐含systemic V2；尚未完成临床验收。

- [编码前算法契约](ALGORITHM_CONTRACT.md)
- [编码前版本语义Diff](VERSION_SEMANTICS_DIFF.md)
- [诊断后的实现澄清](ALGORITHM_CLARIFICATIONS.md)
- [实际实施、验证和剩余问题](IMPLEMENTATION.md)
- [最终文件与测试指纹](implementation_manifest.json)
- [实际注册图导出](runtime_graph.mmd)

原发肿瘤SA负责系统治疗策略，药学SA负责逐方案实施审查，Python验证结构/回执/已识别患者事实，独立Clinical Auditor判断证据支持和适用性，主席决定修源方案或修报告。药学输出与原发肿瘤输出分别保留，结构通过不表示临床批准。

```mermaid
flowchart TD
  C[临床专科最新方案] --> P[独立药学SA]
  R[原始病历与实际工具回执] --> P
  P --> V[Python独立验证]
  V --> F[主席Preflight与综合]
  F --> A[引用核验与独立Clinical Auditor]
  A --> G[质量门与Python安全规则]
  G -->|源方案或取证问题，有预算| C
  G -->|报告表达问题，有预算| F
  G -->|完成或明确警示仲裁| O[V3分层报告]
```

本轮保留之前RC1未提交改动及历史试验，不提交或推送密钥、病历或trace。完整病例与最终源码验证的不同范围见实施记录，不能将其合并声称为临床通过。
