# V9 Agent 架构与审计（2026-10-18）

当前未提交工作区的代码事实图；不是目标架构。Git baseline为`1f2edc572f272ecdd51826dc3b59577f08080b4b`，叠加RC1与本轮pilot修复。系统治疗V2仍默认关闭；前述两例显式启用V2。

系统由LangGraph编排，5类临床专科SA按需调用，另有Evidence Auditor；主席承担预审、综合、失败仲裁等角色。每个专科由Skill、结构化schema和工具构成。主席综合本身是一次结构化LLM调用，没有直接检索工具。

## 1. 当前主流程

```mermaid
flowchart TB
    I[独立病例病历与身份] --> T[分诊：LLM提取指标<br/>Python确定调用哪些SA]
    T --> S1[Stage 1 并行<br/>影像SA · 原发肿瘤SA · 分子病理SA<br/>按分诊结果调用]
    S1 --> S2[Stage 2 并行<br/>神经外科SA · 放疗SA<br/>收到病历及Stage 1结果]
    S2 --> C[Python：专科结构完成检查]
    C --> P[覆盖扫描 → 主席预审<br/>扫描无信号时跳过LLM预审]
    P --> X[Python：跨专科一致性检查<br/>并行计算KDP一致性统计]
    X --> D{发现规则冲突？}
    D -->|是| B[有限轮辩论]
    D -->|否| O[主席：综合报告<br/>一次结构化LLM调用]
    B --> O
    O --> R[Python：引用回填和物理回放<br/>正文引用审计及局部补丁]
    R --> A[Evidence Auditor<br/>语义支持 · 证据等级 · 安全审计]
    A --> G[Gate 1 证据/支持<br/>Gate 2 结构<br/>Gate 3 安全]
    G -->|通过| E[图结束 → 导出JSON / HTML / Markdown]
    G -->|普通审计失败，尚有报告预算| O
    G -->|预算耗尽或安全失败进入仲裁| F[主席失败仲裁<br/>修报告 / 修SA / 带警示继续 / 停止]
    F -->|修报告| O
    F -->|修SA| V[定向重调对应SA<br/>恢复该SA自己的checkpoint]
    P -->|需要补证据或改方案| V
    C -->|结构失败，仍可修订| V
    C -->|修订预算耗尽| F
    V --> C
    F -->|继续下一门或停止| E
```

为可读性合并聚合节点及部分分支。仲裁“带警示继续”实际按失败阶段进入下一门；只有末阶段或停止动作直接结束。正文引用严重结构问题也可回到主席或仲裁。精确图由`build_v9_mdt_graph().get_graph().draw_mermaid()`离线导出，见[runtime_graph_exact.mmd](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/docs/v9/architecture_audit_20261018/runtime_graph_exact.mmd)：包含START/END在内25节点、48条边。

Stage 1中的影像、原发肿瘤、分子病理并行，原发肿瘤SA首轮不自动收到同阶段其他SA结果。Stage 2获得Stage 1结果。定向修订则可收到其他专科最新输出。因此“影像/分子先完成，再让原发肿瘤制定系统治疗”不是当前固定执行顺序。

## 2. Agent、工具、状态的关系

```mermaid
flowchart LR
    K[专科Skill + 输出Schema] --> SA[专科DeepAgent<br/>LLM选择查询、解释证据、生成方案]
    SA --> AC[受控list / search / fetch]
    AC --> L[本地指南与固定manifest<br/>医生库当前10文档26页块]
    SA --> EX[按专科授权工具<br/>OncoKB / PubMed / 药品标签<br/>ClinicalTrials / PK等]
    SA --> ST[MDTState<br/>专科输出 · 最新revision · 审计与门状态]
    ST --> CH[主席结构化调用]
    CH --> ST
    ST --> AU[独立调用的Evidence Auditor<br/>当前工具为本地list / search / fetch]
    AU --> ST
    ST --- DB[主图SQLite checkpoint<br/>各SA内部trace / checkpoint]
    POL[run证据策略与日期 / hash约束] -.-> AC
    POL -.-> EX
```

医生文献通过显式manifest进入受控检索工具，并不自动注入每个Agent的全部上下文。目前为词法检索加页块读取，未实现向量检索、自动全库阅读或全库剂量认证。

| 角色 | 主要职责 | 本轮实际模型/实现 |
|---|---|---|
| 分诊 | 提取指标，Python路由 | SA模型；确定性resolver |
| 影像SA | 提取病灶/几何事实 | 专科DeepAgent |
| 原发肿瘤SA | 治疗史、当前系统方案、替代方案、安全与复评 | 专科DeepAgent；本轮gpt-5.4-nano |
| 分子病理SA | 分子结果、靶点/耐药与补检 | 专科DeepAgent |
| 神外SA / 放疗SA | 局部治疗与相应风险 | 各自专科DeepAgent |
| 主席 | 预审、综合、失败仲裁 | Brain模型；本轮gpt-5.4；综合不是DeepAgent |
| Evidence Auditor | 声明支持性、等级与安全语义 | 单独DeepAgent调用；使用同一SA模型配置 |
| Python层 | 调度、合并、回放、引用、结构与安全兜底 | 不承担方案选择 |
| Formatter | 将已生成的结构化内容渲染 | 不新增临床判断 |

没有独立的化疗药学SA；系统治疗的方案、给药条件、支持治疗和适用性主要由原发肿瘤SA承担。是否新增角色应通过对照实验决定，不宜用增加Agent数量代替修复任务和证据接口。

## 3. Audit发现（按优先级）

### A-01 [P1] Auditor空列表会绕过确定性安全检查

定位：[core/v9_orchestrator_graph.py:4269](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/core/v9_orchestrator_graph.py:4269)。`detected_violations`只要是list（包括空列表），就仅消费Auditor结果；`run_safety_check`只在没有该list时回退执行。LLM漏报可能使Python已有的硬规则失效，不符合安全规则应为不变量的架构要求。

本次用合成字符串“推荐方案：单次 SRS 30 Gy。”执行现有规则：直接Python检查检出SI-002；同样输入配Auditor空列表，Gate 3通过；省略该字段则Gate 3失败。这是对现有规则实现的控制流验证，不是重新评定该临床规则，不代表两例真实报告已发生该类漏检。

建议：确定性规则始终执行；与Auditor语义发现合并，按rule_id、声明位置和来源去重。确定性误报走明确的上下文/适用条件修复，不能因Auditor返回空列表就整体跳过。保留Critical阻断和普通证据缺口仲裁的区别。

验收：相同输入在Auditor字段缺失、空列表、有其他非critical发现时，确定性Critical均不能消失；安全和普通缺口的路由分别验证。

### A-02 [P1] 审计失败先回报告综合，未立即回到有取证能力的专科

定位：[core/v9_orchestrator_graph.py:4481](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/core/v9_orchestrator_graph.py:4481)、[core/v9_orchestrator_graph.py:3773](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/core/v9_orchestrator_graph.py:3773)、[core/v9_orchestrator_graph.py:545](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/core/v9_orchestrator_graph.py:545)。

Gate 1早期失败只回`node_orchestrator_review`。该节点没有检索工具，只能使用SA已有内容；V2又会恢复最新SA的权威bundle。若问题是未查标签、方案适用性错或患者值漏提取，仅重写报告不能可靠修复源头。已有`revise_sa`路径，但通常要等报告预算耗尽后的失败仲裁；预审也可以提前触发，但不保证覆盖所有后期问题。

离线路由探针验证：Gate 1=false且revision_count=1时，返回报告综合节点，不返回专科修订。两例诊断中Case16经人工定向SA修订才补入标签，支持应优先修源头的方向；尚未验证自动分流后的完整流程增益。

建议：Auditor产出类型化finding，明确source_agent、option/claim/gap、缺陷类型、建议修复层。证据缺失/源方案错误由主席定向回SA；报告表达错误回主席；引用显示错误交Python。临床适用性的判断仍由Agent完成，Python只执行显式修复动作。

验收：标签未查的缺陷能到达原发肿瘤SA并出现新增取证回执；纯引用格式错误不重复临床检索。

### A-03 [P1] 主席预审受启发式扫描触发，扫描无信号即无临床预审

定位：[core/v9_orchestrator_graph.py:2060](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/core/v9_orchestrator_graph.py:2060)。Skill列出“审阅每个专科的临床充分性”，实际代码在signals为空时直接返回通过，不调用主席。扫描大量依赖调用/引用数量、显式字段和关键词，不能识别所有联合方案错配与病历漏读。

离线探针将扫描结果固定为空，证实Brain client调用次数为0。此处仍有后续独立Auditor，不能描述成“系统完全没有独立审查”；问题是前置跨专科整合和定向补证触发可能漏掉。

建议：对高影响系统治疗保留一次简短语义预审，提供当前方案、关键事实、证据适用性和具体缺口；数量扫描只用于定位问题。现阶段不声称所有病例都需增加调用，先在当前两例及典型对照中验证收益/成本。

### A-04 [P1] 证据接口尚未形成工具回执与临床声明的确定性绑定

定位：[skills_sa/primary_oncology_sa/v2/SKILL.md:62](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/skills_sa/primary_oncology_sa/v2/SKILL.md:62)、[nodes/node_citation_verify/scripts/verify_citations.py:299](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/nodes/node_citation_verify/scripts/verify_citations.py:299)。仍要求模型抄写工具名/参数/来源，Case16出现实际fetch却写成search的错配。hash证明来源身份，不证明临床适用。

建议：工具生成不可由模型重写的evidence_receipt_id，Python保存真实调用参数、源版本/hash、正文窗口；claim选择receipt并解释支持关系。将物理回放、原文支持、患者适用性分开记录，不能合并成单一verified。

验收：真实fetch引用能以原始参数精确回放；改工具名、hash、页/行任一项能被识别；真实但不适用的原文不能被标作直接方案依据。

### A-05 [P2] Agent负担和上下文顺序没有充分服务于系统治疗任务

定位：[core/v9_orchestrator_graph.py:711](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/core/v9_orchestrator_graph.py:711)、[core/sa_configs.py:114](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/core/sa_configs.py:114)。原发肿瘤、影像、分子病理首轮并行，系统治疗SA没有自动获得前两者结果；同一个SA还负责重建多线历史、查指南/研究/标签、解释组合、提取检验和完成大schema。

Case16漏认已有绝对NEUT，Case8治疗史和安全任务未完成，是实际表现。不能据此证明nano能力不足、长上下文或并行顺序是唯一原因。独立Auditor沿用SA模型配置也意味着调用独立并不保证错误模式独立；需实验验证。

建议：将“病例事实提取与核对→方案比较→逐组件实施条件核查”写成可观察的Skill任务步骤；必要时在诊断资料完成后修订系统方案。Python仅校验事实引用/日期/显式单位换算。固定同一工具库后比较SA模型和任务拆分，分别测准确性、完成度、成本。

### A-06 [P2] Auditor资源与现有验收的覆盖边界需要显式表达

定位：[core/sa_configs.py:102](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/core/sa_configs.py:102)、[core/v9_orchestrator_graph.py:3981](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/core/v9_orchestrator_graph.py:3981)。Auditor目前获得完整报告、患者文本、结构引用/源摘要，可调用本地list/search/fetch；没有直接标签/PubMed工具。缺少原始标签回执时难以独立扩展标签上下文，也不能替代原发肿瘤SA完成一整套未做的治疗检索。

允许空evidence_ids/不完整gap是为了表达真实不足，本身不是schema错误；但结构成功不能当临床完成。592 passed/1 skipped的工程回归没有覆盖A-01这一分支。医生库仅精选10文档26页块、本轮为standard而非doctor-only，两例末轮为SA-only，均不支持宣称全流程或文献集增益通过。

建议：Auditor优先按receipt读取实际原始工具结果及相邻上下文，必要时请求源SA补证；补上安全分支、缺陷路由和临床适用性对抗用例。最后执行完整MDT复跑、医生盲评、固定模型的库有无对照。

## 4. 实施优先顺序与边界

1. 先修A-01：安全规则始终执行，并以现有规则合成用例回归；不扩展临床规则内容。
2. 联合修A-02/A-04：类型化finding → 主席明确修复动作 → 对应SA → 工具回执 → 再审计。
3. 修A-03并核对Stage 1整合：使高影响方案的语义预审真正发生。
4. 再测A-05/A-06：任务拆分、模型对照、证据覆盖及完整端到端验收。

本次只审计和产出图文，未修改运行代码、未新增模型调用、未运行患者病例、未push。三个离线探针不是全套回归；现有592通过/1跳过是此前pilot工程结果。不能将合成安全控制流复现描述为两例已发生安全事故。

## 5. 核验资料

- [本次离线分支探针](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/workspace/traces/architecture_audit_20261018/offline_branch_probes.json)
- [此前两例实际测试与输出](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/workspace/traces/systemic_contract_rc1/two_case_pilot_20261018/PILOT_REVIEW_20261018.md)
- [源码指纹与图导出清单](/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/docs/v9/architecture_audit_20261018/audit_manifest.json)
