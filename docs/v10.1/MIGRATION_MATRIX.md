# V10.1 多专科功能迁移矩阵

医院交付要求以本次用户明确的七个 SA 和 MDT 主席为准。医生 2026 年 11 月 2 日的 REQ-01/02 是另一个明确的临床验收来源。V9 的预后、试验、PDF 和药学等能力按下表保留或分期接入。阶段分组、接口和调用预算是本轮工程设计，医生评价尚未开展。[医生原始需求](../v9/requirements/20261102_clinical_actionability.md)

## 历史执行依据

V9 注册了五个基础或局部临床专科、独立药学和证据审阅。运行时分诊决定启用哪些临床专科。第一阶段收到原始 `patient_input`，第二阶段收到原文及有效上游评估，失败的上游意见以缺席状态传递。`systemic_contract_v2` 选择内科 V2；`pharmacy_review_v1` 才启用独立药学路径，同时启用内科 V2。证据审核有整体、逐主张和返修审查等不同路径。V10.1 常规运行独立调度全部指定角色，各科在缺资料时交付有范围的意见。[V9 注册及运行配置](../../core/sa_configs.py) · [V9 调度与报告实现](../../core/v9_orchestrator_graph.py) · [分诊规则](../../skills_orchestrator/triage_skill/scripts/triage_resolver.py)

本地核对存量索引指向的六份 V9 JSON，均有影像、内科、分子、神外、放疗、系统治疗、预后、MDT、随访和引文字段。其中两份带 `systemic_assessment`、`pharmacy_assessment` 和 `cns_exposure_assessment` 字段。字段存在仅说明可承载内容。可读 V10.0 研究稿沿用十个 `ReportSection`，`ActionDraft` 表达治疗和参数，没有六个临床专科的独立执行产物。验证到的时点、匹配性和药学缺陷见存量报告离线核验。[V10.0 报告结构](../../mdt_v10/models.py) · [历史对照及本地索引](../v10/PILOT_EVALUATION.md) · [原始需求离线核验](../v10/CLINICAL_CAPABILITY_OFFLINE_REVIEW.md)

## 临床能力

| 原有能力 | 临床价值 | V10.0 现状 | V10.1 迁移方式 | 是否保留 |
| --- | --- | --- | --- | --- |
| **Imaging** · `ImagingOutput` 的部位、最大径、活动病灶数、占位、水肿、中线、脑积水、出血及功能区 | 提供局部处置和紧迫度所需的原始观察 | `intracranial_imaging` 和患者事实可承载，主席单独提取 | Imaging 独立记录明确量值、单位和 P；未提供、明确阴性和不能判读分开；有来源才作定性解释 | 保留 |
| **Imaging / REQ-01** · 有日期的纵向比较、比较对象及治疗后改变鉴别 | 区分同次不同病灶、术后/照射区改变及动态演变 | 已有比较影像和 P 溯源；离线核验仍见时间和跨干预比较误读 | 同条保存观察日、对照日期/对象、区室和状态；保留报告写明的变化，也保留未知比较日；把复发、正式疗效和手术意见分开 | 保留，医生验收 |
| **Imaging / Radiation** · 文本不明时读取实际 PDF 页、表头脚注或原图 | 解决 OCR、病例文本和剂量表的歧义 | 本地指南以锁定 Markdown 段落为主；未接入 V9 的图像工作流 | 授权文件先由本地窄适配器读页并登记页码/窗口。仅在附件存在、模态支持和来源可复核时解释图像。历史片未提供时优先调取 | 阅读能力保留，原图输入另做 synthetic 能力验证 |
| **Primary Oncology** · 癌种/组织学、区室状态、疗程、线次、依从性、毒性、既往及当前用药 | 给出继续、调整、暂缓或换线的患者依据 | `patient_course`/`systemic_therapy` 可写；实际在用状态和颅外范围仍有错写 | 记录系统治疗事件与组件、实际给药日期及停药依据。按区室解释反应与正式评效；末次给药与永久停药分开。记录患者偏好与可及性 | 保留 |
| **Primary Oncology / REQ-02** · 匹配研究的获益时长与本人经过对照 | 为当次继续/换线提供可解释参照 | 有 P/E 容器；存在已取到总体 PFS 而完整稿未使用的实例 | 用 P 绑定暴露、反应与进展；用实际结果 E 绑定人群、统计量及终点。保留日期粒度、同期局部治疗、CI（如有）和可比性。无匹配数值时留下检索缺口及可讨论路径 | 保留，医生验收 |
| **Primary Oncology** · 方案级比较、完整组件、选择条件、随访及停/换线触发 | 支撑药学逐项核对和主席时序 | 有 `ActionDraft`，组合多在描述中，缺专科交接 | 通过 `ActionDraft` 和本次候选组件交接；明确适用前提、备选/排除原因、毒性和复评触发。历史剂量留在历史字段 | 保留 |
| **Primary Oncology / Pharmacy** · CNS 人群与临床终点，分开说明 PK、CSF 暴露及病历个人反应 | 减少稳定脑转移外推到活动脑转移/脑膜，避免用穿透推疗效 | 共享检索已有 PubMed，但覆盖和使用量不一；无独立 CNS 评估产物 | 内科读实际疗效结果，分脑实质、脑膜及脊髓/硬膜区室，保留活动性、症状、既往局部治疗和途径。药学单独复核暴露和途径，旧 CNS 表只用来定位来源 | 保留 |
| **Molecular Pathology** · `MolecularOutput` 变异、样本/方法/日期、补检、靶向和耐药线索 | 保护真实分子状态与患者匹配，支持取材和再分型 | Prepare/合成可表达，OncoKB 受狭窄枚举和蛋白变化端点限制 | Molecular 独立从 P 提取明确阳性、阴性、未知或待检；按实际癌种和变异类型取证；原文确证、临床耐药与推测机制分开 | 保留 |
| **Molecular Pathology** · 变异-药物-癌种/线次、等级、地区批准、相关试验 | 说明直接匹配、外推、检测条件与研究可及性 | 可引指南/PubMed/标签/OncoKB；无专科试验检索 | 核查 OncoKB 真实返回范围；标签同时检查产品和途径。必要时按 NCT 读入排和发布状态，药学复核执行；实际资格由研究团队确认 | 保留，试验适配器分期 |
| **Neurosurgery** · `NeurosurgeryOutput` 切除/减压/活检/非手术、目标及紧迫度 | 评估急需专科处置与合适的局部方案 | 可表达手术和 `urgent`；无独立神外意见 | 结合原文、影像及基础专科意见。比较当下风险、可切除性/部位、组织获取、预期目标和替代路径。区分紧急评估与立即干预 | 保留 |
| **Neurosurgery** · 功能、麻醉 ASA、出血、抗凝/抗血小板及操作前后窗口 | 确认实施风险和哪些资料改变处置 | 可写条件；围操作期工具未接入 | 神外识别操作及风险，药学核查来源和药品。证据和患者前提齐备才给具体参数；ASA 或当前凝血/用药不明时保留缺口 | 保留 |
| **Radiation** · `RadiationOutput` 技术、目标、历史照射、剂量及分割、再照射/认知/坏死风险 | 决定适用技术，避免将历史照射和候选剂量混用 | `local_therapy`/`ActionDraft.parameters` 可写，常见限制为来源或病例前提不足 | 独立报告历史路径与本次选择。参数同列总剂量、单次量、分次数、靶区、适用条件与 E 定位；核对表头、脚注及既往剂量限制。风险可定性表达，数值须有模型和完整输入 | 保留 |
| **Oncology Pharmacy** · `pharmacy_assessment` 的实际用药对账、毒性、CBC/肝肾功能、患者偏好和可及性 | 区分患者状态、历史事件及给药资格 | 有 `supportive_perioperative` 和部分标签，没有针对候选的独立审查 | 接收原始 P、候选组件和局部时序。给药规则 E 与患者实值 P 分列。带日期和单位，保留未知，区别百分比与绝对值及各类肾功能指标 | 保留 |
| **Oncology Pharmacy** · 审查联合组件、输注/途径、支持用药、相互作用、围操作期、监测及暂停恢复 | 让候选方案有实际执行前提和退出条件 | 一般 openFDA 标签段落，可记局限；无独立药学及专用 DDI/围操作期工具 | 先核对身份/途径/制剂，再按需读取真实章节、相互作用和操作来源。药学建议带证据交主席，无方案时仍核对现用药。风险和监测写清前提、频率依据及触发条件 | 保留，旧 RxNav DDI 端点退出 |
| **Evidence Auditor** · 原文支持、证据等级/适用性、遗漏与临床安全审查 | 识别内容错误和超出适用范围的建议 | 有独立 Reviewer；存量配对同时发现纠错、错报、残留和新增问题 | 作为单独的审核角色运行。读取所审核稿、完整重要 P/E，逐项定位高影响问题；原始 findings、修订和重审各存。本身不决定治疗 | 保留 |
| **MDT Orchestrator** · 专科整合、优先级、多方案/排除原因、意见差异、局部和系统时序 | 给医生一份可开展讨论和执行核查的决策稿 | 有 `mdt_decision`，由单一 Synthesize 形成，无独立专科交接 | 独立接收六科意见和原始 P/E，基于来源纠正上游意见，说明差异的临床条件。报告保留首选、备选、执行前提和有条件分支，方案数由证据决定 | 保留 |
| **MDT 主席 / REQ-01** · 具体补充任务、负责人、前后分支、随访触发 | 让医生知道先调取什么及如何改变下一步 | 现有 `DecisionGap` 可表达，部分报告仍把已有事实升级为待确认或泛化缺口 | 各科先写有来源的结论及最小缺口，主席合并重复。标清已知、调取或补做、时点、责任人和前后分支。外证由专业组补证，患者检查由对应临床方调取 | 保留，医生验收 |
| **MDT 主席** · 疾病特异预后、体能及治疗意图，RANO-BM/相应随访与复评 | 支持风险沟通和后续评效 | 可描述相关因素；十章结构无独立预后字段或 GPA 工具 | `mdt_decision` 记录有根据的治疗意图及定性预后，`followup_testing` 记录合适的复评。定量 DS-GPA 作为条件能力，适用癌种、齐备 P、算法版本和证据经过核对后才接入 | 定性保留，定量分期 |

## 工程机制与临床承接

| 原有能力 | 临床价值 | V10.0 现状 | V10.1 迁移方式 | 是否保留 |
| --- | --- | --- | --- | --- |
| 分诊规则决定是否运行局部/分子等专科 | 有限资源下分配职责 | 单一合成，没有专科调度 | 固定独立阶段。明确不适用由科室说明，缺输入由运行记录和专业意见各自说明 | 保留临床适用性判断，移除跳过医院指定角色的旧路由 |
| KDP 投票、置信度、冲突评分、辩论仲裁及固定 A/B/C | 原意是显示分歧及备选 | 已将实质分歧交给合成与独立审阅 | 保留意见差异的理由、条件及备选。由主席解释来源与时序。输出可为 0/1/N 项 | 仅保留临床解释 |
| 逐 claim 身份、复杂回执、跨版本任务绑定、checkpoint、多轮返源 | 原意是追字段与审核返修 | 同次 P/E、稿件 hash 及一次修订 | 引用直接指向原始 P/E，运行记录保存角色输出和稿件。审核意见只交主席一次整体修订 | 仅保留来源和一次报告级修订 |
| 多级 Gate、EGR/SCR/阈值、旧证据等级汇总 | 原意是识别不安全方案 | 默认受限稿机制，逐项 findings | 使用同一安全出口。所读出处、语义支持、适用性和材料是否完整分别记录，医生离线评阅 | 保留安全审阅，移除评分和多级路由 |

## 科室原始依据

| 角色 | Skill、实际注册和工具入口 | 主要旧交接字段 |
| --- | --- | --- |
| Imaging | [Skill](../../skills_sa/imaging_sa/SKILL.md)；文件/PDF 能力及注册后注入的指南目录、检索、原页阅读 | `ImagingOutput` → `imaging_assessment`，并行给局部两科 |
| Primary Oncology | [V1](../../skills_sa/primary_oncology_sa/SKILL.md) · [V2](../../skills_sa/primary_oncology_sa/v2/SKILL.md)；指南、PubMed、OncoKB、标签、试验和 CNS DB | `PrimaryOncologyOutput`/`V2` → `primary_tumor_assessment`、系统治疗及后续药学选项 |
| Molecular Pathology | [Skill](../../skills_sa/molecular_pathology_sa/SKILL.md)；指南、OncoKB、标签、PubMed、试验、药名规范 | `MolecularOutput` → `molecular_profile`，向主席/药学提供分子及候选边界 |
| Neurosurgery | [Skill](../../skills_sa/neurosurgery_sa/SKILL.md)；指南、围操作期、相互作用 | `NeurosurgeryOutput` → `surgical_assessment`；操作与紧迫度供后续药学和主席使用 |
| Radiation | [Skill](../../skills_sa/radiation_sa/SKILL.md)；指南、原页及 PubMed 搜索 | `RadiationOutput` → `radiation_plan`，局部候选和历史照射信息 |
| Oncology Pharmacy | [Skill](../../skills_sa/oncology_pharmacy_sa/SKILL.md)；指南、药名、标签、PubMed、CNS DB、相互作用及围操作期 | `OncologyPharmacyOutput` → `pharmacy_assessment`，核对实际用药及当前候选 |
| Evidence Auditor | [Skill](../../skills_sa/evidence_auditor_sa/SKILL.md)；旧注册有指南，实际直接结构化审核看对应请求上下文 | `AuditorOutput`/`ClinicalAuditorOutput`；原文支持、适用性、安全 findings |
| MDT Orchestrator | [Skill](../../skills/universal_bm_mdt_skill/SKILL.md)；读专科结论、候选方案、引用和预后上下文 | `MDTFinalReport` 及历史扩展；综合/分歧、优先级和条件、随访 |

[实际工具挂接](../../core/sa_configs.py) · [旧专科输出 Schema](../../schemas/v6_expert_schemas.py) · [V10.1 实施契约](../../TTBM_V10_1_MULTI_SPECIALIST_CONTRACT.md) · [三版本评测与验收](EVALUATION.md)
