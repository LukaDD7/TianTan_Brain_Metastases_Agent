# TTBM V10 — Minimal MDT Report Rebuild Contract

审查基准：`LukaDD7/TianTan_Brain_Metastases_Agent@f1d54a03ed6dccfa29a3add768b2640eca3569a3`（2026-11-29）。性质：架构重建实施指令，不是已执行代码、医学指南或临床验收。目标：研究环境下稳定、可靠地输出一份可供真实医生审阅的脑转移 MDT 报告，禁止自动医嘱或自动临床批准。

## 0. 开发指令（优先于 V9 历史约束）

1. 从指定快照创建 `v10-minimal-mdt` 新分支。V9 保持原样供回滚和历史基线比较；不续跑 V9 checkpoint，不迁移旧会话，不追求旧测试套件原样通过。若现有 AGENTS.md/CLAUDE.md 要求维持 V9 gate/SA/contract，明确在新分支更新其适用范围，V10 子包以本文为准。
2. 新建 `mdt_v10/`，不导入 `core.v9_orchestrator_graph`、`core.v9_state`、V9 revision/arbitration/audit identity、V9 pharmacy contracts 或 `skills/evidence_reliability/scripts/report.py`。禁止通过 wrapper、feature flag、兼容 shim 把这些机制重新接进 V10。保留旧代码不等于继续运行旧代码。
3. 首先实现单路径 reference baseline：`load → prepare → retrieve → synthesize → review → [optional revise + re-review once] → finalize`。Python 普通函数即可，不要求 LangGraph。阶段之间传递显式数据对象，不传递历史对话。
4. 只要真实患者输入有效，即使某来源失败或审核不完整，也应尽力生成事实摘要/受限报告；重大错误或审核缺失不能被包装成合格决策报告。无可用输入、程序/磁盘等不可恢复故障诚实标记 `failed`，不能伪造产物。
5. 不继续修改 SYS-032，不新增 EGR/SCR/ECR gate，不为 Case8 特化 prompt、阈值或规则。任何新增模块需要说明它解决的真实临床问题及为什么现有短链路不能解决。

### 2026-11-29 M1 继续实施澄清

依用户本轮继续实施指令，临床重大 finding 的 `repairable_with_current_sources=false` 仅表示不能用当前来源补出正向结论，不再阻止一次整体修订。允许在同一次修订中纠正有来源支持的错误，并撤回缺证据的主张及其依赖内容，保留重要未解决问题；若必要临床讨论仍缺失或重大问题仍未闭合，重审后继续受限。引用完整性损坏或审核引用/目标无效等确定性不可修复问题仍不触发修订。调用、预算、原始 P/E 不可变及一次重审上限不变，不新增 retrieval loop。

本地检索按原始 Markdown 章节和段落定位，题录排除、问句/图表标题降权及推荐段落升权均仅用于文档检索排序；不得当作主张获得医学支持的判定或发布分数。长段落拆成带精确 offset 的读取窗口，不再统一从长窗口开头截取。真实 reviewer 继续检查语义支持与适用性。

### 2026-11-29 M1 收敛指令（A–D）

以 `29f47226d522df0f8e92124136cf97604919c2e1` 为基准：每个指南问题先搜索并读取一个段落，随后执行实际计划中已启用的专项外部检索，剩余工具预算轮流补读指南；未启用或不需要的专项不占用工具操作。读取前复用同 run 的相同来源窗口，保存各问题的计划、实际操作、证据 ID 和跳过原因。总计仍为 20 次工具，不新增检索模型。

结构化引用字段为唯一权威，正文不要求重复 P/F/E/A ID。仅去除已经在对应结构字段绑定的独立重复引用标记，保留语义文本并在审核前记录规范化。已登记 ID 的表示不同步仅记 representation/minor；不存在的 ID、来源完整性、参数/患者事实和时间条件继续核查，证据语义支持与适用性仍由 reviewer 审阅。

结构有效的选定完整草稿额外生成本地 `draft_review.html`，使用该草稿 hash 与同次 P/E 原文，明确 AI 科研草稿、自动审核状态、未获临床批准与不可直接执行。它供授权科研评价，findings 独立保存；默认受限报告、发布条件、退出码和最多一次修订/重审不变。A–C 仅作针对性回归及一次有限独立复核，之后固定相同输入、deepseek-v4.1-flash/low 与现有预算真实复验一次，保留结果，不追求单病例 reviewer 零 findings，不开展 M2。

### 2026-11-30 连续实施授权（基准 4cb1c5c）

本节覆盖此前“单病例、不开展 M2”的阶段限制。依用户授权，本轮完成 Schema 收敛后连续推进 M1 复验、固定证据模型诊断、M2 初步验证和 M3 科研审阅准备，不等待逐步确认。真实病例实验最多 11 次：M1 完整运行 1、固定证据 Synthesize/Review 2、M2 六例和 Case8 共三次独立运行合计 8；全部失败计入分母，不连续调参重跑。M3 真实医生盲评不由工程或模型评价替代。

生成仅依赖预先存在的 P/E 来源：facts 不生成 F ID，actions 用 patient_source_ids 直引 P，sections 同样直引 P/E，不维护 fact_ids/action_ids；F/A 在每次 hydration 后由 Python 分配，仅用于当前稿展示和审核定位，不跨版本映射。章节行动按 domain 确定性组织。事实可依据全部原始 P 修正；P/E 原文不可变。Schema、截断与来源校验共享每阶段既有一次结构重试，不能叠加第三次请求，失败候选内部留存。

Phase1 独立提交后固定代码、prompt、模型、预算和检索策略。模型对照使用同一真实输入/Prepare/E Registry/时点，只综合和审核，不检索不修订；仅使用既有授权 provider 实际列出的模型。病例先锁定 Set/Case/hash，普通失败继续，持续 provider/额度、隐私或串案问题停止受影响阶段。仅重复跨病例工程根因允许一次全局最小修正，优先离线验证。报告和 trace 只保存在本地授权目录，GitHub 仅提交去除病例内容的实验汇总。不得恢复 V9 复杂架构或自动医学总分。

## 1. 已验证的 V9 病因与对应处置

| 证据 | 根因 | V10 处置 |
|---|---|---|
| `core/v9_orchestrator_graph.py` 12,856 行；`build_v9_mdt_graph` L12156–12306 注册 25 个 observed node specs（含同一 specialist 不同阶段）及 4 个 aggregate 节点 | 有状态循环、多个修订权限与审核路由耦合 | 整体替换运行链路 |
| `core/v9_state.py` 全局 messages、SA 输出、receipts、多个 revision counters 与 tasks | append-only 历史污染当前版本；恢复语义复杂 | 单次运行对象，每阶段单一写入，日志不参与推理 |
| SYS-031：127 请求，3500.331s，已记录输入 5,571,915 tokens，最大请求 692,297 字符；报告存在而 Gate 1 失败、Gate 2/3 未运行 | 执行完成与质量、临床安全、报告发布混为一体 | 独立运行状态和审阅状态；始终执行能执行的安全核查 |
| SYS-029：外部 EGR 从旧 32/52 改为 32/37，患者溯源 22/33，SCR 53/70；SYS-031 外部 EGR 43/43，SCR 77/81，患者溯源 27/38，另有 1 veto 和 3 major findings | 物理定位、语义支持、临床适用性、引用格式、审计执行率不应汇总成发布总分；低分可能有真错误也可能有表示错误 | 各项独立观察，真实重大临床问题仍阻断相应建议 |
| SYS-031 报告按反馈写 2–4 周再评估，下一轮又因局部治疗延误被否决；源字段要求修改但报告层会恢复旧字段 | 修订任务不可执行、反馈自相矛盾 | 删除返源/仲裁；报告一次整体修订；原始证据不可变 |
| `node_gate_2` L11015 起强制 `treatment_options>=2`；旧标准示例要求精确剂量 | 结构要求诱导虚构备选或精确数字 | 允许 0/1/N 个有依据的选项，缺失状态显式 |
| Case8 根因文档：跨癌种/突变检索漂移、词面重叠误挂引用、重复来源、历史版本渲染 | 专科上下文脱离患者、来源和主张非显式绑定 | 病例约束的检索；结构化 action evidence IDs；单一报告数据源 |

ECR：指定快照的上述主运行、状态、核心审核实现已核实主要使用 EGR/SCR、患者记录溯源率；未核实用户所称 ECR 的具体定义及所有历史实现。不假设 ECR=EGR；任何名为 ECR 的现行/旧指标均不得参与 V10 路由。实施者用 `rg -in '\bECR\b|evidence_coverage_rate|evidence_coverage_ratio'` 全仓定位，记录出处、公式、使用者和处理结果；不因未找到而重新创建。

## 2. 新包与旧代码迁移清单

```text
mdt_v10/
  __init__.py
  cli.py           # argparse + new run directory
  pipeline.py      # 顺序函数、固定预算、无循环图
  models.py        # 单一输入/报告/审核 schema
  llm.py           # 模型调用、structured output、timeout、usage
  evidence.py      # query plan + tool adapters + source registry
  review.py        # deterministic checks + independent reviewer
  render.py        # JSON → HTML/Markdown，纯函数
  prompts/prepare.md
  prompts/synthesize.md
  prompts/review.md
  prompts/revise.md
  tests/
```

建议迁移表（不需要物理删除 V9；新入口不可到达）：

- `core/v9_orchestrator_graph.py`：整件废弃为新运行依赖。只从其 `MDTFinalReport` 等 class 提取医生需要的字段语义，禁止 import。
- `core/v9_state.py`、`core/revision_tracking.py`、`core/revision_review.py`、`core/revision_context.py`、`core/stable_pharmacy_revision.py`、`core/pharmacy_execution_ledger.py`、`core/local_pharmacy_patch.py`、`core/pharmacy_output_hydration.py`、`core/checkpoint_recovery.py`、`core/execution_resume.py`：不接入；不做跨轮/跨 agent identity recovery。
- `nodes/node_conflict_calculate`、`node_cross_validate`、`node_debate`、`node_orchestrator_review`、`node_evidence_audit`、`node_citation_verify`、`phase3_gates`、`core/arbitration_weights.py`：停止作为 runtime；有价值的临床规则/测试例迁移为新 reviewer 或离线测试，不复用整个 node。
- `core/audit_identity.py`、`core/audit_reuse.py`、`skills/evidence_reliability/scripts/{binding,handoff,identity,report,section_snapshot}.py`：不接入。保留底层执行原文/来源的能力，不继承旧 claim 谱系、repair、cache 策略。
- `skills/clinical_evidence_retrieval/scripts/`、`skills/full_pdf_evidence/scripts/`、`skills/molecular_evidence_tools/scripts/api_tools.py`、`core/shared_tools/*`、本地指南/证据库：优先复用经独立 smoke test 的底层检索/读取函数。若 wrapper 依赖 V9 context，提取最小纯函数或窄 adapter，保留来源权限、时间边界、SSL 验证和不泄露患者身份。仅使用真实读取到的证据。
- `utils/llm_factory.py`：仅复用干净的 provider/client 创建与真实 usage 读取；不要继承 agent loop/middleware。模型、温度、超时可配置，记录实际值。
- `core/safety_invariants.py`：逐规则审计语义与临床适用范围；不得把其全文 regex/关键词判断视为真实临床安全金标准。保留经医生确认、上下文可判定的 typed-action 规则；无法程序化的转 reviewer，非临床格式规则删除。具体候选见第 7 节。
- `skills_sa/*/SKILL.md` 和 `skills/universal_bm_mdt_skill/SKILL.md`：提取临床知识、检查清单、医生需求，不直接拼接旧长 prompt。明确去掉 KDP 投票、引用配额、精确剂量/必填 A/B/C、反馈权限、逐 claim 审核要求。
- `skills/universal_bm_mdt_skill/scripts/format_report.py`：可提取 HTML CSS、escape、表格风格，默认新建小 renderer，不消费 `sa_outputs`、`messages` 或旧 checkpoint。
- `schemas/mdt_report.py` 不是当前 V9 主 graph 中的实际 report schema（实际类在 graph L513–688），不得误将其直接作为 V10 contract。

## 3. 输入及数据结构

Python 先将完整病例按原始段落/行建立稳定定位 `P0001...`，保留日期、单位、原始文字；模型引用由 Python 预发的 ID，不再自己生产必须全局唯一的 exact quote。`clinical_as_of` 未提供保持 null；明确当前讨论仅基于截至输入资料的情况。不得无授权把患者身份、完整病历放入外部搜索 query。

推荐最小数据对象（Pydantic，`extra=forbid`，禁止宽泛 `dict` 承载临床决策）：

```python
class SourceSpan(BaseModel):
    id: str
    text: str
    start: int
    end: int

class PatientFact(BaseModel):
    id: str                       # Python assigned after validation
    statement: str
    source_ids: list[str]         # only P IDs; at least 1 for observed facts
    observed_at: str | None = None
    status: Literal['observed', 'uncertain', 'conflicting']

class EvidenceItem(BaseModel):
    id: str                       # Python assigned E ID
    source_type: Literal['guideline','paper','label','database']
    title: str
    locator: str                  # PMID/URL/file:page/lines
    excerpt: str                  # actually retrieved relevant passage
    publication_date: str | None = None
    retrieved_at: str
    content_sha256: str

class Action(BaseModel):
    id: str                       # Python assigns A ID on each draft
    domain: Literal['urgent','surgery','radiation','systemic','supportive','testing','followup','perioperative']
    intent: Literal['recommend','conditional','avoid','defer']
    intervention: str
    rationale: str
    urgency: Literal['urgent','routine','undetermined']
    patient_source_ids: list[str] # pre-existing P IDs; no generated F dependency
    evidence_ids: list[str]
    prerequisites: list[str]
    parameters: list[Parameter]   # dose/route/frequency/fractions etc; each item has source E IDs, unit, applicability limits
    limitations: list[str]

class DecisionGap(BaseModel):
    missing: str
    responsible_role: str
    decision_affected: str
    if_available: str             # how the result changes decision branches
```

上面 `Parameter` 必须在实现中定义，包含 name/value/unit、evidence_ids、conditions；不是完整可运行代码。参数未证实直接为空列表/不展示具体数值。`PatientFact` 的未提供信息归入 gaps 而非伪造一个 observed fact。Python 只校验 ID/位置存在，不能断言医学语义正确；独立 reviewer 检查重要事实是否与原文一致。区分患者事实、临床推断、外部知识和建议，外部证据不能代替患者病史。两个来源相同句子可以对应不同日期/位置；不要求文本全局唯一。

最终 `Report` 是唯一权威 JSON：固定章节、facts、actions、gaps、limitations、evidence refs、重要临床解释；section 采用 `assessed / unknown / not_applicable / not_assessed` + 内容。建议/参数在 `actions` 中结构化表达；正文提供综合解释和时序，Renderer 按 domain 展示相关行动，不要求章节维护 action ID，也不复制另一套执行指令。不得从 reviewer 输出直接生成新治疗。

## 4. 主链路与调用边界

```python
def run_mdt(case_input, config):
    run = initialize_run(case_input, config)    # input spans + hash, unique run dir
    prep = prepare_case(run.spans, config)       # 1 structured model call
    evidence, gaps = retrieve_once(prep, config) # bounded tools, no agent loop
    draft = synthesize(run.spans, prep, evidence, gaps) # 1 structured call
    if draft is None:
        return finalize_facts_only(run, prep, reason='generation_failed')
    audit = assess(draft, run.spans, evidence)   # deterministic + 1 independent LLM review
    if audit.has_material_issue and audit.can_revise and budget.allows_revision():
        candidate = revise_once(draft, audit.findings, run.spans, evidence) # 1 call
        if candidate is not None:
            candidate_audit = assess(candidate, run.spans, evidence)      # 1 call
            draft, audit = candidate, candidate_audit
        # revision error must not erase original findings or silently promote previous draft
    return finalize(run, draft, audit)           # deterministic; never calls model
```

伪代码省略异常处理；实现时 `prepare_case` 失败可用原病例+有限基础检索继续，无法恢复时用原文导向事实摘要；`retrieve_once` 部分失败返回 gaps；审计失败返回 `review_unavailable`。硬预算在 provider 请求前统一扣减（包括 SDK retry/repair），最终出口始终落盘。新报告不得与之前审核 hash 不一致；修订失败时不采用未审核新稿。模型无法返回可解析草稿时只允许一次结构化重试，且不额外创建模型自修复 Agent。

初始预算（工程假设，不是医学标准）：正常 3 次模型请求；需要临床修订时 5 次；所有异常重试在内单病例最多 8 次实际模型请求、最多 20 次外部/本地检索调用，默认 600s wall time（本地准备与落盘预留时间），总输入 250k tokens 或模型安全上下文上限内更小值，单次输入目标 ≤40k，必须记录截断/未检索缺口；不能截断患者关键事实后仍声称完整。先在代表病例校准，变更统一 commit/config，不按病例手调。禁止预算耗尽后调用仲裁、放宽安全、自动重复整个病例。

如果病例很长，按原始段落保留关键上下文并记录覆盖；不能在 reviewer 无法看到完整重要原文时标记 reviewed。Provider retries 必须显式控制并计数；调用并发不要造成预算竞争。

### 4.1 Prepare

一次模型调用产出病程摘要、原发癌/亚型、颅内/颅外状态、关键危险信号、关键已知与缺失事实、最多 5 个临床问题与检索 query。已知当前/既往药物及有依据的条件候选才进入药物检索。未知分子状态不等同阳性，初步影像变化不自动等同全身 PD。允许缺字段。对高风险症状/占位信号保留原文并优先传递，不能由检索计划缺项抹去。

### 4.2 Retrieve

Python 按 query plan：本地权威指南检索+读取，随后对具体未覆盖问题使用允许的 PubMed/OncoKB/药品说明书工具；局部/系统治疗、主要药学安全、必要的获益时长按病例选择。只把真正读取的正文/摘要或标签段落登记成 E items；搜索命中、PMID 指针、数据库 no_hits、API error 不是正向证据。相同规范化 query 或来源段落本 run 去重；不按 agent 复制来源。不自动重查整个文献；固定受限输入，保留候选治疗的适用条件。摘要不替代关键剂量所需的适当来源。不能获取证据就标缺口，允许讨论有条件的临床路径，不伪造证据和检索日志。若检索到较晚文献，明确历史可用性，不混进历史决策可见信息。

### 4.3 Synthesize

一位 MDT 综合者负责把患者原文、事实、证据转成医生报告；在 prompt 中列影像/肿瘤内科/分子/外科/放疗/药学的临床考虑，不模拟真实医生投票。其有权限依据真实原始材料直接形成新临床推断，无须先在某个上游 SA 中出现。不得添加新事实、新药物剂量/数值或来源；若必须补证据则写成受限建议/待核验问题。先写决策结论、条件与优先级，再写背景。不要求每节固定字数、引用条数或治疗选项数；必要时 0/1 个方案，说明原因。严禁把缺 KPS/血象等泛化为全部治疗领域不能讨论。

## 5. 医生报告（保留临床信息，删除工程负担）

| 章节 | 内容 |
|---|---|
| 执行摘要 | 核心诊疗问题、优先处理事项、总体策略、关键前提 |
| 患者与病程 | 诊断、时间线、既往治疗及获益/进展、当前功能及症状、缺失项 |
| 颅内影像/局部病情 | 病灶数量/部位/大小、占位、水肿、比较影像及局部进展判断 |
| 原发肿瘤与分子 | 原发癌、颅外控制、分子检测、必要补检及临床相关性 |
| 局部治疗 | 神外、放疗选项及选择理由、优先级、执行前提、重大风险 |
| 系统治疗 | 继续/调整/换线等选项，分子与线次匹配，疗效与 CNS 证据、药学安全、执行前提 |
| 支持治疗与围操作期 | 脑水肿、癫痫、药物相互作用、器官功能及围术期管理按适用性填写 |
| MDT 综合决策 | 首选、可行备选、为何不采用其他策略、局部/系统时序、条件分支；非真实医生共识 |
| 随访及补充信息 | 谁调取什么、为什么、何时复评、何种结果改变策略 |
| 证据与限制 | 真实引用、证据适用性、未解决问题、审阅状态 |

保留 2026-11-02 医生反馈 REQ-01/02：承认已有影像比较事实；区分正式评效和局部观察；匹配疗效时长的研究终点/人群，不能把研究中位数视为患者换药截止。无法匹配证据时明确缺口；不要凑数。原始日志单独保存，不进入医生报告；所有生成内容均标为 AI 辅助研究报告，待医生审阅。

## 6. 引用与质量指标彻底解耦

患者 P 定位与外部 E 定位两套命名空间。Python 注册来源，生成唯一显示标签（如 `[P3]`、`[1]`）；只渲染实际使用的来源，一条来源可支持多个 action。禁止 lexical overlap 自动挂引文，禁止报告/审核模型改变源原文、hash 或原始来源，禁止把 failed/no_hits 解释成正向证据。关键建议引用来自结构字段，不要求每个常识性叙述配独立 claim。source traceability ≠ entailment ≠ applicability。

诊断指标仅离线/日志观察，不进 runtime 路由：
- 报告生成率、可解析率、人工可审阅率分开计；分母为所有预先锁定输入运行（包括失败）。
- 关键患者事实正确率（独立审核，单列 omitted critical facts）；可定位率另计。
- 关键外部建议证据覆盖率 = 有可定位真实来源的应引用关键建议数 / 所有应引用关键建议数；事先按临床行动类型定义应引用范围，遗漏/撤回有价值建议另计，零分母 N/A。
- 语义支持、适用性分别报告 supported/partial/unsupported/uncertain 与 applicable/conditional/not_applicable/uncertain；未审计单列，不能计为支持。
- 重大临床错误报告比例、严重程度、错误类别；由真实医生独立评估。LLM reviewer 是筛查，不是真实金标准。
- 运行时间、真实请求、tokens、工具失败和缺失率；不再合成 CPI 或用 EGR/SCR/ECR 0.85 作为发布门槛。

现有 `docs/skills/clinical_expert_review/QUANTITATIVE_METRICS_GUIDE.md` 的 PTR 采用来源类型权重（PubMed 1、guideline/local 0.8 等），把来源类型与可追溯性混合；不继承为 V10 发布指标。旧 CER 等评分可保留历史对照，未经真实临床验证不当作自动临床合格证。

## 7. 安全审阅（无递归）

确定性检查：schema、唯一 ID、有效引用、时间边界、患者身份/来源不串案；所有高风险具体参数必须具备真实来源且适用条件具备或明确尚待确认；检查 typed actions 中可以确定的数值/单位、规则条件，避免历史/排除方案被当成推荐。不能从文字含某药名或某标签就推断推荐、安全或突变阳性。明确区分 `not_assessed` 与 `passed`。

旧 `SI-001/004/006` 中绝对禁止/必须用药类判断依赖癌种、变异、治疗背景和例外条件，需医生确认规则范围后才允许做硬规则；不要用任意 KRAS 词面作跨癌种判断。SI-002/003/008 数值规则需明确分割/总量/剂量单位及临床适用性；SI-005 急症信号应重点审核是否及时专科评估和合理局部治疗讨论，不能因引用格式问题跳过。SI-007/009/010 药学与分子证据/执行前提转为具体 action 条件检查及临床审阅；SI-011–015 适用性/完整性作为提醒或审阅项目，禁止把关键词存在当通过。旧规则在医生确认之前保守地做风险提示并要求独立审阅；不是删除高风险安全能力。

独立 reviewer 一次读取最终草稿、原病例重要上下文、对应 evidence 原文；输出结构化 findings，每条 `severity`（critical/major/minor）、`category`（patient_fact/evidence/applicability/clinical_safety/omission/contradiction）、`target`（action id 或 section）、`description`、`supporting_ids`、`repairable_with_current_sources`、`required_change`。审阅重点是实际诊疗问题、局部紧急性、给药/放疗/操作风险、患者事实与临床适用性；不能靠汇总分代替逐问题判断。无需枚举每个低风险句子，无自由仲裁权限。

有实质性问题且不存在确定性不可修复错误时，允许一次修订：用已有来源纠错，或撤回缺证据主张并保留必要未解决问题；不增加 retrieval loop，不返源、不使用旧审核缓存。所有修订稿必须重新确定性检查与独立审核一次。未解决 critical/major 或 reviewer 不可用时，原稿保存在受限内部目录，医生可见的默认报告应采用确定性 facts-only/受限版：原病例事实、已经确认的关键危险提示、待核查问题、需要临床人员决策的条件；移除未获安全核查或被否决的治疗指令及其依赖内容，不能把建议悄悄降级成 conditional 继续展示。没有可验证的急症信息时不要伪造；对已识别高风险情况不隐去紧急专科人工评估提示。若无法安全分离受影响内容，则显示整个决策部分不可用。

## 8. 运行和发布状态

保持两个独立字段：`execution_status = completed | partial | failed`；`review_status = reviewed_no_material_findings | reviewed_with_minor_findings | unresolved_material_findings | review_unavailable | not_generated`。再提供布尔 `decision_report_available` 与 `clinical_approval=false`（永远是研究系统；只有外部真实医生独立审批才有临床批准，不由运行修改）。审核完成无重大问题只是自动审阅未发现，不代表医学正确。CLI 退出码区分 0=完整且已自动审核无重大问题，2=受限报告/审核未闭合，1=无法产物或不可恢复工程故障。每种状态落 `run.json`；完整报告 `report.json/html/md`；受限版 `report.json/html/md` 明确标题与限制、内部原稿另存且不作为默认医生版；全部原始日志仅内部。

单 run 目录下只需 `run.json`（输入 hash、commit、模型/config、阶段状态、调用量）、`facts.json`、`evidence.json`、`draft.json`（内部）、`review.json`、`report.json/md/html`。可保留各次实际审核和草稿版本的内部文件。落盘原子替换；所有报告渲染自同一最终 JSON；不依赖跨运行 checkpoint 或 SQLite 恢复。故障后可新建 run 用同一输入重跑，不混合旧版本。

## 9. 实施顺序与强制验收

M0（一个 commit）：新分支、依赖/退出旧链路说明、实现模型与 renderer、基于 synthetic case + fake LLM/tool 实现端到端。新测试不得导入旧 graph，运行 `python -m mdt_v10.cli -f ... --out ...`。静态检查 imports；故障注入测试包含 provider timeout、空证据、错误结构、审阅失败、写盘失败、错误 source ID、预算耗尽。所有状态正确且不误报通过。

M1（一个 commit）：接真实 model/provider 与本地指南检索，固定输入和模型配置；用最小样例真实调用检查接口/证据定位、模型调用数量与时间。联网工具失败不应阻断事实摘要，不得关闭 TLS，不得将 patient identifiers 放到搜索参数。

M2（一个 commit）：真实病例 Case8（沿用确切 input hash 及患者标识映射，不把 Set1/Set2 的 Case8 当同一病例），再加 Case19/20/21/38 和至少一个此前普通成功病例；本地实际存在的病例按 manifest 确认。Case8 连续独立 3 runs 固定相同配置；同批至少跑一个 held-out 病例不针对它调 prompt。报告/审阅状态分开汇报。旧版完整可比报告如本地已有则离线比较；不要再花一小时重跑旧版或冒充对照。病例不得上传到 GitHub，发布合规脱敏示例、运行汇总和文件 hash；临床产物留在授权环境。

M3（医生审阅）：以真实医生盲审对比 V9 saved report 与 V10 报告；每例记录正确患者事实、合理首选/备选、重大错误、局部/系统时序、具体执行前提、证据适用性、可读性、无意义保守/遗漏。若受限报告只是空洞模板则不计有用报告。预先登记病例清单、分母、审阅标准；不要以 3 次同病例代替临床验证。

初始工程验收：合成异常测试全通过；真实代表病例不无限循环/不串案/不捏造来源；预算遵守且所有 run 都有可解释终态；对至少具备足够原始资料的常规病例输出完整可审核报告。Case8 真实风险依医生审阅，不要求其 Gate 分数。初始临床验收目标（需医生批准）：关键事实无重大错误、无未解决重大不安全建议、合理决策覆盖、不用 facts-only fallback 冒充完成。不得以小样本零错误宣称临床安全已证实。任何失败要记录，不为追求完成率隐去不良结果。

## 10. 交付给外部审查者

在新分支提交 `docs/v10/IMPLEMENTATION_RECEIPT.md`，只写：基准与实际 commit、运行链路/依赖证据、保留/删除模块、schema 与 prompt 路径、测试命令及退出码、所有病例 run 结果（含失败）、请求/耗时/用量、已知临床限制、实际修改和未实现事项。GitHub 不提交病历、患者 ID、原始 trace、API key；只提交脱敏且经授权材料。完成每个 milestone push 后提供完整 SHA 和分支链接。外部审查以该 SHA 读取源码，不依赖长篇自述。

禁止：再次追逐 V9 gate；新建 evidence v2/handoff v4/仲裁 v2/identity v3；将旧 2000+ 单测通过当成新系统成功；将模型审阅当医生金标准；仅为通过指标删掉必要临床信息；未经实际运行标记 live pass。新增 specialist 独立 Agent 必须在最小链路稳定后通过同病例盲审/消融证明净临床价值，才考虑加入；不预先恢复六七个专科 Agent。

## 11. 审查来源与边界

- `docs/v9/SYSTEM_RELIABILITY_WORKLOG.md` SYS-028–032
- `docs/v9/MINIMAL_EVIDENCE_AUDIT_PLAN.md`
- `docs/v9/CASE8_E2E_ROOT_CAUSE_NOTES.md`
- `docs/v9/requirements/20261102_clinical_actionability.md`
- `core/v9_orchestrator_graph.py` L513–688, L3844–4008, L10933–11100, L12156–12306
- `core/v9_state.py`; `core/safety_invariants.py`; `skills/evidence_reliability/scripts/report.py`
- `skills/universal_bm_mdt_skill/SKILL.md` 与 `examples/standard_mdt_report_format.md`
- `docs/skills/clinical_expert_review/QUANTITATIVE_METRICS_GUIDE.md`; `docs/v9/DOCTOR_REVIEW_PACKAGE_README.md`

本 contract 基于对指定 GitHub 快照中关键代码与台账的静态审查；未运行仓库、未直接获得受 gitignore 保护的真实病例输入/报告/模型完整 trace；台账中的运行结果是其记录，不是本人复现。新架构、目录、模型/工具预算和验收顺序为本次建议，需开发者实际校验工具接口与医生确认临床规则；不是现有代码已实现的事实。没有向远端写入任何文件或修改分支。
