# Algorithm Contract：肿瘤临床药学与独立验证

契约ID：TTBM-MDT-PHARMACY；版本：1.0.0-rc.1；日期：2026-10-18。
状态：先行设计基线，随后按本契约实现。临床质量须真实运行和医生验收；代码通过不代表临床通过。

## 1. 问题与范围

当前原发肿瘤SA同时承担疾病策略、完整方案、药学实施及自报覆盖，缺少独立药学责任人。新增oncology-pharmacy-specialist，接收原始病历及全部临床专科最新结果，逐方案审查药学实施，保留独立Clinical Auditor与Python验证。

本次同时修复已复现的确定性安全规则被Auditor空列表跳过问题。普通证据不足保持主席仲裁；不新增全局质量停机门。严格保护独立病例、医生库证据策略、密钥及既有未提交改动。

## 2. 角色边界

| 角色 | 必须完成 | 权限边界 |
|---|---|---|
| 原发肿瘤SA | 疾病/线次/既往失败、获益比较、系统治疗候选与退出方向 | 原始安全条件为方案草稿；不得代替药学核验 |
| 药学SA | 实际用药核对，逐方案用药条件/支持治疗/相互作用/停复药/监测，独立核对患者值，实际取证 | 可提出修订建议；不直接改写原发肿瘤SA的option、疗效排序或新增抗肿瘤组件 |
| Python验证 | 版本/引用/真实工具回执、上下游版本、已识别事实对账、安全规则 | 不判治疗优先级，不把所有临床知识硬编码 |
| Clinical Auditor | 根据原病历及实际来源审阅证据支持与患者适用性，输出类型化finding | 独立于执行SA自评分；不因形式通过就认定临床可靠 |
| 主席 | 方案综合及临床冲突仲裁，依据finding修源头或修报告 | 无检索工具的报告综合不能冒充补证完成 |

## 3. 算法与状态机不变量

P-01 开关`--pharmacy-review-v1`隐含`--systemic-contract-v2`，新最终payload=3.0.0；默认保持旧路径。药学在Stage 2全部完成后调用，可见影像、分子、原发肿瘤、神外和放疗最新结构结果；没有某专科则明确未调用。

P-02 初始临床专科完成检查 → 药学审查 → 确定性workflow validation → 主席preflight → 一致性/辩论 → 综合 → 引用 → Clinical Auditor → 三门。修订后重新检查药学依赖；药学只有在全部上游output ID、revision和内容hash一致时才可复用。

P-03 药学输入保留原始patient_input，与派生专科context明确分隔；输入附source_context_sha256及可审option IDs。药学输出必须绑定同一source_context_sha256，完整覆盖现有系统治疗option IDs；未知/未完成允许，但必须明确列缺口。实际药物状态未知不能自动current/held。

P-04 药学输出不能覆盖原发肿瘤bundle。最终JSON分别保留systemic_assessment、pharmacy_assessment、workflow_validation；Python附source_output_id/revision，不由主席重写。陈旧/结构错误药学结果不得展示为当前有效审查。

P-05 状态的规范检查与临床审计分开。程序输出finding的kind、owner、定位和修复动作，不写临床“已批准”。Clinical Auditor新增clinical_findings，每条明确修复源SA/报告/引用层；有预算时源方案/取证缺陷优先回对应SA，避免先耗完报告重写预算。

P-06 模型调用失败/结构降级继续使用既有有限修订与仲裁。已有SA修订预算限制保留；药学随上游变更刷新不得形成无界循环。药学本身失败也交preflight/有限修订，不静默跳过。

## 4. 证据与患者事实验证

P-07 新模式中受控工具的执行器记录run-scoped EvidenceReceipt，含真实工具名、完整参数JSON、原始结果JSON/hash、策略与scope。模型只引用receipt ID；Python核对回执并回填真实调用。模型不能用自报verified替代回放。相同真实结果在同run允许复用；未知ID/不同scope/hash损坏不得成功。

P-08 药学每个有规则的安全条件需要自己claim IDs，claim与receipt或直接患者事实明确区分。支持合法给药协议/固定快照等证据；不强制所有病例查固定工具顺序或全部七章。分别显示未取证、失败、部分正文、策略限制及不适用；临床适用性仍由Auditor判断。

P-09 Python从原始字段与明确检验标记生成可回读原句候选，不承担完整临床提取。药学独立给fact_checks：present/missing/needs_recent_value/conflicting/uncertain，保留原句/日期。原文已有明确绝对单位候选时，missing应产生核对finding；不把百分比换ANC，不从无单位值计算，不自动将历史值视为当前可给药值。程序不能保证自由文本全事实召回，必须如实声明。

P-10 证据策略standard/offline_fixed/doctor_collection_only在药学、工具、回执和审计中一致执行；策略禁止网络不算Agent拒不查询。病例不能按住院号串联；快照/旧报告不是本run自动正证据。

## 5. 安全及报告

P-11 Gate 3始终运行原有Python安全检查，与Auditor语义违规合并去重；空列表/非Critical列表不得清除规则Critical。此变更适用于全部模式，不改医学阈值。格式问题与普通证据缺口不能升格为Critical。

P-12 Markdown/HTML只渲染药学 authored结论、条件、证据、缺口与source revision。程序验证passed不等于clinical approved；报告必须保留两个独立状态。药学意见不一致交主席，不能自动覆盖临床方案。

## 6. 版本与兼容

最终payload major升3.0.0，因为原“原发肿瘤输出即可视为完整用药实施来源”的职责和必需审查阶段发生语义变化；不可仅补字段冒充2.x兼容。PrimaryOncologyOutputV2及其2.0.0/1.0.0-rc.1契约保留；药学自身payload=1.0.0、review_version=1.0.0。新MDT报告contract_id=TTBM-MDT-PHARMACY、contract_version=1.0.0-rc.1。

V1/V2/V3 reader显式分派，未知版本拒绝；旧模型直接读取V3拒绝。旧checkpoint仅能按原run context恢复；启用新模式必须新thread。应用release不变，V3默认不开启；关闭开关回旧流程，但不会恢复已确认的安全分支缺陷。

## 7. 验收要求

1. 单测：版本、注册/工具/Skill、依赖hash、重复/漏option、患者引用、receipt漂移/伪造/跨scope、策略、药学意见不篡改源方案、安全空列表、定向返修与旧模式回归。
2. 真实依赖集成：SQLite checkpoint、完整graph路由/真实工具或manifest回执；LLM feature另跑真实Azure药学调用，不以假输出冒充模型通过。
3. 修改graph/state/formatter/prognosis按AGENTS推荐及相关全套回归；完成develop-skill十步验证。
4. 至少一个新模式完整病例运行或明确保存失败/未完成状态；报告真实scope，独立区分工程、真实API、完整流程及医生验收。
5. 测试产物、私有病历与密钥仅本地忽略目录。源码/文档manifest记录before/after hash、测试命令、结果、run ID与未完成项；不虚构commit或临床提升率。

## 8. 本轮不声称实现的能力

全病历100%事实召回、自动表格视觉剂量认证、医生盲评通过、全病例收益和多模型因果结论不在本轮工程验收声明内。新增模块不能把这些未实现能力包装成硬保证。
