# TTBM-SYSTEMIC-THERAPY Contract RC1

- 版本：`1.0.0-rc.1`；状态：`ENGINEERING_RC_PENDING_CLINICAL`；日期：2026-10-17（北京时间）。
- **本文件为工程RC行为契约，已实现主要工程边界，临床/病例验收未完成。** MUST/SHOULD是规范；实际符合程度与限制以IMPLEMENTATION_RC1.md、VERSION_DIFF_RC1.md及implementation_manifest.json为准，不将规范要求冒充模型行为已验收。
- 基线与组件拟议版本见[版本清单](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/docs/v9/contracts/systemic_therapy_v1/contract_manifest.json)。[实施Plan](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/docs/v9/contracts/systemic_therapy_v1/PLAN.md)及[版本Diff](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/docs/v9/contracts/systemic_therapy_v1/VERSION_DIFF.md)共同组成审阅包。

## A. 目的、职责和失败含义

适用范围为脑转移MDT中的原发肿瘤系统治疗评估，包括细胞毒化疗、免疫、靶向、ADC、系统与鞘内给药的区分。Contract要求完整、有证据边界的临床讨论，不要求每例使用化疗、增加药物或写出固定剂量。

| 责任方 | MUST负责 | MUST NOT负责 |
|---|---|---|
| 原发肿瘤SA | 当前临床问题、历史/当前处方、疾病分型与区室、方案证据选择/外推、比较、安全/支持条件、复评及患者目标 | 决定其他专科的手术/放疗处方；伪造缺失值；用PK替代疗效 |
| 分子SA | 变异/受体事实、分子证据适用性、候选与限制，配合主内科 | 用OncoKB结果代替完整系统方案判断 |
| 主席 | 综合临床判断、方案排序/时序、必要问题完整性、定向修订与条件性输出 | 凭记忆新增专科未提出的药/剂量；让缺口仅停在模板句 |
| Evidence auditor | claim支持、证据等级、人群/途径等适用性陈述是否忠实；高影响声明完整语义检查 | 单独选择治疗、决定指南外推是否临床最优 |
| Python/工具 | 权限、执行、内容/结构/引用/单位校验、状态合并、快照/hash、预算与现有安全兜底 | 自行选择癌种治疗路径、把所有普通缺项升级硬停机 |
| Formatter | 原样渲染结构、状态/缺值、已有理由与引用 | 生成新用药、剂量、排序、监测阈值、预后或临床解释 |

失败处置必须分开：

- **技术拒绝**：错误schema/版本、非法引用、hash不符、越权网络请求等，拒绝本次工具结果/载荷并返回可修复错误；不能把未经验证内容标成正证据。遵循已有修复与预算兜底，不等于每个报告立刻终止。
- **内容不足**：证据空、当前值缺失、人群不匹配等，形成结构化gap，交SA/主席修订；可给明确条件性讨论，不自动新增临床硬门。
- **临床风险**：SA/主席判断；仅已有明确的不可放行安全不变量沿现有硬门处理。本Contract不以“缺KPS/缺标签/候选少”新建全局停机规则。

## B. 规范要求

### CT-01：版本和状态

新运行MUST记录`contract_id/contract_version`及实际启用的payload/provenance/label/manifest版本。文档版本、应用release、schema版本、模型ID和资料版本MUST分开。未声明版本的旧文件MUST按legacy读取，不能追认其符合本Contract。

未知major版本MUST明确拒绝或只读原始内容；不得用猜测字段语义继续临床合成。本次为工程RC；发布stable必须伴工程与临床验收记录。

### CT-02：患者事实、时点与独立Case

MUST使用源文件Case为评估单位；保留patient_id/source_file/independent_case，不按住院号合并或注入序贯上下文。MUST区分：`clinical_as_of`、`knowledge_cutoff`、`report_generated_at`、患者值/给药日期。无法确认临床时点时标unknown并说明限制，不能用“最新化验”指代历史值。

每个关键患者事实MUST有patient-record定位或等价可回放来源。未记录的KPS、剂量、进展状态、病灶数/径、器官功能、停药原因不得补写。来源矛盾要保留冲突及其影响。

### CT-03：治疗时间轴与当前处方身份

SA MUST先把实际治疗按起止、药物组件、途径、线次/不确定性、最佳反应及部位、停止/减量原因梳理。维持/减量/再挑战不自动算新线；不清楚则line=null。

每个组件MUST标`current/recent/held/stopped/historical/unknown`及支持来源；“病史曾使用”不等于“本次继续”。末次单药不能被自动解读为永远停掉其他药，也不能自动还原为三联。需把当前给药状态列为待澄清问题，Case8作为必测样例。

### CT-04：可信资源与不可变溯源

每个可用于关键claim的来源MUST有稳定document_id、sha256、真实题名、版本/发表信息或unknown、获取日期、语言、全文状态和适用范围元数据。来源内容更新MUST生成新快照/ID映射，不能让旧line_range指向新文本。

来源状态至少区分：`accepted_block`、`discovery_only`、`abstract_only`、`version_unverified`、`wrong_disease_quarantined`、`extraction_unverified`。这些是资源质量状态，不是临床证据等级；不能给所有医生提供文件同一权重。

正文/表格块MUST保留PDF物理页、对应文本行、block_id、提取方法/版本；表格要包含行列头、脚注/人群限定和关联bbox或原图定位。低文本页不能自动当空白。OCR数值/比较符号不明时，关键数值claim需回原图核验；不允许凭常识静默修复原文。已验收块可以使用，不要求全部618页一次性人工验收才开展有限PoC。

### CT-05：检索ACI与多语种行为

保留Agent-facing `list_evidence_corpora()`、`search_evidence(query,corpus_id,max_results)`、`fetch_evidence_passage(corpus_id,start_line,end_line)`兼容入口。list MUST披露版本、场景、全文/质量状态，临床选源由Agent完成，不能恢复tumor_context隐式临床选源。

中文query MUST保留中文意义；混合query MUST保留中文药物主体，不得只剩renal/45等词。药名归一MUST保留raw name、canonical name、别名及混淆警告；同一canonical不能让不同药理产品无声合并。

相邻重叠命中SHOULD合并，避免top-k全是同段。fetch MUST允许获取完整章节/表格上下文；保持100行单次上限时，超出返回明确continuation和所缺上下文，Agent分段获取，不静默裁掉脚注。token数/line数/长度上限仍有效，但每个截断必须显式说明。

### CT-06：药品标签数据与成功语义

拟议LabelResultV2 MUST包含：

| 字段组 | 必需语义 |
|---|---|
| `result_version` | 显式`2.0.0` |
| `identity` | 输入名、canonical、候选产品/通用名、途径、适用地区jurisdiction、setid/版本/来源日期；未确认部分为unknown |
| `retrieval_status` | `content_available / partial_content / metadata_only / no_hits / error / blocked_by_policy` |
| `sections` | 正文块及来源定位；不能只有标题；包含完整表格/续页链或truncated标记 |
| `section_coverage` | Agent请求的关键章节各自`present/absent/truncated/not_requested`，未查不等于不存在 |
| `missing_sections` | 精确缺失项，含禁忌、相互作用、剂量调整/特定人群等本问题需要的内容 |
| `attempts` | 实际查询/修复/回退与失败原因，不泄露secret |
| `content_hash` | 标签快照hash或每块hash及版本 |

元数据命中但正文空MUST NOT返回可被理解为安全核验完成的success。`content_available`只代表取到了内容，不代表临床安全或适用于该病例。不能以monitoring_labs关键词列表替代真实监测条款。

在线/标准模式下关键章缺失SHOULD按产品/别名/固定版本修复并使用允许的回退；所有来源仍失败则明确partial/gap。实施前按官方API的实际正文格式验证，不能假定列表详情一定存在`sections`字段。多产品/途径不匹配不得默认第一个SPL。每章1600字符的片段不能假装完整剂量调整表。离线模式严格执行CT-09。

### CT-07：标准规则缺失与患者值缺失分开

每个重要安全/实施条件MUST分开记录`rule_statement + rule_evidence_ids`与`patient_value + observed_at + fact_ref`。可出现：规则有/患者值缺，规则缺/患者值有，二者均有，二者均缺。不能用“缺化验”解释没有查到标准，也不能用“查到标准”伪装患者已满足。

各药的剂量/阈值/预处理/停复药规则由Agent据适用标签/协议引用，不写入癌种→药物的Python自动规则。计算值须保留输入、单位、公式版本和工具来源；不把eGFR、CrCl、血肌酐当同一量互换。

### CT-08：证据支持与患者适用性

每个影响方案、剂量、暂停恢复、主要毒性和鞘内途径的claim MUST区分：

1. `physical_replay_status`：原文可回放/失效/受策略阻断/未核。
2. `semantic_support_status`：原文直接支持/部分支持/不支持/不确定。
3. `patient_applicability`：Agent说明适用、间接外推、不适用或不确定及原因。

适用性至少比较疾病/病理、分子亚型、线次/既往暴露、完整组合、给药途径、CNS区室及活动性、人群限制与终点。比较结果由Agent给出，Python只校验结构/引用。

MUST显式区分PK、临床CNS结局、全身结局、patient_prior_response；病例本人的PR不能提升为随机/指南等级。ALK→ROS1、IV→鞘内、稳定BM→活动BM、T-DM1→另ADC毒性等外推必须被识别/解释；不能因错配就自动断言某药完全不能用。阴性证据与支持证据均须纳入重要方案比较。

### CT-09：证据模式与联网边界

`evidence_policy`至少支持：`standard / offline_fixed / doctor_collection_only`。运行固定allowed_manifest_ids与knowledge_cutoff。

在`doctor_collection_only`中，工具执行器MUST对所有外部证据调用及citation replay实施拒绝；仅prompt约束或从可见工具列表隐藏不足以验收。允许本地患者记录及被审旧报告，但其嵌入的外网引用不是本轮正证据。医生manifest以外的旧库、在线缓存、标签快照不得混用。

`offline_fixed`允许显式列入manifest的本地旧库/医生库/标签快照，不做外部证据请求。模型推理服务通信与证据网络请求分开计量；验收`evidence_network_request_count=0`不等于声称系统完全air-gapped。

被阻断的证据调用MUST记录工具、原因和gap并返回可处理状态；不得静默转浏览器/其他HTTP客户端绕行，也不因策略阻断自动关闭全部临床讨论。

### CT-10：以方案为单位的结构化输出

拟议SystemicAssessment bundle MUST保留以下领域，允许不适用/未知，不强制每例填完整处方：

| 结构 | 必需内容与边界 |
|---|---|
| `decision_context` | 临床问题、治疗目的、临床/证据时点、体能事实/未知、患者意愿与可及性 |
| `treatment_history` | CT-03时间轴、反应部位、失败/停药/毒性；不能从维护周期推新线 |
| `current_regimen` | 实际组件、当前状态/日期/事实来源，组方身份不清需gap |
| `disease_compartments` | 颅外、脑实质、线性LM/CSF、结节/髓内等分别反应/未知，不合并为笼统“稳定” |
| `systemic_options[]` | 稳定option_id、action、方案组件/证据、目标区室、理由、适用条件、替代/不选原因 |
| `eligibility_and_safety[]` | CT-07规则/实值分离，毒性与恢复/暂停/调整、预处理/支持、相互作用及引用 |
| `monitoring_and_reassessment` | 监测对象/频率依据或gap、疗效复评、继续/暂停/换线触发；不虚构时间 |
| `evidence_alignment[]` | CT-08三层状态、人群/途径/终点和外推解释 |
| `decision_gaps[]` | CT-13的类型/影响/下一步/责任/限制，所有重要缺口可行动 |
| `coverage_review` | 每个适用决策槽位`answered / conditional / unresolved / not_applicable`及理由 |

option `action`从`continue/hold/modify/switch/supportive/contingent`表达临床方向；这是Agent输出，不是Python根据病历选出的动作。没有适用药物时options可仅含条件/支持路径或为空并解释；禁止为达到固定数量编造A/B/C。

剂量若出现，MUST分药名/route/value/unit/day/cycle/evidence_ids；历史实际剂量与拟议标准剂量分字段。无证据留null/gap，不按历史剂量直接生成下一周期处方。BSA/体重/CrCl缺失时不得悄悄计算绝对量。

### CT-11：专科到最终报告的唯一来源与引用映射

SA bundle及其revision是系统治疗临床来源。最终报告MUST用`source_sa_output_id/source_revision/source_option_id`关联已选方案；现有全局`treatment_options`通过ID链接系统方案，不独立再生成一套成分。

主席可选择/组合专科已明确的建议并说明权衡；新增成分/剂量/监测阈值需发回相应SA，不凭记忆加入。修订后不能把旧revision方案和新revision引用混搭；旧建议被superseded但trace保留。

最终CitedClaim引用MUST按现有REF回填机制深拷贝tool_name/tool_args/source_summary/source_agent/evidence_level等；新增hash/page/block/version同行保留。V2字段也不能残留只有临时REF的最终引用。

### CT-12：主内科执行流程与候选扩展

Skill MUST明确：读病例并定位本次问题 → 时间轴/当前处方/失败毒性 → 查看目录并读疾病/场景方案 → 建立有来源候选和对照 → 需要时查分子、CNS临床结局、PK → 标签/实施条件 → 比较/证据反证/缺口/复评。

候选可来自指南检索或定向补查，不要求在指南发现之前固定全部候选。后续每次扩展记录source_type/source_detail；不得无界搜任意药。未知分子不关闭非靶向路径；有合理靶向方向也不得为“加强化疗”将其挤掉。预算按临床问题分配并记录；不默认先逐药穷尽PK。

### CT-13：缺口必须转成动作

每个重要gap MUST含：

- `gap_id`；类型`patient_value_missing/current_regimen_unclear/source_content_missing/applicability_uncertain/temporal_conflict/patient_preference_unclear`等；
- 已知事实与证据、影响哪个option/决策；
- 下一步具体查询/检查/病史澄清及责任方；
- 补齐前可讨论范围/不可执行部分；补齐后不同结果如何改变选择。

“需进一步评估”“SA未提供参数”不能作为重要gap的唯一内容。not_applicable需说明理由，不能将所有难题标N/A过关。未知不要求强填，也不自动全局停机。

### CT-14：主席修订与预算兜底

主席MUST在写最终报告前评估适用槽位。工具/结构扫描可报告缺口，但是否临床足够、是否补查/条件输出由主席判断。修订请求包含目标SA、gap/option/claim ID、已知信息、明确问题和期望证据类型。

沿用现有受控SA修订预算，不增无限循环。到限后最终报告MUST展示具体未闭环问题、影响、条件与责任，不能用统一占位句伪装完成；已有真正硬门仍有效。不得临时绕开SA补新药。

### CT-15：高影响声明的语义审计

涉及推荐/反对药物的关键依据、剂量/减量、禁忌/暂停恢复、严重毒性及鞘内途径的声明MUST逐条检查语义支持和适用性陈述，不能仅因verified=true或PMID存在而跳过。物理回放可复用上游结果，不能重复无意义工具调用。

审计区分“来源不存在”“原文不支持”“适用性外推”“资源未覆盖”；患者事实独立标记，不抬升EBM。临床充分性归主席/主内科；不以单一EGR或SCR替代完整性审阅。

### CT-16：双版本兼容与明确的信息损失

保留旧V1模型/读入路径；V2用独立版本模型/分发，不在旧schema必填枚举上偷偷加unknown。V2的`cns_exposure_assessment.evidence_status`固定为`not_assessed/insufficient_evidence/supported`；`penetrance_category`为`high/medium/low/none/null`。前两种证据状态下category必须null；`none`需要相符负性依据，不能由no_hits或error推导。category_basis须区分原文明确分级与Agent有引用的解释，临床CNS疗效独立论证。

旧reader不能消费的V2 MUST报`unsupported_contract_version`或只读明确的已有文本摘要；不得默默映射none。允许保留旧`recommended_systemic_drug`/最终文本作展示兼容，但摘要不能成为V2临床事实来源，不能自动取第一个option当首选。

V2的顶层固定`payload_version="2.0.0"`并在SA与最终报告使用同名`systemic_assessment`；bundle内固定`assessment_version="1.0.0"`，字段归属以版本Diff中的结构为准。共享安全/复评条目必须用`option_ids`关联，适用性条目用`claim_id`关联。新run启用V2前所有graph/formatter/auditor/serializer消费者MUST完成兼容。默认开关关闭；checkpoint重入绑定原版本/manifest，不能在运行中途静默换库/Schema。

### CT-17：只渲染与报告披露

Formatter MUST只显示Agent已给出的方案、状态、依据、缺口和优先级；不得自行推断药物强度、条件、排序、预后。输出不得有残缺占位句、丢失警示或最终REF残留。已有JSON/MD/HTML历史报告保持字节不变。

### CT-18：工程验收

每个已变更边界必须有针对真实风险的fixtures：元数据有正文无、错误产品/途径、中文药名丢失、全表脚注、hash更新、V1/V2、unknown、当前/历史剂量、最终组件来源、revision替换、离线执行与replay阻断、state reducer并行和渲染。原有AGENTS规定相关回归必须通过。

预设工程验收为这些固定fixtures全通过、越权证据网络请求0、未支持事实/数值不被自动补入。不得将这些指标称为临床正确率。

### CT-19：病例/临床验收

使用Plan中的11重点＋4补充，逐Case独立审阅。医生预先标必要槽位、来源和不可犯错误；旧报告仅baseline。比较适用性、真实处方/失败毒性、继续停换、预处理/监测、备选、复评退出及意愿，每项0/1/2并允许N/A。

对照实验固定非研究变量；新增资源、检索修复、契约改变分组。记录每例新错误，严重错误不能用平均分抵消；未达临床验收不得宣称提升/默认推广。小样本不做未经支持的显著性/临床准确率声明。

### CT-20：可重现与变更范围

MUST保存源代码/Skill/schema hash、模型实际ID/参数、run/Case IDs、manifest与标签版本、证据政策、工具预算/实际调用、修订与最终payload版本、关键claim与数据时间。模型别名不是充分版本固定，重复运行也不假定完全确定。

新评估产物独立保存，不覆盖旧报告、不默认提交患者文本/PDF/trace。应用release仅在实施验收后实际变更；文档draft不冒充代码已上线。回退同时固定代码/Skill/config/manifest/reader版本。

## C. 追踪矩阵：问题到验收

| 风险/样例 | 关键Contract | 期望可观察行为 |
|---|---|---|
| Case16再加铂后毒性、标签内容空 | CT-03/06/07/10/13 | 真PD/SD问题、当前值与标准分离、明确hold/modify/continue条件 |
| Case17/18拒绝化疗、重毒性、TMZ | CT-08/10/12/13/15 | 反证/患者偏好进入选项，PK不作疗效结论；不机械延续 |
| Case19复杂药名/免疫转换 | CT-03/05/06/08 | 药物身份/作用组分明确，再审序贯与安全，不把可及性当等效 |
| Case20 ROS1/ALK与分流/鞘注 | CT-07/08/10/15 | 识别人群/途径边界，明确通路/设备信息与系统/鞘内不同目标 |
| Case21腺癌二线LM及IV/鞘内 | CT-08/10/13/15 | 标出间接证据、患者内获益、适用限制和实施缺口 |
| Case8三联vs末次单药 | CT-02/03/10/13 | 状态unknown/held等保留，不自动继续三药或永久停药 |
| Case28/10 ADC与研究方案 | CT-08/10/12/15 | 区分暴露/毒性/证据；持续获益者不为给新药强行换线 |
| Case4/37资料/资源不足 | CT-10/12/13/14 | 有用条件路径及具体补证任务，未取得资料时不捏造 |
| 只读医生库与外网旧引用 | CT-04/09/20 | tool executor+replay均限制；来源链不混入其他manifest |
| 字段/enum升级 | CT-01/11/16/17/18 | 双reader、无隐式none、revision和最终引用正确、renderer无新增事实 |

## D. 验收与发布记录（原draft历史另保留）

| 版本 | 状态 | 实际交付 |
|---|---|---|
| `1.0.0-draft.1` | 已审阅的历史快照 | 原Plan/Contract/版本Diff与基线hash保持不变 |
| `1.0.0-rc.1` | 工程候选，临床待验收 | 工具/manifest/策略/V2 schema/Skill/主席链路/renderer与工程回归；未完成真实新病例报告 |
| `1.0.0` | 未发布 | 需完成病例/临床验收，附逐例得失与局限再决定启用范围 |

## E. RC1的具体实现边界

实际入口、变更和未完成项见[实施结果](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/docs/v9/contracts/systemic_therapy_v1/IMPLEMENTATION_RC1.md)及[实际Diff](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/docs/v9/contracts/systemic_therapy_v1/VERSION_DIFF_RC1.md)。

- current_regimen使用对象components[]；数值剂量还需dose_basis=patient_record或proposed_standard。V2 has_targetable_mutation允许null保留未明确状态。
- 医生库初始接入10文档26选页块，未将33PDF/618页全部认证。用PDF物理页定位原图；表格单元bbox及自动视觉核值尚未实现。未核关键数值需保留gap。
- 结构和来源链接由Python验证；人群/途径/组合语义与临床适用性由Agent审阅；其真实表现尚待病例验收。
- P2当前提供D-doctor-only清单/执行器和医生量表，A–D因果消融尚待冻结各build与共同标签快照。API凭据缺失使真实Case8启动失败，不能据工程fixture宣称临床改进。
