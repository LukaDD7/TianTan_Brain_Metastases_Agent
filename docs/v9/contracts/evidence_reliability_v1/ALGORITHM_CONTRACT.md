# Evidence reliability算法契约与实施Plan

2026-10-19，TTBM-EVIDENCE-RELIABILITY 1.0.0-rc.1，工程rc1.engineering.7。编码前冻结；依据Case16 FAILURE_ANALYSIS_20261019。模型、33/618全文快照不变。新运行临床编排契约1.1.0-rc.1、报告payload3.1.0；新增字段有默认值，旧payload仍可读，不改旧快照。

2026-11-27 当前边界：仅支持 v1；citation verify 读取保存回执，不再实时执行工具。增量审核与复用规则以 `docs/v9/MINIMAL_EVIDENCE_AUDIT_PLAN.md` 为准。以下实施顺序和历史记录保留用于追溯，不代表仍可从 CLI 选择 legacy。

## 语义diff

| 维度 | before | after |
|---|---|---|
| 大结果 | 单行完整JSON，末尾receipt易截断 | 有界元数据包＋完整正文回执；登记短handle与片段/章节handle，按字符分页读取 |
| 重复/修订 | 抑制事件代替原成功正文，无回执目录 | 同scope/同policy且含实际证据内容的成功回执复用；空结果不占用成功缓存；目录发现；失败仅有限重试，不把事件当成功正文 |
| claim绑定 | ID/args缺失静默跳过；SA自报verified | handle选择，程序填物理来源/原文；漏绑定反馈原SA；执行验证与语义支持分开 |
| 引用生命周期 | 自动补入所有上游正引用 | 实际REF使用集决定active claims；其余保留候选池/弃用审计，禁止自动复活 |
| 药品身份 | 显示名称单字符串比较 | 保守结构化药名/制剂/途径/地区/组件对账；未知明确；本地已登记标签可用 |
| 外部失败 | interaction_found=false可能误导 | 失败unknown/null，来源限制和可重试状态；不据此放行 |
| 审计 | scope不合法，新回执不落盘，EGR可由模型自由填 | 独立合法scope＋增量落盘；逐claim计算覆盖与EGR/SCR；缺项不默认为pass |
| 最终落盘 | 部分门未执行且缺最终hash检查 | 相同report hash的结构、引用绑定和规则检查附件；未执行门仍明确not_run |
| Agent工作流 | 可查库但可能仅读首页 | 问题级取证/支持矩阵、原文/表脚注追读；程序检查执行关联，独立SA判语义 |
| 患者事实 | 引句校验＋宽缺项警告 | 日期/单位/原句事实账本，结构化缺项按影响域；不将KPS缺失泛化成所有治疗域失败 |

## 边界

程序负责执行、哈希、权限、版本、句柄、章节/范围定位、引用生命周期和结构检查。SA负责临床问题/方案、必要证据选择、原文解释与适用性；独立审计可否决SA。物理可回放不自动赋予临床支持。未知/失败与不适用均有独立状态，普通缺口有限定向修订或主席披露仲裁，不设计全局一键停机。

不制造缺失的中国适用药品说明书、患者检验或医生评分。实现现有本地label snapshot接入口与来源地区字段，未提供真实资源时报告缺口。医生盲评/临床gold需后续真实输入，工程测试及两例真实MDT不能冒充医生临床批准。规则仍保留原规则结果；新增结构化行动审计不能静默抹除旧安全失败。

## 实施细节与顺序

1. 冻结当前dirty源码、Plan hash和模型/证据配置。新library skills/evidence_reliability遵循10-Gate；先problem/boundary/contracts/API再实现，不提交患者、索引或密钥。
2. ReceiptStore保留原完整row校验；新短handle由run/scope/receipt确定性生成，精确映射、拒绝截断和越scope。每个hit/section生成选择句柄；标签大结果只返元数据，正文经read获取。分页结果携带本页正文hash及原receipt，不能丢失父来源。
3. 成功结果按规范参数＋policy/run/scope匹配，重复调用返回同原回执；失败区分retryable并限定重试。续跑从已存回执恢复，不因仅有AI tool call就误判已有成功结果。
4. CitedClaim新增evidence_handle；绑定命中唯一已执行片段后回填参数、真实原文和provenance，清除SA自证；反馈未绑定/错误来源。Skill新增目录/追读/claim示例与失败修复；原SA职责不变。
5. report只恢复实际使用REF；所有候选来源另存state。审计逐claim给出replay/support/applicability，Python算分并检查未审计claim；非direct审核同时给出结构化replace/withdraw承接，replace必须在同一来源代次完整执行且不得截断，withdraw不得保留该来源active claim。不会通过删除全部方案制造高分。最终落盘再附同hash检查记录，不以此替代graph未执行门。
6. 保守药物/route/section别名、组件身份对账；固定manifest local标签保存jurisdiction，未取得正文仍保持失败/partial。API错误不能返回阴性相互作用结论。
7. 单测覆盖10万字、大结果真实DeepAgent中间件、重复/续跑、并行scope、歧义/错误handle、删引用、错药、审计落盘、最终hash、事实日期。集成使用真实旧Case16 SQLite/回执及33篇快照，不重查网络标签证明旧问题消失。
8. 跑项目必需及完整回归、10门禁；固定模型/全文快照运行Case16及一个不同病种病例，保存新源码/hash/访问回执/全部门控状态。最终记录明确实际改善与残余问题。

## 回滚

当前 CLI 仅支持 v1。旧协议通过冻结源码和旧 snapshot 重现；新运行只启用新 thread，运行 context/fingerprint 不同拒绝恢复。旧运行产物原地不改写。
