# Agent验证与临床审计分工：调研与实施选项

调研截止：2026-10-18。提案版本：0.1，供设计审阅；未变更应用release、现有RC1契约或运行代码。基于已打开阅读的官方文档及厂商工程实践，不使用社区帖子推断“行业统一标准”。本文研究Agent工程，不另行评价具体治疗方案。

## 1. 结论及对现状的纠正

执行SA可以提交自检清单，但自报answered、适用或已查证，不能成为审计通过的最终依据。当前系统已有单独Evidence Auditor；真正缺口是患者事实与证据工作完成度仍过度依赖SA提交内容、程序缺乏独立核对材料，且审计缺陷未优先返回有能力修复的执行层。

建议把四件事分开：规范验证、事实覆盖验证、取证履责验证、临床可靠性审阅。前两者和第三者的可观察部分交给程序；语义解释与临床适用性交独立模型审阅，医生标注用于校准。所有确定性安全规则始终执行，不能被模型的空违规列表替代。

这是对资料的项目化设计建议，不是以下资料已经验证过脑转移MDT方案的声明。

## 2. 近期一手实践与可借鉴内容

| 来源及日期 | 文档实际支持的做法 | 本项目映射 |
|---|---|---|
| [Anthropic：Demystifying evals for AI agents](https://www.anthropic.com/engineering/demystifying-evals-for-ai-agents)，2026-01-09 | 组合代码、模型、人工评估；按维度设计rubric，模型评分需专家校准；避免锁死唯一工具路径 | 将客观检查与临床判断分开，保留合法替代取证方式 |
| [LangChain：Run、Trace、Thread级评估](https://www.langchain.com/resources/agent-evals)，2026-06-23 | 分别评估单步、完整轨迹及会话；终答正确不能替代过程核验 | 核查查了谁、参数是否相符、返回了什么，而非只读报告 |
| [OpenAI Docs：Evaluate agent workflows](https://developers.openai.com/api/docs/guides/agent-evals)，当前文档 | 先从trace定位工具、交接、路由问题，再进入可重复数据集比较 | 复用本地SQLite/SA trace，建立回执与修复路由的检查 |
| [LangChain：Guardrails](https://docs.langchain.com/oss/python/langchain/guardrails)，当前文档 | 规则型与模型型guardrail互补，可在模型/工具调用边界运行 | 硬规则常开；语义审计不能取代确定性检查 |
| [LangChain：Trajectory evaluations](https://docs.langchain.com/langsmith/trajectory-evals)，当前文档 | 支持strict、unordered、subset、superset及LLM judge | 医学检索优先检查所需证据与合法替代，不锁死查询顺序 |
| [LangGraph：Evaluator-optimizer](https://docs.langchain.com/oss/python/langgraph/workflows-agents#evaluator-optimizer)，当前文档 | 生成与评价用不同调用，反馈驱动迭代 | Auditor提出具体finding，主席将缺陷返回实际负责的SA |
| [OpenAI Docs：Evaluation best practices](https://developers.openai.com/api/docs/guides/evaluation-best-practices)，当前文档 | 任务化评测、专家校准，分别检查工具选择、参数和交接；架构复杂度由评测驱动 | 不直接认定换模型或增加SA有效，保留对照 |
| [Anthropic：Writing effective tools](https://www.anthropic.com/engineering/writing-tools-for-agents)，2025-09-11，基础实践 | 工具描述、返回上下文与分页影响执行；检查真实工具记录，不只看Agent自述 | 标签正文、稳定ID、章节状态与可继续读取的位置应直接返回 |
| [Anthropic：Effective harnesses for long-running agents](https://www.anthropic.com/engineering/effective-harnesses-for-long-running-agents)，2025-11-26，基础实践 | 外置任务清单和端到端检验应对过早宣布完成 | 将缺口状态外置；完成与否由可核验材料决定 |

文档中也有边界提醒：精确匹配全部工具顺序会误伤合法路径；模型judge本身有误判，不能作为无条件真值。因此，本提案既不把所有临床工作写死成rules，也不让一个总分掩盖安全或患者事实错误。

## 3. 四类可实施方法与取舍

| 方法 | 实际改什么 | 能解决什么 | 独立使用的不足 | 相对成本与建议 |
|---|---|---|---|---|
| A：Prompt/Skill方向性引导 | 用临床子任务组织事实、比较、支持治疗、退出条件；加入好坏例；说明可查询规则应自行完成 | 少查/乱查、历史与当前混淆、只写通用监测 | 不保证执行；继续自填完成状态会重复原问题 | 改动小、运行成本较低；应做但不能单独验收 |
| B：程序验证与可执行rules | 事实ID、工具回执、证据义务、schema/单位/日期/引用关系与安全规则 | 漏带已提取事实、根本未查、来源错写、回执缺失、已知硬规则绕过 | 开放病历事实提取和适用性并不完全确定；规则需要条件与例外 | 开发成本中等、每次验证成本低；优先基础设施 |
| C：独立临床Auditor＋明确rubric | 不使用生成者自评分作结论；读取原病历、事实、原文与方案，逐项给finding | 单药/联合、线次/既往失败、人群/CNS、支持治疗的语义适用性 | 也会漏检/误判；上下文过大及综合rubric会降低定位能力 | 有额外推理成本；优先改造现有Auditor，而非全部新增角色 |
| D：拆出化疗实施/药学角色 | 原发肿瘤SA负责方案比较，药学角色负责剂量依据、支持治疗、相互作用和停复药条件 | 减少单一SA任务负担，使实施条件有专门责任人 | 多一次交接会产生身份、版本、上下文遗漏；角色变多不保证正确 | 成本最高；在A+B+C后做对照，按收益决定是否新增 |

推荐A+B+C组合，D作为待评测选项。SA自检保留为工作草稿；最终validation与clinical audit结论只由独立验证层写入。

“给审计SA加rules”有两种含义，应区别：写在审计Skill里的检查标准仍是LLM执行的rubric；Python可执行检查才是程序保证。两者均可用，不能把前者命名为硬规则后就声称确定性。

## 4. 建议职责与数据流（尚未实现）

```mermaid
flowchart TB
    IN[原始field packet / 病历] --> FACT[事实提取：原句、字段、单位、时间、事实ID]
    IN --> SCAN[独立原文候选扫描 / 高影响事实补漏]
    FACT --> FC[事实对账<br/>程序核对＋必要语义核验]
    SCAN --> FC
    FC --> SA[临床SA：方案与取证]
    SA --> TOOLS[受控工具执行器]
    TOOLS --> REC[真实EvidenceReceipt<br/>参数、内容、hash、章节、时间]
    SA --> PLAN[方案草稿与Claim]
    PLAN --> PV[规范与过程验证器<br/>程序：事实使用、引用、取证义务]
    FC --> PV
    REC --> PV
    PLAN --> CA[Clinical Auditor<br/>独立语义调用]
    FC --> CA
    REC --> CA
    PV --> FIND[类型化Findings]
    CA --> FIND
    FIND --> CH[主席：修复仲裁与综合]
    CH -->|修源方案 / 补证据| SA
    CH --> SAFE[始终执行的安全规则<br/>与语义安全发现合并]
    SAFE --> OUT[医生报告＋各维度独立状态]
```

程序节点只核对可证实关系和执行显式修复动作，不决定化疗优先级，也不以新全局门阻断普通缺口。临床审计读取裁剪过但可扩展的原文；不只看SA的source_core_summary或“已完成”声明。

第一版可以复用现有Auditor和主席，不要求新增长驻Agent。独立指调用、输入材料及判据独立，不意味着换一个模型名字就证明审计独立或更正确。

## 5. 怎样程序化核查“漏患者信息”

首先区分三个问题：原文是否有这个信息、提取清单是否漏了、临床方案是否正确处理它。不能用报告中的“缺失”字段自行证明原文缺失。

### 5.1 复用已有field packet，不改掉原始资料

目前输入已有Source Field Inventory和原始字段。Python可直接检查原始字段是否保留、事实引用是否存在、引用原句是否确实是源文本子串；不需要LLM推断。原始字段存在并不代表该字段里所有临床事实都已经抽取。

对自由文本事实，用独立提取调用保留`fact_id/source_field/span/raw_text/raw_value/raw_unit/normalized_value/normalized_unit/observed_at/negation/certainty`。对检验、处方、毒性、明确失败/停药原因等高影响实体增加候选扫描；扫描产生疑点，不能直接下医学结论。必要时由独立语义调用回读原文。原文单位有歧义时保留raw并标注，禁止静默换算。

### 5.2 对账而非要求报告逐字复述病历

每个高影响事实应有`used/excluded_with_reason/uncertain/needs_review`去向；不要求报告复述所有病历。某事实是否高影响由临床任务和审阅判断，不能只让生成SA自己挑选对它有利的事实。可先用医生标注的小型事实集测漏检，再扩展自动提取。

| 可执行检查 | 能明确发现的情况 | 不能据此推出什么 |
|---|---|---|
| 源字段/原句与fact_ref核对 | 指向不存在的记录、引用内容改写成新事实 | 原句的医学含义一定解释正确 |
| 已确认绝对计数及日期与missing声明对账 | 原文已有NEUT绝对计数，输出却笼统说完全未提供 | 历史计数足够支持本次给药；百分比可直接当ANC |
| 处方episode/current组件对账 | 历史剂量被当成新拟议量；未知续用被改成确定current | 未记录续用就代表已停用 |
| 原文风险/停用原因的去向检查 | 已提取的疑血管受累、过往毒性或排除理由未在新方案处理 | 历史风险永久构成禁忌 |
| missing/freshness/conflict分开 | 把“没有更近期数据”说成“病历从未提供” | 哪个历史值临床上仍然可用 |

即使两个提取器都漏了同一事实，后续对账也可能全部通过。因此，“程序能查漏”应限定为对已识别事实与独立候选的可测覆盖；开放文本100%临床召回率不能保证。必须用医生gold facts衡量真正的漏检。

## 6. 怎样核查“Agent自己不查”

将Skill要求转换成带触发条件的证据义务，例如：本轮提出继续/调整某组件的安全规则，需要该药或适用协议的可回放正文；不能机械要求所有病例查全部药、全部七章或固定先后顺序。

`EvidenceReceipt`由工具执行器生成并保存，不能由SA编造：`receipt_id/run_id/tool_call_id/tool_name/normalized_args/drug_or_regimen_id/source_id/source_sha256/section_or_passage_ids/body_status/missing_sections/observed_at/policy_status/error_code`。大型正文按回执可读取，不重复塞满所有上下文。

`EvidenceObligation`说明本题需什么：`obligation_id/trigger/target_drug_or_regimen/purpose/accepted_source_classes/required_content/receipt_ids/status/not_applicable_reason`。SA可提出义务与例外，验证器独立检查材料，临床Auditor判断规则是否适用、例外是否成立。

| 状态 | 由什么材料判定 | 修复去向 |
|---|---|---|
| fulfilled | 对应药/方案、正文和用途有有效receipt；可重用本run允许且日期匹配的证据 | 临床Auditor继续判断适用性 |
| not_attempted | 义务适用但无真实调用或有效已有证据 | 执行SA补查 |
| attempted_failed | 实际调用失败，有错误/修复尝试记录 | 工具修复或保留来源缺口，按主席判断继续 |
| partial_content | 已有部分正文，缺指定必要内容 | 针对缺项补查，不能抹掉已取得材料 |
| wrong_target | 查询药/癌种/途径与本题不符 | 核对实体后重查 |
| blocked_by_policy | 当前证据策略明确不允许 | 留策略缺口，不要求联网绕过 |
| not_applicable | 有临床可审查理由且不存在对应待支持声明 | Auditor确认，不以调用次数处罚 |

这些拟议状态不等同“临床通过”。发起过调用不等于读到了原文，读到原文不等于支持声明，更不等于适用于患者。应接受等价给药协议或已固定的合法快照，不能为通过评分强迫重复网络查询。

## 7. 规范与临床Audit分别输出什么

| 审计维度 | 主要执行者 | 最小输出 | 示例 |
|---|---|---|---|
| 规范/结构 | Python | 通过/失败/不适用，字段与关系错误 | payload版本、option/claim/fact引用、剂量单位/来源 |
| 事实覆盖 | Python＋独立事实核验 | 事实差异/遗漏候选及原句；未知/冲突 | 已有NEUT误列缺失，旧剂量误用 |
| 取证履责 | Python核对trace/receipt，语义确认用途 | 每项义务的实际状态 | 未查TMZ与查了但失败分开 |
| 临床可靠性 | 独立Clinical Auditor | 直接支持/部分支持/不支持/无法判断及具体证据 | 单药表是否可用于联合方案、CNS人群及线次是否匹配 |
| 确定性安全＋语义安全 | Python规则常开，合并Auditor发现 | Critical与其他级别分别记录 | 空违规列表不得跳过已有硬规则 |

Clinical Auditor的rubric必须看：诊断/分子、治疗线及既往失败、完整组件/途径、CNS区室与活动性、器官功能/毒性/支持治疗、疗效/安全证据的用途、偏好与可及性。每条finding给原文或来源位置、影响、可执行修复；不要求暴露内部思维链。

生成者的coverage_review可以保留，但命名为submitted_coverage；验证层状态另存。形式合规与临床可靠性不可平均成可掩盖严重错误的一个总分。Auditor允许uncertain，避免被迫给出假确定结论。

## 8. 可实施的rules示例

以下是建议的工程规则，不是新增医学阈值：

- R-FACT-01：missing声明与已确认事实冲突时，返回事实核验；缺更近期数据单列freshness。
- R-TRACE-01：需要支持的实施规则没有适用receipt时，不能标为取证完成；区分未查、失败、策略限制。
- R-REF-01：claim只能指向已存在receipt，由Python回填真实工具参数；不接收模型改写的调用作为执行事实。
- R-STATUS-01：unsupported/uncertain不得直接标为applicable；状态关系矛盾产生finding，语义结论仍由Auditor判断。
- R-REVISION-01：改方案源头或缺证据回SA；报告表述回主席；引用展示回Python；修复后重验相应finding。
- R-SAFE-01：确定性安全检查始终执行；模型审计结果只增补语义发现，不能以空列表清空规则结果。

临床数值规则若要程序化，应另有版本、适用人群、完整方案、单位、原始来源、例外和失效条件，经医生审核后注册。不能用一串正则直接替代医学指南。

## 9. 分阶段实施与验证

### 第一阶段：小范围工程闭环

修此前发现的安全分支；加工具receipt；从已有field packet和两例高影响事实开始建立对账；拆分validation与clinical audit输出；把finding定向送回负责节点。普通不足保持主席仲裁，不新加全局停机门。

### 第二阶段：Skill与审计rubric

临床SA按可观察的子任务执行；现有Auditor分维度读取原事实与证据；不信任生成者的完成标签。对可自行查到的规则要求实际取证；不可取或不适用允许明确状态。高影响缺陷修源头，不先耗预算反复改报告。

### 第三阶段：对照及医生校准

冻结同一模型、输入、源版本、证据策略、工具/预算，分别测基线、仅Skill、仅验证/审计、组合方案；每个配置多个独立run且不共享前轮生成结论。资料库有无是另一实验轴，避免把加库、换模型、换流程同时归因。

两例用于定向回归，不能同时当唯一开发集和验收集；另留未调过Prompt的病例。待A+B+C稳定后，再单独比较更强SA模型及药学角色，不默认改部署。

| 必测故障/反例 | 期望表现 |
|---|---|
| 已有绝对计数被删掉或写缺失 | 事实对账发现，不直接判患者可给药 |
| 只有百分比或无单位NEUT | 保留歧义，不自动造ANC |
| 旧日期/低谷值替换成当前值 | 时间事实核验发现 |
| 漏掉既往失败、毒性或排除理由 | 高影响事实审阅发现；非所有历史细节都强制入报告 |
| 没查、查错药、查失败、仅元数据、部分章节 | 分别正确分类，失败不冒充未查或已完成 |
| 有合法协议/快照但没重复查标签 | 接受等价证据路径，不误罚 |
| doctor-only禁止在线标签 | 正确标blocked_by_policy，不反复联网 |
| 标签真实但人群/组合错配 | 临床Auditor发现，不因hash正确通过 |
| Auditor空违规列表＋确定性规则触发 | 仍阻断对应Critical |
| 引用格式错但临床证据齐全 | 局部修引用，不重复整轮检索 |

指标分别报告：对医生gold facts的召回率、虚假缺失/时间错误、关键义务完成率、未查/失败分类正确性、错误适用证据的检出与误报、修复成功率、全流程完成度、延时/Token/成本。程序规则也要评估误报；没有医生标注，不把审计器自己的分数当临床准确率。

## 10. 当前交付边界

本次已完成跨厂商官方资料调研、与现代码/两例对照及方法比较。未安装新框架、未上传患者trace到第三方评测平台、未新跑模型或修改runtime。现有本地SQLite和文件足以先实现这些检查；无需以购买/接入某云评测产品为前提。

既有RC1契约与审计文档保留为历史；本文为后续设计依据，不表示任何上述模块已经实现或临床可靠性已经得到验证。
