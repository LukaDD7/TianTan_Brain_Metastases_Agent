# 系统治疗/化疗能力改进：实施 Plan

- Contract：`TTBM-SYSTEMIC-THERAPY / 1.0.0-draft.1`
- 状态：`DRAFT_FOR_USER_REVIEW`，2026-10-17（北京时间）。**当前只交付Plan和Contract，未实施下述代码改动，未跑新MDT。**
- 基线：分支`v9-langgraph-refactor`；commit `1f2edc572f272ecdd51826dc3b59577f08080b4b`；AGENTS声明`v9.0.0-beta.3`。该声明不代表所有组件已有统一schema版本。
- [完整Contract](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/docs/v9/contracts/systemic_therapy_v1/CONTRACT.md) · [明确版本Diff](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/docs/v9/contracts/systemic_therapy_v1/VERSION_DIFF.md) · [基线文件hash与版本清单](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/docs/v9/contracts/systemic_therapy_v1/contract_manifest.json)

## 1. 计划要解决的问题

让原发肿瘤SA和MDT主席给出能供医生判断的系统治疗方案：为什么继续/暂缓/调整/换线、适用于哪个病情区室、既往失败和毒性怎样影响选择、缺什么资料、补齐后走哪条路径、如何监测和何时复评。范围包括细胞毒化疗、免疫、靶向及ADC的正确区分；不以“增加化疗药数量”衡量专业性。

保留Thin Harness, Fat Skills。Agent承担病例理解、文献选择/外推、方案比较和临床仲裁；Python承担工具执行、结构/溯源/单位/模式校验、状态合并和现有真正安全不变量。普通资料缺失进入修订或条件性讨论，不新增全局停机门。formatter不产生临床判断。

## 2. 错误的核心原因：已证实什么，仍需验证什么

| 根因ID | 核心原因与证据强度 | 如何传播到报告 | 直接改进 |
|---|---|---|---|
| RC-01 | **缺少以完整方案为对象的任务/输出契约。源码已确认。** 主内科主要输出单药字符串、自由reasoning；缺当前处方、方案组件、周期、失败原因、毒性恢复、支持治疗和退出条件的独立槽位 | 报告可以只有药名与“进一步评估”，但结构上仍成功 | 增加版本化方案bundle、决策槽位及有行动的gap；不强制无证据的数值 |
| RC-02 | **取证流程偏向变异与单药PK。顺序/预算已确认，预算挤压的逐例因果尚未量化。** 候选列表必须先有，而候选又允许来自尚未读的指南 | 围绕已用药/OncoKB循环，先读疾病方案及替代路径不充分 | 先明确临床问题/时间轴和疾病方案章节；候选可在取证后有来源地扩展；PK按问题调用 |
| RC-03 | **标签工具把元数据命中当内容成功。纯离线复现。** DailyMed详情失败仍success、safety_sections为空且不回退 | “查过标签”却没有剂量调整、监测或预处理依据 | 版本化标签结果、按章节覆盖和产品/途径核对；空内容修复/明确partial |
| RC-04 | **中文和表格召回不可靠。分词缺陷已复现，窗口限制源码确认。** 中文被丢；固定7行窗不能保证表头脚注同现；新库存在图像表 | 真实资源存在但查不到/只看到条件的一部分 | 中文/别名约束、重叠去重、章节/表格块fetch、OCR和关键数值验收 |
| RC-05 | **物理回放与临床适用性未充分分开。报告与审计Skill已确认。** verified可触发抽检/跳过；缺疾病/分子/线次/途径/终点对照 | ALK→ROS1、IV→鞘内、PK→疗效、患者PR→整个组合高等级证据等边界不清 | 三层证据状态＋结构化适用性；高影响claim全部语义核查，临床判断仍由Agent |
| RC-06 | **上游缺项没有稳定转成定向修订。流程约束已确认，非称系统完全无修订。** 主席不应凭空补药，已有修订预算但覆盖检查偏计数 | 上游漏了方案/安全问题，下游用占位句结束 | 主席先检查必需决策槽位，发回精确问题；保留有限预算和警示通路 |
| RC-07 | **输入真实缺失与取证失败混在一起。病例已确认。** 最新化验、当前暂停状态、意愿、分流/CSF情况可能缺失 | 历史值被当当前值，或“缺化验”变成不说明已知标准 | 分开patient_value_missing与rule_evidence_missing；记录日期、来源、影响和下一步 |

因果链为：任务粒度偏单药 → 方案取证和实施条件容易遗漏 → 输出结构不保留遗漏 → 主席难以发现/修复 → 报告有引用却未完成决策。标签和检索的可复现缺陷进一步放大问题。这是组合机制；不宣称已证明某一个函数是每例错误的唯一原因。

核查依据：[系统代码审计](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/workspace/sandbox/chemotherapy_audit_20261017/system_architecture_audit.md)、[离线复现证据](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/workspace/sandbox/chemotherapy_audit_20261017/system_findings_evidence.json)、[独立在线审计](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/workspace/sandbox/chemotherapy_audit_20261017/round1_online_audit.md)、[医生库离线审计](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/workspace/sandbox/chemotherapy_audit_20261017/round2_doctor_library_only.md)。

## 3. 明确版本策略

当前实现是**未声明本Contract的基线**，不伪称已实现v0.1。拟议版本如下，均尚未实现：

| 对象 | 当前 | 拟议 | 兼容说明 |
|---|---|---|---|
| 行为Contract | 无统一版本 | `1.0.0-draft.1` | 本次仅文档；审阅后先实现、验收，再标rc/stable |
| 系统治疗payload | 现有PrimaryOncologyOutput/MDTFinalReport | `2.0.0` | 需显式V2模型/reader；保留V1历史读取，不声称旧reader能读全部V2 |
| Evidence provenance | corpus/path/line/tier | `2.0.0` | 增加hash/PDF页/块/提取质量/版本；旧回放仍走V1适配器 |
| Label tool结果 | status与safety_sections | `2.0.0` | 内容状态与元数据状态分离；旧success不可直接解释为安全已核验 |
| 资源manifest | 现有catalog＋审计暂存manifest | `1.0.0` | 审计暂存不能冒称生产manifest；已核验块按稳定ID注册 |
| 应用release | AGENTS声明beta.3 | **本Plan不改应用版本** | 后续发布号由实际集成范围确定，不能文档先宣布beta.4已完成 |

尤其旧`cns_penetrance_level`枚举不能无痛容纳unknown；禁止把unknown/tool_error强行映射none。V2独立表达，V1不能无损读时返回明确不支持/仅历史兼容，不伪造兼容值。详见版本Diff。

## 4. 实施顺序、文件范围、依赖和验收

每一步作为可单独评审/回退的变更；完成依赖后再进下一步。以下是计划，尚未创建实现PR。

| 阶段 | 可实施改动与主要文件 | 依赖 | 交付/退出条件 | 对应Contract |
|---|---|---|---|---|
| P0-A 固定基线 | 固定代码/Skill/schema hash、病例文件、来源版本、模型实际ID、预算；建立15例问题清单和关键原文gold passages，旧报告只作baseline | 无 | 复现RC-03/04；确认病例独立、时间边界、old reports不覆盖；医生评价项与工程fixture分开 | CT-01/02/20 |
| P0-B 修标签 | `skills/molecular_evidence_tools/scripts/api_tools.py`；结果V2、产品/途径/修订日期、章节/完整表格内容、空内容回退、truncated标记 | P0-A | 元数据有/详情失败、章节缺、名称歧义、长表、全源失败、离线禁回退等fixture通过；不输出无支持的安全success | CT-06/07/09 |
| P0-C 接入可信资源和检索 | `corpus_catalog.py`、`search_evidence.py`、retrieval contracts；manifest适配/稳定块ID/页码hash、中文与别名、表格脚注、去重、模式权限 | P0-A；可与B独立实现 | 中文/混合主体不丢；已核原文top-k可回放；误入/摘要/未验收数值不作确定处方依据；所有离线网络调用被拒绝并记录 | CT-04/05/08/09 |
| P1-A Schema与时间轴 | `schemas/v6_expert_schemas.py`、graph里的最终schema、`core/v9_state.py`；V2 bundle和双版本reader、状态reducers/唯一来源 | P0-B/C结果契约明确 | V1历史报告可读，V2结构/空值/引用/组件跨层链接校验通过，unknown不降成none，未改旧文件 | CT-02/03/10/11/16 |
| P1-B 主内科Skill | `skills_sa/primary_oncology_sa/SKILL.md`；先问题/方案指南，再候选/对照/分子与CNS/标签；写失败修复、阴性证据、毒性与偏好；解除候选循环 | P1-A＋P0-B/C | 单SA重放能给continue/hold/modify/switch等条件路径；无靶点病例不被整段关闭；不强迫换药/报剂量 | CT-03/10/12/13 |
| P1-C 主席与审计闭环 | `skills/universal_bm_mdt_skill/SKILL.md`、`skills_sa/evidence_auditor_sa/SKILL.md`、`core/v9_orchestrator_graph.py` | P1-B | 必需槽位缺口→具体SA修订问题→新revision引用/方案替换→预算到限后的具体条件性输出；高影响claim全量语义检查 | CT-11/13/14/15 |
| P1-D 只渲染的新报告 | formatter＋最终JSON元数据 | P1-C | 仅展示已有结构；缺值/受限推荐清晰；无新药/剂量/分数/解释、无REF-X遗留，引用provenance保持 | CT-16/17 |
| P2 有对照评估 | 独立评估脚本/fixtures、11重点＋4补充、医生盲评表 | P1-D及相关单元回归 | 预注册组别/指标、逐例得失和新增错误；通过集成验收后才启用V2默认路径 | CT-18/19/20 |

P0-C先保留现有list/search/fetch签名；fetch可按稳定块的line-range扩展到完整表格，超100行要返回明确continuation，由Agent分段取，不静默截掉脚注。不恢复tumor_context自动替Agent选临床指南。暂不新增自动选药器、新专科Agent或模型训练。

## 5. 医生库接入与离线约束

- 原ZIP/PDF只读保留；33PDF/618页的“已提取”不等于全部内容已验收。基础manifest、OCR和审计资料在[资源暂存目录](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/workspace/references/doctor_brain_metastasis_20261007/README.md)。
- 对WHO II胶质瘤误入、仅摘要、版本未确认和OCR未核表格设不同质量状态；不把它们当成同一类无效资料。未核内容可作发现线索，不能支撑确定数值。
- 运行时`evidence_policy=doctor_collection_only`只允许固定医生manifest中的证据；外部工具及citation replay同样被tool executor阻断，不只隐藏工具名。模型推理调用与证据检索网络区分记录；“仅医生库”不声称整个系统零网络通信。
- 旧报告若引用不在白名单的在线证据，可保留为“被审对象”，不能作为本轮已验证证据。固定病例日期、证据截止日期、报告生成日期，记录每条来源时间适用性。
- 药品说明书/支持治疗资源不在医生库时，离线组明确缺口；不能偷偷用缓存外网结果填入。一般模式下可用已批准来源和固定版本标签，标清来源。

## 6. 验收设计：避免因果混淆

### 工程验收

以下是拟议合并条件，不是已达到的性能：版本分发/旧文件读取fixture全通过；标签空正文不假成功；中文主体保留；原始关键引用的hash/页码回放fixture全通过；offline证据网络请求0；renderer不新增事实。关键人群/途径/剂量错配fixture必须被识别并发给Agent处理，不让Python替临床选方案。

### 临床/Agent验收

重点11例：Set-2 16/17/18/19/20/21/28/37；Set-1 4/8/10。补充4例：Set-2 34/46；Set-1 3/9。Case10检验不强迫换药；Case4/37检验缺资料时仍有行动分支。相同住院号仍逐Case评估；统计解释考虑输入重叠，不把15个Case当作15个独立患者结局。

医生在生成新报告前确定每例必要槽位/禁止错误/可接受多路径，最好两人盲评，分歧保留。每项0/1/2：患者适用性、既往失败/当前处方识别、继续停换逻辑、毒性/预处理/监测、备选及不选理由、复评退出、患者意愿；不适用项不进入分母。临床接受标准由这张预注册量表确定，不在Plan中虚构一个“准确率提升20%”。任何新增严重错误先单独分析，不能被平均分掩盖。

### 对照组

**所有对照组固定模型实际版本/参数、病例/临床时点、证据截止、工具预算、网络策略和标签快照；不将旧在线报告与新离线报告直接当作RAG增益对照。**旧历史报告另外保留作观察基线。

| 组 | 来源 | 行为实现 | 要回答的问题 |
|---|---|---|---|
| A | 原有本地库固定快照 | 旧Skill/旧检索，统一离线执行外壳 | 当下可重现基线 |
| B | A＋验收后的医生库 | 除必要manifest适配外同A | 仅增加资源带来什么 |
| C | 同B | 修检索与标签内容处理，其他同B | 取证质量修复带来什么 |
| D | 同C | V2 Schema＋新Skill＋主席/审计闭环 | 决策契约带来什么 |

A–D都禁止外部证据请求；固定相同本地标签快照，标签bug的原始网络响应处理另用完全相同replay fixtures验证。A→B仅资源集合有意变化。若条件允许每例每组做3次独立运行，报告分布/成本，不宣称seed保证确定性；重复次数需在执行前固定。

另设**D-doctor-only资源覆盖实验**，只启用医生manifest，不混入旧库或标签。它用于确认纯医生库能力边界，不与不同网络/来源条件下的A混算模型提升。

数据/标签分离：gold来自预先确认的原文和医生判读；旧模型报告不能直接当金标准。回归Case中发现的问题可以用于本批修复，但扩大验收时须另设未用于调Skill的病例；相关来源/住院号用于防泄漏分组，不用于纵向上下文注入。

## 7. 测试与运行边界

实施时按变更范围运行有意义fixture：标签内容状态、中文/别名主体、完整表格、版本读取、当前vs历史给药、证据适用性、离线工具执行/replay、并行状态合并、渲染不新增事实。随后按AGENTS运行：

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m pytest -q \
  nodes/node_orchestrator_review/tests/unit/test_node_orchestrator_review.py \
  skills/universal_bm_mdt_skill/tests/test_format_report.py \
  tests/unit/test_v9_state.py \
  skills/prognostic_scoring_skill/tests/test_calculate_ds_gpa.py
```

只有进入实施和新病例评估阶段才执行模型运行；批量先dry-run。评估输入使用本checkout实际存在的`Set-1_field_packets/Set-2_field_packets/`，不因为通用文档写demo_set就猜路径。新产物进独立run目录，不覆盖6月报告；不默认提交workspace/traces、患者文本或医生PDF。

## 8. 回退与本次审阅范围

拟议`systemic_contract_v2`默认关闭，所有消费者完成版本分发后才启用；回退切回V1执行路径和旧固定manifest，不把新报告改写成旧报告。V2数据保留版本标记，reader不支持时明确提示，不静默用V1解释。数据/配置/Skill版本分别固定，避免只回代码而仍使用新库或新prompt。

本次供审阅的具体决策是：按本Contract分阶段实施；优先修真实缺陷和方案闭环；保留既有临床边界及普通证据不足的仲裁通路。**本次不执行以上实施步骤，也不改应用release版本。**
