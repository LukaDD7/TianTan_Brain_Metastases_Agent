# Case16可靠性失败：原因、修复设计与验收

2026-10-19，诊断记录v1。基于rc1.engineering.6完整MDT真实trace、SA内部checkpoint、现有源码与离线回执重放。本记录补充此前“引用回执丢失”的粗略描述，不修改冻结Plan、历史结果或运行代码。以下修复为拟议，尚未实现。

## 结论与证据边界

不是45条回执从存储丢失：本次合并到state的45条回执均通过完整性和运行绑定校验，其中包含成功、失败、无命中及去重事件。完整性正确不等于正文存在，更不等于临床支持成立。

真正断点分布在：大结果交接、回执发现与复用、SA claim输出绑定、报告引用生命周期、工具身份/地区覆盖以及语义支持判断。整库接入只解决其中的资源可访问与定位问题。最终Gate1 EGR0.50/SCR0.75是此次审计指标，不能解释为“治疗建议50%正确”。

## 1. 成功药品标签存在，但Agent拿不到稳定handle

### 已确认的因果链

- 首次英文pemetrexed查询实际成功，receipt er_766dea88…；盐名英文查询也成功，receipt er_4105dd46…，均有content_available及6个safety_sections。
- 两个完整工具结果各约10.4万字符。record_result在JSON末尾追加evidence_receipt_id；JSON没有物理换行。
- DeepAgent将大结果转存/large_tool_results，模型收到约1657字符预览，不包含receipt ID。后续read_file对这个单行文件返回80000字符截断结果，仍没有末尾ID。故“正文存在但ID不可见”是实测交接缺陷。
- 再查相同参数被dedup抑制；外层receipt wrapper为抑制消息另记er_2037f08…，消息不含原成功receipt ID或safety_sections。
- SA拿抑制事件ID读取dosage_administration，实际返回section_not_in_receipt；又拿中文未命中回执读章节，同样失败。
- 第二轮修订调用fetch_evidence_receipt时，模型实际只传er_4105dd46，而非完整ID，因此返回unknown_or_invalid_run_receipt。这不是完整成功ID被存储层删除。

离线原样验证：完整er_4105dd46…可成功读取dosage_administration；前8位缩略ID失败；抑制事件ID没有药品章节。没有发出新API请求。诊断结果保留workspace/traces/full_corpus_rag_20261019/receipt_handoff_diagnosis_20261019.json；原始病例与标签正文不复制到本公开记录。

代码位置：core/evidence_receipts.py::record_result / fetch_evidence_receipt；core/tool_dedup_guard.py::dedup / seed_dedup_history；core/sa_configs.py::_PHARMACY_TOOLS。

### 针对性修复

1. 工具返回有界“小信封”：receipt_handle、完整ID、tool/status、药品/制剂/地区/版本、available_sections、每节长度、内容hash和读取入口；正文存artifact/receipt store。短元数据不能与十万字正文一起被大结果截断。
2. 增加list_run_receipts(tool_name, canonical_drug, status, scope)，返回当前run/policy允许的目录；工具生成短别名E17并在执行器映射到完整ID，Agent不负责抄写hash。未知/歧义别名应明确拒绝，不能模糊匹配补造来源。
3. fetch按章节和字符分页读取，不通过单行文件的行offset找正文。章节不存在时返回该回执类型及同药成功回执候选；候选只供选择，不能静默换成另一药或另一版本。
4. dedup缓存成功回执指针，重复调用返回原source_receipt_id和可读章节，另记dedup事件；抑制事件不充当正文证据。失败请求区分retryable，网络错误允许有限重试；no_hits走别名/数据源修复，避免永久抑制与无限重试两个极端。
5. 缓存键绑定run、policy、manifest、参数/来源版本，续跑从真实工具结果和回执恢复，不只从“曾发出过调用”恢复。

验收：10万字单行结果下，小信封始终可见；首次/重复/修订后均可在不联网时取到原成功章节；失败/normalize/抑制回执不能冒充正文；跨病例、跨policy与歧义handle拒绝。

## 2. 指南查到了，但CitedClaim缺绑定

分子SA和放疗SA实际检索了全文，但相应claim的evidence_receipt_id、tool_args_json为null，部分claim_id也为null。放疗SA还自报verified=true。bind_claim_receipts只在有完整可精确匹配tool args时补找receipt；ID和args都没给时直接continue，不能凭文字判断是哪次检索。调用端也未消费该函数返回的错误列表。因此SA结构化返回success并不代表引用任务完成。

修复：每个搜索hit/章节由执行器生成passage/section handle；SA只选择handle、写claim和适用性解释。执行器确定性回填tool参数、source_agent、文档/页/行/hash和稳定claim ID。出处存在性、读过的范围、临床支持性分别记录，不让模型自报verified。漏绑定进入明确的binding_findings并指向原SA定向修订；普通缺口可披露并由主席仲裁，不能直接伪造绑定或停整个流程。

只凭同一文档标题不自动补绑；一个搜索回执有多个hit时必须定位到具体passage。真实回执存在也不能据此把全文所有句子视为已读或受支持。

验收：同一篇多个hit、多次不同query、并行SA、续跑revision、错误/越权handle均有反例；缺ID不能静默消失，自报verified不增加支持性分数。

## 3. 主席删除的引用又被代码加入

本次主席修订明确要求删除两条不可验证的正面指南声明，但node_orchestrator_review在_restore_ref_citations_and_substitute只收集实际使用REF后，再调用_merge_report_citations。后者设计为“append every positive SA citation”，重新补入上游来源；最终12条引用仍含分子和放疗两条失败claim。该段是实施前既有代码，本版未改。

修复：区分source_evidence_pool（全部候选）、active_report_claims（当前报告实际断言）、rejected/deferred（弃用/待核验）。只为当前实际使用的handle回填provenance；弃用项留在审计历史，不能被自动恢复。引用必须关联具体报告claim/action与report_revision/hash，不能只比较citation字符串。

验收：主席删除/降格后，最终正文、方案evidence_ids、claim列表三处同步；未使用的旧SA claim不再进入当前报告支持率分母；历史审计记录不被抹掉。与此同时保留决策问题覆盖检查，防止“删掉全部证据/治疗讨论就自动高分”。

## 4. 检索命中不等于读到支持推荐的正文

原发肿瘤SA实际fetch指南1–100行，读取的是首页/方法学；它已披露未取得具体推荐，而非伪造已读，但仍没有完成具体策略的正面取证。药学做了8次全文search，也不能用次数证明安全规则已被核实。

修复分层：Skill规定按临床问题拆解、查看hit实际内容、追读推荐段/适用人群/表脚注，必要时看原图；SA自己提出任务相关evidence obligations。程序仅检查是否有对应已读passage/section、引用范围和真实执行状态；独立审计判断是否支持、是否外推、是否适用于患者。没有证据时保留条件性缺口和下一步，不强迫选一个方案。

拟议支持矩阵：临床问题→候选方案→适用人群/治疗线次→疗效依据→药学实施条件→已读来源→支持/部分支持/不支持/待核验。不能只按“有一个非空citation”打钩。

验收：指南首页、摘要、参考文献、异病种、否定推荐、错列/脚注和真实适用推荐作为成对反例；评价临床相关性和支持性，不以命中率或工具调用数替代。

## 5. 药名、制剂、地区与查询状态没有分开

本次卡铂成功英文标签回执实际存在，但药学仍有名称对账警示；既往回放已证明“卡铂静脉输注”精确别名未命中可造成误报。培美曲塞成功产品的active_ingredients字段为空，identity还有抽取完整性限制，不能以空数组推断错误药物。中文盐名/中文route这次也没有成功修复查询。卡瑞利珠单抗本次美国标签库返回no_hits，不能推出中国本地适用说明书不存在。

修复：结构化区分原始药名、规范成分、盐/制剂、给药途径、联合方案组件、jurisdiction、产品版本和身份核验状态；使用经验证别名/产品映射，未知项进入needs_identity_review，禁止简单删词合并不同药物。按字段比较身份，联合方案逐组件对账，避免单药回执充当联合全覆盖。另接入有版本/hash/来源的本地适用说明书及给药协议，仍由药师核验。

章节参数使用受控枚举和明确别名映射，返回invalid_sections/allowed_sections；不能把错拼参数解释成没有临床证据。网络错误、无命中、部分正文、产品身份未知和策略禁止分别编码；相互作用API失败必须是unknown而非“没有相互作用”。

验收：同药不同显示名能对齐；培美曲塞挂卡铂回执仍失败；盐名/途径未知不被自动认可；不同国家/产品版本有显式差异；API失败不产生安全放行结论。

## 6. 独立审计也有证据落盘缺口与指标边界

额外代码级发现：node_evidence_audit创建ReceiptStore(scope='auditor/read-only')，但validate_receipt要求scope以receipt_run_id+'/'开头；该scope下新建回执会校验失败（已做内存诊断验证）。该node返回值也不合并新增审计回执。已有上游回执仍可读；这不是本次所有缺引文的唯一原因，但审计自行补查的证据链不完整。

修复：审计使用当前run下独立auditor scope，保留只读上游权限但允许追加自己的执行回执，完整写回state；不覆盖治疗SA的结论或原回执。审计分三层：Python验证出处/结构/版本/范围；独立审计SA判断支持性与患者适用性；最终规则检查针对结构化拟议action，区分历史、否定、条件，结果绑定最终report hash。

EGR/SCR的分子分母应由Python从逐claim结构化审计结果统一计算，审计模型提供判断而不是自由填一个总分。真实患者事实、外部治疗主张、未使用/弃用来源分开；预先规定partial/unknown处理，不能临时调阈值过关。Gate2/3未执行记not_run/null，并允许研究存档；不能把归档或语法通过宣传为临床通过。

验收：审计新增回执合法落盘；审计仍可否决治疗意见；否定句/历史药物不误报推荐；每份落盘报告有同hash最终检查记录；未执行不会写pass。

## 7. 缺失患者信息有时是真缺失，不能靠RAG修好

建立原始事实账本，保留引句、日期、单位、时间属性和冲突；程序核对原文定位及明显遗漏，SA判断临床含义。分别记录资料未提供、只有历史值、来源冲突、变量不适用于当前决策。缺预后模型变量不等于所有治疗域均不可讨论；涉及剂量/资格而缺必要信息时，给出明确条件和补采责任，不补造数值。

验收：历史血象不被当当前给药资格；原文存在绝对值时不能声称完全缺失；百分比不冒充绝对计数；评分变量不足不编造分数；同一缺项不能由宽正则传播为所有模块的泛化警告。

## 实施顺序与收益判定

| 顺序 | 交付 | 主要方法 | 通过标准 |
|---|---|---|---|
| P0-A | 小信封、回执目录、短handle、章节读取、成功回执复用 | ACI/运行时/缓存 | 成功正文在首次与修订时均可发现并读取；无伪回执 |
| P0-B | claim绑定反馈、引用生命周期、审计scope/落盘、最终hash检查 | 程序化契约与状态机 | 删除不复活，漏绑定可定位；所有审计对应同版报告 |
| P1 | 药品身份/地区/章节规范、本地标签/协议 | schema、工具与资源 | 真错药不漏，显示名误报消除；不可得真实披露 |
| P1 | 问题级取证与支持矩阵、追读修复 | Fat Skill＋独立语义审计 | 读到适用正文，不能拿首页/摘要/错表列充数 |
| P2 | 结构化事实与action规则、医生盲评及检索gold | 程序＋临床评估 | 无漏用关键患者事实，无不受支持给药结论；可复现比较 |

先修工程交接再比较模型；固定SA/主席模型、输入、证据快照和预算，分别运行旧/新契约。离线回放验证结构性修复，Case16+另一病种真实病例验证完整链路，医生对方案/条件/监测/适用性独立打分。工程验收、检索验收、临床支持性验收和医生认可分别报告。

不是所有问题都该用硬门：篡改/越权/来源错绑由程序拒绝；普通信息/证据不足先定向修订或带明确限制交主席；具体临床语义由SA/独立审计和医生判断。仅增加“认真检查”的prompt不能解决上述交接与回灌问题；仅增加规则也无法证明指南语义支持。

后续实施：[Evidence reliability版本、源码diff和实际验证](../evidence_reliability_v1/README.md)，工程rc1.engineering.7.1。原诊断保留为实施前记录，实际完成项与残余问题以新实施记录为准。
