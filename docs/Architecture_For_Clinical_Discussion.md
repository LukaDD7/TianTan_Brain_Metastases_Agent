# TiantanBM MDT Agent v7.0 — 架构总览 & 方法学讨论稿

> **目的**: 为与神外/放疗/内科/分子病理多学科专家共同评审而准备的"系统-方法学双视图"文档。  
> **使用方式**: 第 1-4 节面向所有读者；第 5-8 节面向研究/论文路径讨论；第 9-10 节是会议讨论时直接逐项过的"决策清单"。  
> **版本基线**: v7.0 (2026-04-26 freeze) — 实施基础对应 `docs/V7_Implementation_Plan.md` v1.1 + `docs/V7_Test_Plan_and_Config_Guide.md` v1.0。  
> **本稿不重复贴代码**：所有关键文件路径以行内引用方式标注，方便审稿时跳转。

---

## 0. 一句话定位

> **"我们不是在堆 Skill 的 LLM，而是在构造一个具备分诊路由、统计冲突量化、形式化安全保障、可控自进化的医疗多智能体系统。"**

落到论文叙事即：  
**"From Static Expert Rules to Self-Evolving MDT: A Memory-Augmented Multi-Agent Framework with Verifiable Evidence Grounding for Brain Metastasis Management."**

---

## 1. 系统总览（"一图看懂全流程"）

### 1.1 顶层数据流（与医生讨论时主用此图）

```mermaid
flowchart TB
    subgraph IN["输入层"]
        U["患者输入<br/>(病历 / 影像报告 / PDF)"]
    end

    subgraph TRI["Phase 0 · 分诊路由 (WS-1)"]
        T["triage-gate SA<br/>5 维特征分析"]
        T -.输出.-> TO["TriageOutput<br/>complexity ∈ {simple, moderate, complex}<br/>required_subagents 列表<br/>activate_debate / emergency_flag<br/>cancer_type_hint"]
    end

    subgraph DEL["Phase 1 · 动态委派"]
        SA1["imaging-specialist"]
        SA2["primary-oncology-specialist"]
        SA3["neurosurgery-specialist"]
        SA4["radiation-oncology-specialist"]
        SA5["molecular-pathology-specialist"]
    end

    subgraph CONS["Phase 1.5 · 一致性 + 冲突量化 (WS-2)"]
        CV["cross_agent_validator.py<br/>(5 条横向规则 CR-001~005)"]
        CC["conflict_calculator.py<br/>Cohen's κ + Kendall's W"]
    end

    subgraph DEB["Phase 1.6 · 结构化辩论 (WS-6)"]
        D["最多 2 轮 Round-Robin<br/>DebateResponse / DebateRecord"]
    end

    subgraph AUD["Phase 2 · 证据审计 (v6.0 三重)"]
        AU["evidence-auditor SA<br/>① 物理溯源<br/>② 支撑一致性<br/>③ EBM 等级校验"]
    end

    subgraph SUB["Phase 3 · 三重关卡提交"]
        G1["Gate 1<br/>Audit marker<br/>EGR ≥ 0.85"]
        G2["Gate 2<br/>Structure 9 模块"]
        G3["Gate 3<br/>15 条 Safety Invariants<br/>(WS-5)"]
    end

    subgraph EVO["进化与记忆"]
        AW["arbitration_weights.json<br/>可进化 EBM × Priority 权重"]
        EL["experience_library.jsonl<br/>多维相似检索"]
        EM["episodic.db (SQLite FTS5)<br/>跨会话语义记忆"]
        JU["LLM-as-Judge<br/>8 维度 / 40 分制"]
    end

    U --> T
    TO --> SA1 & SA2
    SA1 & SA2 --> SA3 & SA4 & SA5
    SA1 & SA2 & SA3 & SA4 & SA5 --> CV --> CC
    CC -- "complex & 冲突" --> D --> AU
    CC -- "simple/moderate 或无冲突" --> AU
    AU -- "pass=false" -.递归修正.-> SA1 & SA2 & SA3 & SA4 & SA5
    AU -- "pass=true" --> G1 --> G2 --> G3
    G3 -- "通过" --> R["MDT Report.md + safety_audit.json"]
    R --> JU
    JU --> EL
    R --> EM
    JU -. 失败模式 .-> AW
    EL -. 注入 .-> TRI
    AW -. 实时读取 .-> CC
```

### 1.2 与上一代 (v6.0) 的差分

```
v6.0 (固定 6 SA)                   v7.0 (自适应 + 可量化 + 可进化)
─────────────────                   ──────────────────────────────
Orchestrator                         Triage Gate (WS-1)
  ↓                                    ↓ 动态 SA 子集
6 SA (并行)                          N 个 SA (3/5/5+Debate)
  ↓                                    ↓
Auditor (三重)                       Cross-Agent Validator (5 规则)
  ↓                                    ↓
submit_mdt_report                    Conflict Calc (κ / W)
  - audit gate                         ↓ (complex)
  - structure gate                   Structured Debate (≤2 轮)
                                       ↓
                                     Auditor (三重，保留)
                                       ↓
                                     submit_mdt_report
                                       Gate 1: audit (EGR≥0.85)
                                       Gate 2: 9 Modules
                                       Gate 3: 15 Safety Invariants
                                       ↓
                                     LLM-as-Judge → 进化信号
                                       ↓
                                     Prompt Refinement / 经验库 / 权重微调
```

> 论文贡献点排序（以审稿人视角）：  
> ① 自适应路由 + 复杂度分级（MDAgents 启发，但带 emergency_flag 与 activate_debate 双开关）  
> ② **统计化冲突量化**（κ/W 而非"有/无"二元，可作为论文核心 Figure）  
> ③ **形式化安全不变量**（15 条规则中 6 条 Critical 一票否决，对应 Safety/Trustworthy AI 叙事）  
> ④ **三要素自进化**（Prompt Refinement + Experience Library + Arbitration Weight Tuning，明确不依赖模型微调）  
> ⑤ 三层记忆架构（Working / Episodic / Semantic）  
> ⑥ 8 维度 LLM-as-Judge，可独立成为评估方法学论文。

---

## 2. SubAgent 完整矩阵（1 + 7 体系）

| # | Agent (代码标识) | 输入 | 输出 Schema | 临床决策范围 | 严格禁忌 |
|---|------------------|------|-------------|--------------|----------|
| 0 | `triage-gate` | 完整病历 | `TriageOutput` | 复杂度判定 + SA 路由 | **严禁任何临床推理** |
| 1 | `imaging-specialist` | 病历 + 影像报告 + PDF 渲染图 | `ImagingOutput` | 客观几何参数（病灶数/最大径/中线移位/水肿/出血/功能区） | 严禁"建议手术/放疗/吃药" |
| 2 | `primary-oncology-specialist` | 病历 + OncoKB + CNS DB + 药物相互作用 | `PrimaryOncologyOutput` | 原发灶状态、CNS 穿透率、治疗线、系统药物建议 | 严禁建议手术细节/放疗 Gy 数 |
| 3 | `neurosurgery-specialist` | 病历 + 影像参数 + 围手术期数据库 | `NeurosurgeryOutput` | 手术指征、入路目标、ASA、停药窗口 | 严禁建议化疗/靶向方案 |
| 4 | `radiation-oncology-specialist` | 病历 + 影像参数 + PDF 双轨验证 | `RadiationOutput` | SRS / fSRT / WBRT / HA-WBRT 选择，剂量分割，放射坏死风险 | 严禁建议手术切除范围/系统药物 |
| 5 | `molecular-pathology-specialist` | 病历 + OncoKB | `MolecularOutput` | 突变意义、OncoKB Level、补充检测建议 | 严禁建议临床方案 |
| 6 | `evidence-auditor` | 全部 SA JSON + 报告草案 | `AuditorOutput` | 三重审计（物理 / 一致 / EBM 等级）、EGR / SCR | 严禁参与临床决策 |

> **关键设计原则 — "Stay in Your Lane"（航道隔离）**  
> 每个 SA prompt 以加粗的"严禁越权"段落开头；同时通过 Pydantic Schema **结构性禁止**越权（例如内科 Schema 不含"radiation_modality"字段，物理上无法越权放疗）。  
> 这是为审稿人解释"为什么 Agent 不会开错处方"的第一道防线。

> Triage Gate 的 tool 集刻意只暴露 `read_file`，**不给** `execute` 与 `analyze_image`（参考 `interactive_main.py:782-794`），以约束其只做分诊不做检索/推理。

---

## 3. 关键模块逐项展开（含设计决策与 Standing Point）

> 每节固定结构：**做什么 / 怎么做 / 为什么这么做（Standing Point）/ 已知争议与回答**。

---

### 3.1 Triage Gate（WS-1，自适应复杂度路由）

- **做什么**：基于 5 维特征（病灶数 / 中线移位 / 原发知否 / 治疗线 / 急症标志）将病例分诊为 simple / moderate / complex 三档，决定本次召集哪些 SA、是否激活辩论、是否触发急诊优先委派 (`agents/triage_prompt.py`, `schemas/triage_schema.py`)。
- **怎么做**：作为一个轻量级 SA 被 Orchestrator 强制第一步调用（`agents/orchestrator_prompt.py:44-58`）；输出严格 Pydantic 校验；其结果直接控制后续 Phase 1 的 `task()` 委派列表。
- **Standing Point**：
  - 反对"全员 MDT 平均消耗"的暴力做法 — 它在 token / 时间 / 信噪比上都不可持续。
  - 复杂度路由是一个**可消融的开关** (`config.TRIAGE_ENABLED`)，进入论文的 Ablation。
  - 我们**坚持把 Triage 做成 LLM SA 而非规则引擎**：理由是早期病历常含混合、隐含描述，规则覆盖率低；用 SA 能保留"为什么这样分诊"的可解释 rationale 字段。
- **争议与回答**：
  - **Q**: simple 病例只用 3 SA，会不会漏掉分子病理的关键检测？  
    **A**: simple 的判定包含"已知靶点 + 一线"前置条件。若靶点不明确，已经会被路由到 moderate。Triage prompt 中 simple 的 5 项是 AND 条件，路由门槛很高。
  - **Q**: 急诊路径 `emergency_flag` 与 complexity 的关系？  
    **A**: emergency 是正交开关——任何复杂度等级都可能有 emergency；触发后立即先委派神外，不影响后续 SA 的并行编排。

---

### 3.2 5 个标准 KDP 与冲突量化（WS-2，论文核心 Figure 之一）

- **做什么**：用 5 个标准 Key Decision Point 把"专家间分歧"从定性变成可统计的向量：  
  `local_therapy_modality / surgery_indication / systemic_therapy_class / treatment_urgency / molecular_testing_need` (`schemas/conflict_schema.py:18-44`)。每个 SA 在其输出 Schema 内的 `kdp_votes` 字段对相关 KDP 投票（含 `chosen_option`, `confidence`, `evidence_level`, `rationale_summary`）。
- **怎么做**：Phase 1.5 由 Orchestrator 把全部 SA 的投票合并为 votes JSON，写入沙盒后调用 `tools/conflict_calculator.py`，计算：
  - **成对 Cohen's κ**：忽略弃权（"Not_Applicable"）后的真实分歧 (`tools/conflict_calculator.py:49-81`)
  - **Kendall's W 近似**：分类变量场景下用各 KDP 一致率均值近似（论文中如实标注为 "approximation"）
  - **冲突分类学**：5 类 (`Modality / Dose / Sequencing / Urgency / Evidence_Level`) + Conflict Heatmap 摘要
- **Standing Point**：
  - 我们**接受 W 是分类变量的近似**，并在论文 Methods 公开声明。这是相比"完全不做量化"的纯增量。
  - 投票而非自然语言 — 关键在于**先固定 KDP 维度**：5 个 KDP 不能多不能少，否则后续进化轮次的横向比较被破坏。需要医生在本次会议**确认这 5 个 KDP 的临床完备性**。
  - 每条投票必须带 `evidence_level`，把"医生开口讲" 变成"开口讲且必须挂证据等级"，自然驱动后续仲裁。
- **争议与回答**：
  - **Q**: 5 个 KDP 是否覆盖所有临床决策？  
    **A**: 不完全；但**可扩展**。新增 KDP 只需在 `STANDARD_KDP_IDS` 列表与每个 SA Schema 描述中追加。**新增 KDP 必须经历完整 R0→R3 重测**，否则历史指标不可比。
  - **Q**: 弃权（"Not_Applicable"）会不会被滥用让 κ 虚高？  
    **A**: 已在 `cohens_kappa()` 中显式过滤；同时论文里报告"参与投票的有效 Agent 数"避免误读。

---

### 3.3 Cross-Agent Consistency Validator（横向一致性，5 条硬规则）

- **做什么**：Phase 1.5 Step A，用纯 Python 检查 SA 输出之间的逻辑一致性 (`tools/cross_agent_validator.py`)：
  - CR-001 病灶数一致；CR-002 急诊手术与 WBRT 互斥；CR-003 治疗线一致；CR-004 突变-药物逻辑一致；CR-005 中线移位时神外必须 emergency。
- **怎么做**：返回 `violations_count`，CR-002 / CR-005 触发**强制再委派**而非"软提示"。
- **Standing Point**：与 Auditor 互补——Auditor 管"引用真不真"（纵向），Validator 管"专科之间能不能自洽"（横向）。两者均独立可关闭，分别进入 Ablation。

---

### 3.4 Structured Debate（WS-6，复杂病例的 1-2 轮辩论）

- **做什么**：当 `activate_debate=true`（complex 病例）且检测到 KDP 冲突时，逐 KDP 启动最多 2 轮 Round-Robin 辩论 (`agents/orchestrator_prompt.py:101-126`)。
- **怎么做**：Orchestrator 在 task() 中传入对方立场 + 理由，要求 SA 输出 `DebateResponse` (含 `revised_position` / `rebuttal_claims` / `concession_points` / `final_confidence`)。Round 1 后若任一方被说服直接收敛；否则 Round 2 + EBM 仲裁强制收敛。所有过程进入报告 Module 5 的 `debate_log`。
- **Standing Point**：
  - **Deep Agents 框架下 SA 不能直接对话** —— Debate 通过 Orchestrator 中转，是一种"伪辩论"但**有完整的可追溯文本**，对审稿人解释"如何避免群体失能"非常关键。
  - 限制 ≤ 2 轮，是为了**控制 token 与时间**，且符合临床真实 MDT 的会议节奏。
- **争议与回答**：
  - **Q**: 万一 SA 反复嘴硬怎么办？  
    **A**: Round 2 强制按 `Selection_Priority = EBM_Score × Priority_Weight` 公式裁决；Orchestrator 不允许跳过裁决步骤。这是"软辩论 + 硬终局"的设计。

---

### 3.5 Evidence Auditor（v6.0 沿用，三重审计）

- **做什么**：物理溯源（PMID/OncoKB/Local 文件存在性）+ 支撑一致性（文献结论是否真的支持声明）+ EBM 等级校验 (`agents/auditor_prompt.py`)。
- **关键阈值**：EGR ≥ 0.85，SCR ≥ 0.90，否则 `pass_threshold=false` 触发递归修正（最大 `AUDITOR_MAX_RETRY` 次）。
- **Standing Point**：这是 v6.0 的成熟模块，本次升级**不动**，但与 v7.0 的 Safety Invariants 形成"证据真伪 (审计) × 安全规则 (规则) × 横向一致 (validator)" 三道独立护栏，均可单独消融。

---

### 3.6 形式化安全不变量（WS-5，15 条规则）

- **做什么**：将"严禁 KRAS+抗 EGFR"、"SRS ≤ 24Gy"、"T790M 阳性禁用一/二代 TKI"等临床红线编码成可执行规则 (`core/safety_invariants.py`)，分 6 Critical / 4 Major / 5 Minor 三档。
- **怎么做**：`submit_mdt_report` 的 **Gate 3** 直接调用 `run_safety_check()`；任意 Critical 违规 → `SUBMISSION BLOCKED` 并附 remediation 引导（`interactive_main.py:602-618`）。每份提交报告同时落盘 `*_safety_audit.json` 审计日志。
- **Standing Point**：
  - **Safety Invariants 是论文中"可信医疗 AI"叙事的物理实体**——不是 prompt 里写"请注意安全"，而是确定性 Python 规则。
  - 15 条只是基线，**新规则的加入必须经临床专家会议批准**，并附 evidence reference + remediation。
  - **设计上不要求"穷尽"**——而是把"已知会致命的"全部覆盖；论文 Limitation 中诚实写出"未覆盖的 failure mode 由 Auditor + Major/Minor 警告兜底"。
- **争议与回答**：
  - **Q**: 如何避免规则误杀（false positive）？  
    **A**: Critical 才阻止提交；Major 仅警告需医生核查；Minor 只记录。同时所有规则的正则带"上下文豁免"（如 SI-001 当报告明确写"排除/禁止"时不触发）。
  - **Q**: 谁维护这 15 条？  
    **A**: 维护责任建议落到"指南责任人"——本次会议需要确定每条规则的临床 owner（见 §9 决策清单）。

---

### 3.7 自进化引擎（WS-7，论文核心创新点）

> **核心论点**: "进化不需要模型微调。qwen3.6-plus 始终通过 API 调用，进化改变的是 Prompt 文本 / Context 注入 / 规则参数。"

#### 三要素

1. **Prompt Refinement (R1)**  
   - 触发：R0 完成后 EGR < 0.85 或 ESR < 30/40 的 Case  
   - 主体：开发者 + LLM 辅助分析（**人在回路**，避免 prompt 自动重写带来的不可控漂移）  
   - 操作：基于失败模式分类，修改对应 SA 的 `*_prompt.py`，每次只动一个 SA + git tag  
   - 防过拟合：每次只新增"强制规则 / 输出示例 / 警告强调"三类内容，禁止动核心角色定义  
2. **Experience Library (R2)**  
   - 形式：JSONL（`workspace/evolution/experience_library.jsonl`），每条 Case 一行 (`core/experience_library.py:33-90`)  
   - 索引：4 维加权打分（cancer_type +4 / mutation +3 / treatment_line +2 / complexity +1），高质量 (ESR≥30) 优先  
   - 注入位置：每个 Case 启动前由批处理脚本将检索结果格式化为 user message 头部前缀，**不污染 system prompt**  
3. **Arbitration Weight Tuning (R3)**  
   - 形式：JSON 配置 (`workspace/evolution/arbitration_weights.json`)，运行时由 `compute_selection_priority()` 实时读取  
   - 阻尼：`damping=0.05` 单次调整 ≤ 5%（防过拟合单 Case）；连续 ≤ 3 次同一因子后必须验证 5 例历史 Case  
   - 触发：发现某类冲突被系统性裁错（专家与系统 ≥ 3 次不一致）

#### 增量消融设计

| 轮次 | 进化机制 | 改动 | 论文 Figure |
|:----:|:---------|:-----|:----:|
| R0 | 无 | 56 例基线测量 | baseline |
| R1 | + Prompt Refinement | `*_prompt.py` git tag | Δ vs R0 |
| R2 | + Experience Library | `experience_library.jsonl` 填充 | Δ vs R1 |
| R3 | + Weight Tuning | `arbitration_weights.json` 微调 | Δ vs R2 |

> X 轴 = Round (0/1/2/3)，Y 轴 = 各指标，多条折线 → 边际贡献清晰可见。

#### Standing Point（Self-Evolution 的方法学立场）

- **Why three mechanisms, not one**：单点进化（如只调 prompt）容易把所有改进归到 LLM 层面，无法支持"Multi-Agent 自身有结构性优势"的 narrative。三要素覆盖了**符号层（prompt）+ 上下文层（context）+ 决策层（weights）**三个不同 abstraction。
- **Why not RLHF / fine-tuning**：本项目刻意避开模型微调，理由是：(1) 临床 Case 数量级根本不够支撑可信 fine-tune；(2) 失去对 base model 升级的兼容性；(3) 难以审计变化。我们用"外部参数 + 阻尼微调 + git tag 全程可追溯"换取**可解释、可回滚、可向监管解释**。
- **Why human-in-the-loop**：Prompt Refinement 不自动化，是因为医疗领域对"系统自己改自己"的容忍度极低，需要保留 git diff 的可审计路径。

#### 已知限制

- 三要素之间不正交：调权重也可能让原本好的 Case 变坏——必须配合 R3 阶段的 5 例历史 Case 回归。
- Experience Library 在 < 50 例时检索质量不稳——R0 必须达到 ≥ 56 例才能进入 R2。

---

### 3.8 三层记忆架构

```
Layer 1 · Working Memory   ←  单次会话的 SkillContext + InMemoryStore (LangGraph)
Layer 2 · Episodic Memory  ←  workspace/memory/episodic.db (SQLite FTS5)，分 (cancer_type, complexity, round) 三维管理
Layer 3 · Semantic Memory  ←  workspace/evolution/distilled_insights.json + 经验库聚合洞察
```

- **Episodic** (`core/episodic_memory.py`)：每个 Case 完成后写入；FTS5 支持全文检索；3 维分类摘要可在论文中作为 Coverage Map。
- **Semantic** (`core/experience_library.py:209-239`)：跨 Case 提炼的"distilled insights"按癌种聚类，注入对应癌种的下次 Case context。
- **Standing Point**：当前**不引入向量 / Embedding**——理由见 `docs/V7_Test_Plan_and_Config_Guide.md` §0.3：在 < 500 例规模下，结构化匹配 + FTS5 已足够；引入 embedding 只会增加复杂度而不增加召回。**v8.0 才考虑向量化**。

---

### 3.9 LLM-as-Judge 评估管线（WS-3）

- **做什么**：8 维度 × 5 分制（D1 指南 / D2 引用 / D3 安全 / D4 冲突处理 / D5 不确定性 / D6 个体化 / D7 可操作性 / D8 一致性，详见 `evaluation/llm_as_judge.py:39-135`），总分 40。
- **怎么做**：Primary Judge (qwen3.6-plus, 与 Orchestrator 同款 — 用于"自评偏差"测量) + 可选 Secondary (任意 OpenAI 兼容 API)；多模型聚合取均值，标准差 > 1.5 标记 high_disagreement。
- **进化信号**：`generate_evolution_signals()` 自动找出最弱 3 维 → 映射到对应 SA → 输出 R1 阶段的 Prompt Refinement 目标 (`evaluation/llm_as_judge.py:419-493`)。
- **Standing Point**：
  - **不要求 Judge 是"金标准"**，只要求"独立 + 可重现"。最终金标准仍是 §6 的人工专家评分。
  - 同款 Judge 用于度量自我评估偏差（self-eval bias）；为论文提供"我们诚实测量了 LLM 自评不可信度"的方法学坦白。

---

## 4. 一例 Case 的完整生命周期（数据流时序）

```mermaid
sequenceDiagram
    autonumber
    participant U as 用户
    participant O as Orchestrator
    participant TG as triage-gate
    participant IM as imaging
    participant PO as primary-onc
    participant NS as neurosurgery
    participant RO as radiation
    participant MP as molecular
    participant CV as cross_agent_validator
    participant CC as conflict_calculator
    participant DE as Debate (loop)
    participant AU as evidence-auditor
    participant SR as submit_mdt_report

    U->>O: 病历文本 / 影像报告
    O->>TG: task(triage-gate)
    TG-->>O: TriageOutput (complexity / required_subagents / activate_debate / emergency_flag)
    Note over O: 若 emergency_flag=true,先委派 NS

    par Phase 1 委派 (按 required_subagents)
        O->>IM: task(imaging)
        O->>PO: task(primary-onc)
    end
    IM-->>O: ImagingOutput + kdp_votes
    PO-->>O: PrimaryOncologyOutput + kdp_votes

    par 第二批并行
        O->>NS: task(neurosurgery)
        O->>RO: task(radiation)
        O->>MP: task(molecular)
    end
    NS-->>O: NeurosurgeryOutput + kdp_votes
    RO-->>O: RadiationOutput + kdp_votes
    MP-->>O: MolecularOutput + kdp_votes

    O->>CV: execute(cross_agent_validator.py)
    CV-->>O: CR-001~005 检查结果
    Note over O: CR-002 / CR-005 一旦违规,立即重新委派

    O->>CC: execute(conflict_calculator.py)
    CC-->>O: AgreementMatrix (κ / W / 冲突列表)

    alt activate_debate && total_conflicts>0
        loop ≤ 2 轮
            O->>DE: task(Agent_A) + Agent_B 立场
            DE-->>O: DebateResponse_A
            O->>DE: task(Agent_B) + Agent_A 立场
            DE-->>O: DebateResponse_B
            Note over O: 若一方 revised_position!=null → 收敛
        end
    end

    O->>AU: task(evidence-auditor)
    AU-->>O: EGR / SCR / pass_threshold
    alt pass_threshold=false 且未达 max_retry
        O->>IM: 重新检索 (示例)
        Note over O: 闭环递归,直到 pass=true 或耗尽重试
    end

    O->>SR: submit_mdt_report(patient_id, content)
    Note over SR: Gate1 audit · Gate2 9模块 · Gate3 15安全规则
    SR-->>U: 最终 Report.md + safety_audit.json
```

---

## 5. 数据资产 & 当前状态

- **Set-1**: 10 例（`patient_input/Set-1/`）— 已用于 v6.0 baseline 基础测试。
- **Set-2 (0402)**: 46 例（`patient_input/Set-2，0402/`，含部分 V2/V3/V4 重写版本作为压力测试）。
- **指南**: `Guidelines/` 下 NCCN_CNS / ASCO_SNO_ASTRO_Brain_Metastases / 中文脑转诊疗指南 / 指南补充 — 本次议题需确认锚定版本（见 §9 决策清单）。
- **多中心数据**: 接入中（待医生提供具体合作单位、IRB 状态、数据规模）。

---

## 6. 评估方法学（Standing Point — 必须与医生先达成的方法学共识）

### 6.1 评估金字塔

```
                           ┌─────────────────────────────┐
                           │ Tier 4: 真实临床嵌入研究     │  ← 论文 Discussion / 后续基金
                           │ (前瞻入组、医生 review、采纳率) │
                           ├─────────────────────────────┤
                           │ Tier 3: 头对头比较           │  ← 论文 Results 主图
                           │ (vs 单 LLM / RAG-only / 真实 MDT) │
                           ├─────────────────────────────┤
                           │ Tier 2: 专家结构化评分       │  ← 论文 Methods 核心 (盲法 + ICC)
                           │ (3-5 名专家, 8 维度 Rubric)  │
                           ├─────────────────────────────┤
                           │ Tier 1: 全自动指标           │  ← 论文 Tables (大规模)
                           │ EGR / SCR / Safety / κ / W   │
                           └─────────────────────────────┘
```

### 6.2 自动化指标（Tier 1，可全量计算）

| 指标 | 定义 | 来源 |
|:----|:-----|:-----|
| **EGR** Evidence Grounding Rate | 引用可物理溯源比例 | Auditor |
| **SCR** Support Consistency Rate | 引用真支撑结论比例 | Auditor |
| **PTR** Physical Traceability Rate | 文件级溯源比例 | Auditor |
| **CCR** Clinical Correctness Rate | Critical+Major 安全规则通过率 | Safety Invariants |
| **PTR (协议遵循)** | NCCN/EANO 主要推荐节点匹配率 | 自定义 grep + 规则 |
| **Kendall's W (近似)** | 多 SA 总体一致性 | conflict_calculator |
| **Cohen's κ (成对均值)** | 成对 SA 一致性 | conflict_calculator |
| **Conflict Resolution Rate** | 冲突最终被合理裁决比例 | Module 5 解析 |
| **Latency / Token** | 端到端 + 各 SA token cost | ExecutionLogger |

### 6.3 LLM-as-Judge 维度（Tier 2 自动信号 + Tier 3 人工双评）

D1 指南遵循 / D2 证据完整 / D3 安全 / D4 冲突处理 / D5 不确定性披露 / D6 个体化 / D7 可操作性 / D8 一致性 — 0~5 分；**人工评分必须双盲 + 至少 3 名评分者 + 报告 ICC 或 Krippendorff's α**。

### 6.4 Standing Point（六条不可妥协的方法学原则）

1. **金标准 ≠ 真实方案**：脑转移真实临床方案受设备/医保/患者意愿等非证据因素干扰，不直接作为 ground truth；金标准 = "脱敏报告经 ≥ 3 名独立专家评分的中位数"。
2. **盲法**：专家评分时**不能知道**报告来自 v6.0 / v7.0 / 单 LLM / 真实 MDT；建议用 hash 文件名 + 随机次序混入。
3. **同 Case 多次重复**：每个 Case **至少跑 3 次**（temperature=0.1 但 Qwen 仍非完全确定性），报告均值与 95% CI。
4. **进化轮次的可比性**：R1/R2/R3 必须用**同一批 56 Cases**，且 prompt 修改前必须 git tag —— 论文要求每条进化都能 commit-level 复现。
5. **Self-Eval Bias 必须公开度量**：Primary Judge 与 Orchestrator 同款时，需配合 Secondary Judge 报告 ICC，让审稿人知道我们诚实标注了偏差。
6. **Failure Mode Taxonomy 优先于"成功率"**：在论文 Results 必须先列"哪类 Case 失败 / 失败何在"，再展示 ΔMetric。

---

## 7. 研究问题 ↔ 实验设计 ↔ 预期结果

### 7.1 RQ 树（建议作为论文骨架）

```
RQ0  自适应 MDT 是否优于固定全员 MDT?
  ├── RQ1  分诊路由 (Triage) 在不损失质量前提下能省多少 token / 时间?
  ├── RQ2  统计冲突量化 (κ/W) 是否揭示了固定仲裁矩阵看不到的分歧模式?
  ├── RQ3  结构化辩论 (Debate) 在 complex case 上能提升多少 ESR?
  ├── RQ4  形式化安全不变量能拦截多少潜在伤害, 误杀率多少?
  └── RQ5  三要素自进化 (R0→R3) 各自的边际贡献?
RQ6  系统是否泛化到 backbone / 癌种 / 中心?
  ├── RQ6a  换一个 LLM backbone 后性能如何?
  ├── RQ6b  跨癌种 (e.g. 乳腺癌脑转移) 性能如何?
  └── RQ6c  跨机构 (多中心数据) 性能如何?
```

### 7.2 RQ × 实验方案 × 主要指标 × 预期结果

| RQ | A 方案 (基线) | B 方案 (新机制开) | 主指标 | 副指标 | 预期方向 |
|:--:|:--------------|:-------------------|:-------|:-------|:--------|
| RQ1 | TRIAGE_ENABLED=False (固定 6 SA) | TRIAGE_ENABLED=True | Token / Latency | EGR / ESR 不下降 | Token ↓ 30~50% (simple 主要受益), ESR Δ ≈ 0 |
| RQ2 | 仅 v6.0 双权矩阵 | + KDP 投票 + κ/W | Conflict Detection Recall | Conflict Resolution Rate | κ/W 揭示 ≥ 1.5× 之前未识别的隐性分歧 |
| RQ3 | activate_debate=False | activate_debate=True | ESR (D4 冲突处理维度) | overall ESR | complex 子集 D4 ↑ ≥ 0.5 分；overall ESR 与 v6 持平或略升 |
| RQ4 | Gate 3 关闭 | Gate 3 开启 (15 规则) | Critical Safety Violation Rate | False Positive 阻止率 | Critical 拦截率 100%，FP < 5% |
| RQ5 | R0 | R1 / R2 / R3 逐轮 | ESR Δ / EGR Δ | Failure Mode 分布 | R0→R1 提升最大 (Prompt)，R1→R2 中等 (Context)，R2→R3 边际 (Weight)，整体 ΔESR ≥ 4 分 |
| RQ6a | qwen3.6-plus | GPT-4o / Claude-Opus | ESR | Token cost | 性能保留 ≥ 80% (避免过度依赖单模型) |
| RQ6b | NSCLC 主体 | Breast / Melanoma 子集 | ESR | Safety Violation | 跨癌种 Δ ≤ 5 分 (与训练分布相关) |
| RQ6c | 单中心 (天坛) | 多中心 | ESR / κ | 中心-异质性 ICC | 中心间 ICC ≥ 0.6 |

### 7.3 实验执行规模建议

- **R0 baseline**: 56 Cases × 3 重复 = 168 次推理
- **R1/R2/R3**: 同样 168 次 / 轮 → 共 ~672 次推理
- **Ablation (Triage off / Debate off / Gate3 off / Auditor off)**: 每条 56×3=168 → 共 ~672 次
- **Backbone ablation**: 56 × 3 模型 × 1 重复 = 168 次
- **总预算**: ≈ 1,500 次 Orchestrator 调用，对应 ~12-15 个推理日（按 Set-2 单 Case 平均 ~10-15 min）

### 7.4 效力 (Power) 预估

- 56 例 × 3 重复 → 有效 N=168，对 ESR (1-40 区间) 检测 Δ=2 分（中等效应）的统计 power ≈ 0.85（α=0.05）。
- 若需检测 Δ=1 分（小效应），需 ≥ 100 例 真实 case → **多中心数据是必要条件**。

---

## 8. 多中心数据队列设计

### 8.1 总体 design

```
                         Multi-Center Cohort (建议命名: BMets-Multi)
   ┌─────────────────────────────────────────────────────────────────────┐
   │ Site A (天坛, anchor): n=100  → Internal Train + R0~R3 evaluation    │
   │ Site B (拟合作 #1):   n=40   → External Validation (盲)              │
   │ Site C (拟合作 #2):   n=40   → External Validation (盲)              │
   │ Site D (公开数据集):  n=20   → Public benchmark (open replicability) │
   └─────────────────────────────────────────────────────────────────────┘
                            ↓ 共 ~200 例
                            ↓ 由独立 IRB 流程脱敏后纳入
                            ↓
              ┌──────────────────────────────────────┐
              │  入组分层 (Stratification)           │
              │  ① 原发癌种: NSCLC / Breast / 其他   │
              │  ② 复杂度: simple / moderate / complex│
              │  ③ 治疗线: 0 / 1 / ≥2                │
              │  ④ 是否原发不明                      │
              └──────────────────────────────────────┘
```

### 8.2 字段最小集（multi-center 兼容）

| 维度 | 最小必备字段 | 备注 |
|:-----|:-------------|:-----|
| 基本人口学 | 年龄、性别、KPS/ECOG | KPS 缺失时按 ECOG 映射（见 prognostic_scoring_skill） |
| 原发灶 | 病理类型、组织学亚型、原发分期 | 未知原发需明确标记 "Unknown_Primary" |
| 突变检测 | NGS Panel + 关键基因（EGFR/ALK/HER2/KRAS/BRAF/T790M） | 缺检测时 Triage 自动判为 moderate+ |
| 影像 | MRI 报告（病灶数 / 最大径 / 中线移位 / 水肿 / 出血 / 位置） | 视觉双轨验证需 PDF 渲染图，建议同时提供原始 DICOM 关键 slice |
| 既往治疗 | 各治疗线方案、给药日期、最佳响应、PD 日期 | 治疗线判定的关键 |
| 当前症状 | 头痛 / 呕吐 / 意识改变 / 癫痫 / 局灶征 | emergency_flag 触发依据 |
| 真实方案 | 实际执行的 MDT 决策 + 后续疗效 | **仅用于 Discussion 描述, 不作 ground truth** |
| 专家评分 | ≥ 3 名独立专家的 8 维度评分 + Critical Error 标记 | 金标准 |

### 8.3 IRB / 伦理 / 数据治理（建议本次会议指定 owner）

- **匿名化协议**: 见 `docs/V7_Implementation_Plan.md` §3.3 ANONYMIZATION_RULES（病人ID/姓名/医院号脱敏；年龄/性别保留；日期相对化；机构代号化）。
- **多中心数据共享**: 推荐"数据不出院"模式——其他中心仅返回评分结果与脱敏摘要，原始病历留在本院。
- **审计追溯**: 每一次 Agent 输出都落盘 (`workspace/sandbox/execution_logs/`)；进化日志全 git tag 追溯。

### 8.4 多中心评估关键指标

| 维度 | 指标 | 目标值 |
|:-----|:-----|:-------|
| 一致性 | 中心间 ICC | ≥ 0.6 |
| 性能保留 | 外部中心 ESR / 内部 ESR | ≥ 0.85 |
| 安全 | Critical Violation Rate | 0% (Gate 3 必须 100% 拦截) |
| 公平 | 各癌种子集 ESR 极差 | ≤ 5 分 |

---

## 9. 与医生讨论的关键决策点清单（建议会议逐项过）

> 每条形如 "议题 — 当前状态 — 选项 — 需要医生明确的事"。会议结束前应有明确的 **owner + 截止日期**。

### A. 临床知识与规则相关

| # | 议题 | 当前状态 | 待决 |
|:-:|:-----|:--------|:-----|
| A1 | 5 个标准 KDP 是否完备 | local_therapy / surgery / systemic / urgency / molecular_testing | 是否新增"放疗时序 (与 TKI 协同)" / "随访策略" 等 KDP？*新增 KDP 一旦确定将冻结到 R3 结束* |
| A2 | 15 条 Safety Invariants 的临床 owner | 每条规则在 `core/safety_invariants.py` 已挂参考 | 每条规则指定一名医生 owner（更新责任）；新增规则需提交"规则提案模板" |
| A3 | 指南版本锚定 | 当前未限制 | 锁定 NCCN CNS 2026 v2 + EANO-ESMO 2024 + 中文专家共识 (具体哪一版?)；R0 启动前必须冻结 |
| A4 | "急诊 emergency_flag" 触发条件 | 4 条（意识 / 脑疝 / 三联征 / 脑干压迫） | 是否需要把 GCS < 一定阈值 / 痫持续状态等纳入？ |
| A5 | DS-GPA 评分必填字段缺失 fallback | prognostic_scoring_skill 已支持 | KPS 缺失但有 ECOG 时是否允许映射？映射规则（已有但需确认）|

### B. 评估与方法学

| # | 议题 | 当前状态 | 待决 |
|:-:|:-----|:--------|:-----|
| B1 | 专家评分招募 | 待启动 | 招募 3 / 5 名？哪几个学科组合？是否跨中心？ |
| B2 | 评分方式 | 8 维度 1-5 分 + Critical Error 标记 | 是否同时收 free-text comment？是否设"是否会自己照做"yes/no 主观标尺？ |
| B3 | 双盲方案 | hash 文件名 + 随机次序 | 评分平台用什么（建议: 简易 web app or REDCap）？ |
| B4 | 真实方案是否纳入对比 | 当前不作 GT | 是否作为 Tier 3 头对头中的一臂？纳入则需获得患者同意条款 |
| B5 | LLM-as-Judge 要不要换非 Qwen | 默认 Primary=qwen3.6-plus | 是否花钱开 GPT-5 / Claude Opus 4.7 作 Secondary？预算？ |

### C. 进化机制

| # | 议题 | 当前状态 | 待决 |
|:-:|:-----|:--------|:-----|
| C1 | Prompt Refinement 谁来改 | 开发者 + LLM 辅助 | 是否要求医生 review 每次 prompt diff？ |
| C2 | Experience Library 高质量阈值 | ESR ≥ 30/40 默认 | 是否需要更严（如 ≥ 32）才能进入 R2 注入？ |
| C3 | Weight Tuning 信号源 | LLM-as-Judge + 安全审计 | 是否引入医生标注偏差作为权重微调信号？ |
| C4 | 进化轮次冻结 | R0→R3 各跑同一批 56 例 | R3 之后是否开 R4 (含外部中心)？ 何时停止 |

### D. 多中心 / 数据治理

| # | 议题 | 当前状态 | 待决 |
|:-:|:-----|:--------|:-----|
| D1 | 合作中心名单 | 未定 | 选 2-3 家，需确认 IRB 通道 |
| D2 | 数据脱敏标准 | 已定义匿名化规则 | 各中心是否接受"代号化机构 / 日期相对化"？ |
| D3 | 数据存储与共享 | 未定 | 推荐"评分结果回流，原始数据留院" |
| D4 | 影像数据 | 当前主要用 PDF 报告 | 是否需要原始 DICOM？ 影像 AI 集成是否进 v8.0？ |

### E. 工程与部署

| # | 议题 | 当前状态 | 待决 |
|:-:|:-----|:--------|:-----|
| E1 | 推理预算 | 1500+ 次调用预估 | 是否有 token / API 配额上限？ |
| E2 | 推理硬件 | 服务器调用 Qwen API | 是否需要本地 / 私有部署版本（医院内网）？ |
| E3 | 报告呈现 | Markdown + safety_audit.json | 是否需要面向医生的 web UI？ |
| E4 | 时效要求 | 单 Case ~10-15 min | 是否要求"会前 24h"产出？ 影响并行度 |

---

## 10. 已知风险与限制（论文 Limitations 草稿）

1. **样本量限制**：56 例规模对 sub-group 分析（如分癌种）power 不足；多中心扩充是必要前置。
2. **金标准依赖人工评分**：专家间分歧是天然存在的，会通过 ICC 报告但无法消除。
3. **Kendall's W 是分类近似**：论文必须如实标注；不取真值是因为 KDP 的选项之间无序。
4. **指南时效性**：尽管已锚定特定版本，新指南发布后系统性能会随之偏离；对应"指南 changelog 自动更新"已列入 v8.0。
5. **LLM 不可观测性**：尽管全程 ExecutionLogger 落盘，LLM 内部决策路径仍不可完全追溯；只能通过 Auditor + Safety Invariants 反向验证。
6. **Self-Evolution 不正交**：三要素之间存在交叉影响；论文中以增量消融而非"全因子设计"呈现，需诚实声明。
7. **Triage 错分**：simple→moderate 误判会浪费 token；moderate→simple 误判会漏专科。当前没有 Triage 自身的 ground truth，建议 R0 阶段抽样人工核对。
8. **影像深度集成不足**：当前仅用 VLM 做 PDF 双轨；尚未接入分割模型自动测量病灶。
9. **跨语言**：所有 prompt 中英混用，对非中文病历的泛化未测试。
10. **模型升级风险**：Qwen 升级（3.6→3.7+）后 prompt 行为可能漂移，需要 R3 完成后跑 backbone ablation 才能回答。

---

## 11. 附录 A · 关键文件速查

| 模块 | 文件 |
|:-----|:-----|
| 入口 | `interactive_main.py` |
| Orchestrator prompt | `agents/orchestrator_prompt.py` |
| Triage prompt + schema | `agents/triage_prompt.py` / `schemas/triage_schema.py` |
| 5 个专科 prompt | `agents/{imaging,primary_oncology,neurosurgery,radiation,molecular_pathology}_prompt.py` |
| Auditor prompt | `agents/auditor_prompt.py` |
| 输出 schemas (含 KDP 投票 + 置信度) | `schemas/v6_expert_schemas.py` |
| 冲突 / 辩论 schemas | `schemas/conflict_schema.py`、`schemas/debate_schema.py` |
| MDT 报告 schema (9 模块) | `schemas/mdt_report.py` |
| 冲突计算工具 | `tools/conflict_calculator.py` |
| 跨 Agent 一致性 | `tools/cross_agent_validator.py` |
| 安全不变量 | `core/safety_invariants.py` |
| 仲裁权重 | `core/arbitration_weights.py` |
| 经验库 | `core/experience_library.py` |
| Episodic 记忆 | `core/episodic_memory.py` |
| LLM-as-Judge | `evaluation/llm_as_judge.py` |
| 部署初始化 | `scripts/setup_workspace.py` |
| 批量评测 | `scripts/run_batch_eval.py` |
| Skills (OncoKB / CNS DB / 围手术期 / 文献 / 预后评分 / MDT 模板) | `skills/*/SKILL.md` |

---

## 12. 附录 B · 工作流 Phase 一览（备查）

| Phase | 名称 | 触发条件 | 主要产物 |
|:-----:|:-----|:--------|:---------|
| 0 | Triage | 强制第一步 | TriageOutput, required_subagents |
| 0★ | Emergency 优先委派 | emergency_flag=true | NS 急诊评估 |
| 1 | Delegation | Triage 完成 | 各 SA 输出 JSON (含 kdp_votes / decision_confidence) |
| 1.5A | Cross-Agent Validation | Phase 1 完成 | CR-001~005 检查 |
| 1.5B | Conflict Quantification | 同上 | AgreementMatrix (κ / W / 冲突列表) |
| 1.6 | Structured Debate | activate_debate ∧ total_conflicts>0 | DebateRecord (≤2 轮) |
| 2 | Audit | 报告草案合成后 | EGR / SCR / pass_threshold |
| 2★ | 递归修正 | pass=false 且未达 max_retry | 重新委派对应 SA |
| 3 | Submit (三重关卡) | Phase 2 通过 | Report.md + safety_audit.json |
| 3★ | 安全拦截 | Critical Safety 违规 | SUBMISSION BLOCKED + remediation |
| 后处理 | LLM-as-Judge | 报告落盘后 | judge.json + 进化信号 |
| 后处理 | Experience Library 写入 | Judge 完成 | experience_library.jsonl 追加 |
| 后处理 | Episodic Memory 写入 | 同上 | episodic.db |

---

> **最后**：本稿与 `docs/V7_Implementation_Plan.md` (实施细节) 与 `docs/V7_Test_Plan_and_Config_Guide.md` (测试与配置) 配套使用。会议中如出现"应该新增 / 应该修改"的临床决定，**请直接在第 9 节决策清单旁标注 owner + deadline**，结束后由开发组转化为 PR + git tag。
