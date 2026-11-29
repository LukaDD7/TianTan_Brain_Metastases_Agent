# 审计逐claim完整性补丁

日期：2026-10-20；增量rc1.engineering.8.1。基于engineering.8的真实Case2 r4结果，不覆写历史报告、审计或运行回执。

## 实际问题与边界

r4首份报告15条active claims，审计只逐项覆盖10条，另使用2个自造聚合ID代替神外和药学判断；最终审计12条active claims，仍漏2条。稳定claim_id已解决主席改写造成的ID替换问题，但不能阻止审计自行合并条目。缺少逐项判断时，程序不能猜哪些聚合判断适用于哪些claim，也不能把审计格式问题退给临床SA修复。

## 确定性契约

`core/audit_identity.py`对当前report的确切claim_id检查缺失、重复和意外ID。每次审计至多有一次定向模型补审：只提交缺失/重复的声明、当前报告与患者原文；审计模型独立填写每个所需ID的AuditFinding。不得以source_claim_id或聚合ID代替，不对来源/临床判断做Python推导。

已有唯一合法ID的原判断不变，clinical_findings、revision_resolutions和安全判定不变。补审必须正好一条对应每个请求ID，否则保留原失败状态；传输/解析失败同样保持未完成。原始逐项输出完整保存在audit_identity_repair.original_findings，补审前后ID错误和修复状态可回放。汇总分数仍只由Python重算。补齐ID不等于语义支持、等级正确或临床任务解决。

使用现有auditor model，with_structured_output(ClaimAuditIdentityRepair)；不调用新的来源工具，不消费源SA修订轮次，不新增重试循环。已有统一的传输重试上限继续适用。

## 验收

新增5个测试：单次定向补缺、冲突重复须重新判断、错误ID补审不被接受、传输失败保持失败、完整审计/非法报告身份不额外调用模型。测试验证补审不能把已有unsupported判断改成通过。

全套工程回归：**723 passed, 1 skipped**。完整LangGraph编译及严格schema转换通过。

真实验证使用r4保存的最后一份原审计和其实际被审报告，先以SHA-256对齐；冻结原审计经runtime回放，只有新增定向补审调用真实模型。没有重跑全部SA，也没有修改r4原报告。结果：

| 项目 | r4原审计 | 定向补审后 |
|---|---:|---:|
| active claims | 12 | 12 |
| 缺少逐项判断 | 2 | 0 |
| 物理EGR | 1.0 | 1.0 |
| SCR | 0.5833 | 0.5833 |
| 完整通过 | false | false |

实际定向补审14.9秒，status=complete；原有不支持的结论没有被改为通过。SDK报告一条Pydantic序列化提示，结构化结果已通过schema与精确ID校验。

私有回执：workspace/traces/revision_closure_20261020/case2_r4/identity_repair_live_result.json。该实验验证当前runtime补审分支，不代表engineering.8.1再次完成全病例运行，也不构成临床批准。
