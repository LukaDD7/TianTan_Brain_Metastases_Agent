# Evidence reliability实施与验收记录

2026-10-19，TTBM-EVIDENCE-RELIABILITY 1.0.0-rc.1，工程rc1.engineering.7，最终ACI兼容补丁rc1.engineering.7.1。编码前冻结[算法契约与Plan](ALGORITHM_CONTRACT.md)，当前dirty源码完整备份390份。未以HEAD冒充before，未提交或推送。

## 版本与行为

新CLI默认--evidence-reliability v1（不要求同时启用--pharmacy-review-v1）：回执协议1.0.0，运行编排contract1.1.0-rc.1，最终payload3.1.0。无pharmacy时，报告contract_id为TTBM-MDT-EVIDENCE；实际启用独立药学审查时才为TTBM-MDT-PHARMACY。已提交SA修订先经过独立审查，再进入preflight；机械失败、临床否定和SCR失败均可进入既有有界SA源修复，不要求pharmacy标志。审查打断已授权pass时，早于marker中该SA目标Output代数的机械失败余项可恢复到该pass，不额外消耗预算；全局pass数不与SA本地代数混比，当前pass新发生的失败不能借此重复生成。恢复前必须验证原请求digest，缺失目标代数或digest不合法的旧marker安全拒绝恢复。专科草稿中的患者事实必须显式使用claim_type=patient_observation，并携带原始病历中具有临床信息量的原文子串，孤立词语、标点或外部来源标签不符合要求，否则规范为unknown并要求外部执行handle，其他证据等级只要没有执行来源也同样处理；后续文本启发式不得重新分类为患者事实，REF恢复不得把无执行来源声明改成N/A，也不得覆盖unknown；保存的空检索/失败回执保留执行身份但不能作为正面证据，也不得使用模型摘要fallback判为replayable；声明了evidence handle或receipt ID的引用必须先通过执行回执绑定，不能被患者事实分支豁免。原发肿瘤/药学SA源payload保持原版本，新字段有默认值；原1/2/3.0报告读入兼容。所有新运行记录源码fingerprint，specialist hydration也属于受检来源。模型保持SA gpt-6-luna、主席gpt-6-sol；33篇618页全文snapshot和encoder不变。

2026-11-27 起 CLI 仅支持 `--evidence-reliability v1`；旧协议只能从冻结源码精确重现。全局药名别名、药物相互作用错误状态修复仍生效。审计执行状态存在且非complete（包括incomplete/failed/error/partial）时不消耗报告重写预算，直接进入有界仲裁，且不作为当前终稿发布；旧成功报告缺少该字段的兼容读取不变。精确重现旧源码须使用冻结before，而不是只靠legacy开关。来源/协议fingerprint变化后必须新thread，不能续跑旧checkpoint；旧默认legacy checkpoint不会被新默认v1命令静默迁移。

## 已实现

| 原问题 | 实际实现 |
|---|---|
| 标签长JSON末尾ID不可见 | 标签返回小元数据包；原body完整保存在执行回执；真实片段/章节和读取handle明确区分 |
| 回执难找、缩略ID误读 | list_run_receipts按药名/工具/status查找；执行器登记精确短别名；不接受截断er_ ID |
| 重复/修订只有抑制事件 | 优先复用同run/policy/scope/参数且含实际证据内容的成功回执；空检索/空注释不占用成功缓存，失败最多2次实际尝试，序号随执行回执保存 |
| 部分正文被过度拒绝 | 实际存在的partial章节仍可读/引用；缺少所需章节时整项任务不能fulfilled |
| claim漏绑定而静默通过 | CitedClaim.evidence_handle＋按实际片段程序回填；缺失/越权/歧义绑定反馈到原SA preflight |
| 主席删除引用后回灌 | v1只恢复实际使用REF，候选池另存state.source_evidence_pool；旧合并仅legacy使用 |
| 药名显示不同/身份对账不可靠 | 规范成分、途径、地区、组件/章节字段；实际成分优先于查询名；未知保持needs_identity_review |
| 只读一节却声称全完成 | 按每个组件的required_sections或真实请求章节，与实际read回执逐项对账 |
| 本地说明书接入不足 | 明确manifest label_snapshots优先读取路径、hash、版本、途径、地区；未提供真实本地标签时如实缺失 |
| 相互作用失败被当阴性 | error时interaction_found=null、interaction_status=unknown，保留来源错误与有限重试 |
| 独立审计新回执非法/不落盘 | 当前run/evidence-auditor独立scope，新增回执写回state，上游只读 |
| 总分与逐条判断不一致 | 按当前active claim IDs统一计算，缺失/重复审计条目不默认为通过；空列表不能取得完美分 |
| KPS缺失泛化与历史值误用 | 新协议不再把宽正则警告写进所有临床模块；事实账本记录原句定位/日期，程序不把旧值认定当前合格 |
| 落盘报告缺同版检查 | final_checks.json绑定精确report.json hash、draft hash、schema/出处、原规则及结构化action规则、事实账本；未执行门仍为null |

Skill增加问题级取证、推荐正文/表脚注追读、部分结果/错误恢复、句柄引用、药学支持矩阵和独立逐claim审计说明。程序不判断指南医学含义，不新增处方或给药阈值。

## 验收与反例

- 最终广泛回归：**690 passed，2 skipped**，32.24秒；跳过的是既有opt-in live测试，5条PyMuPDF弃用警告。
- 新library **23项测试**包含真实旧Case16十万字标签重放、33篇目录、真实报告最终检查，以及错药/路线、截断ID、跨scope、歧义片段、部分章节、引用删除不复活、审计落盘、缺审计claim、KPS作用域等反例。
- 目录、label元数据、normalize与去重事件不能当正面药学正文；读取不存在/越界章节不生成成功正文。
- 开发10门禁结果、源码前后hash、精确diff和真实病例结果记录于交付manifest；private日志留在workspace忽略目录。

## 真实验证过程

前两轮早期Case16/Case2验证分别约101秒、122秒时由工程师停止，没有将其作为完整病例结果：第一轮补修partial正文可读边界；第二轮补强实际成分冲突优先、逐组件章节覆盖和最终落盘状态。原日志和冻结source分别保留attempt1_*/attempt2_*，源码均未在这些进程运行时修改。

两例完整MDT使用新thread *-r3、工程7源码；41个runtime来源hash在运行前后均一致。之后按[编码前ACI补充契约](ACI_HARDENING_CONTRACT.md)完成7.1纯接口兼容补丁，以专项真实DeepAgent与回归验证。两例完整MDT不是7.1的新完整复跑，报告和冻结源码保持原样。

| 完整运行（工程7） | Case16 | Case2（乳腺癌） |
|---|---|---|
| 进程退出/耗时 | 0 /830.8秒 | 0 /1040.9秒 |
| EGR /严格SCR | 1.00 /1.00 | 1.00 /0.50 |
| 当前报告物理引用 | 9/9通过 | 10/10通过 |
| 候选来源池/实际引用 | 20 /9 | 20 /10 |
| 药学支持矩阵 | 5行 | 0行，仍为缺口 |
| Gate1 | 通过 | 未通过 |
| Gate2/3 | 未执行/null | 未执行/null |
| 最终存档 | 存在未解决门控的研究报告 | 存在未解决门控的研究报告 |

两例final_checks均与实际report.json文件hash一致。Case16在审计后由仲裁改变了报告，新的同版检查发现draft hash不一致；因此不能把此前Gate1通过视为最终稿临床批准。原版Case16 Gate1为EGR0.50/SCR0.75，新版来源链路已改善；但引用集合和计分口径有变化，不能将分数差直接解释为临床准确率提升。

Case2的残余问题包括OCR表格列/脚注未核验、指南/共识/原始试验证据等级混用、未确诊颅内病灶时的适用性外推，以及药学矩阵和地区/产品对账仍不完整。它不是回执存储丢失或Azure网络异常。这些问题被保留为partial/uncertain/待核验，没有放宽阈值通过。

7.1兼容补丁统一6000字符窗口，阻止单hit根句柄绕过未显示全文，并把read handle继续读/选章节的请求透明解析到同一父来源；完整可见的2000字块不再被迫重复读取。缺handle但有唯一精确实际调用参数时允许恢复，不按标题/语义猜来源。

专项真实DeepAgent：gpt-6-luna-2026-09-22，2次真实章节读取，第二次明确使用首次的read handle，父来源一致且原文片段准确，7.08秒。初次两次诊断要求模型数满40字符，虽读到了正确正文但字符数不精确，保留失败记录后改为由程序核验原文片段；不把字符计数交给模型。

## 仍需真实临床资源的部分

本轮实现了本地适用标签/协议入口，没有制造缺失的中国说明书、患者检验、医生gold或盲评。检索/物理引用成功不能自动代表疗效支持、地区适用或可安全给药；语义支持、临床选择和争议仍由各专科、独立审计及医生判断。
