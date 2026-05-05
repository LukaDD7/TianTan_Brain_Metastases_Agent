# TianTan Brain Metastases MDT Agent — AI 协作与开发协议

> **版本**: v8.1
> **更新**: 2026-05-04
> **宣言**: *"We build an intellectual Agent, not an LLM with skills."*

本项目致力于打造具备**自适应路由、统计冲突量化、形式化安全保障、自进化能力、视觉证据结晶化**的医疗多智能体系统，面向 Nature Medicine 等顶级期刊。

---

## 1. 架构总览 (v8.0 Adaptive MDT + Multi-Model + KG)

```
用户输入（病历/影像报告）
       │
       ▼
┌─────────────────────────────────────────────────────────────┐
│  Triage Gate (分诊门)  ←── WS-1                             │
│  输出: complexity(simple/moderate/complex) + required_SAs   │
└───────────────────────┬─────────────────────────────────────┘
                        │ Dynamic Routing
          ┌─────────────┼─────────────┐
          ▼             ▼             ▼
     [3 SA subset] [5 SA subset] [All 5 SA + Debate]
          │                         (SA 自证: verified=T/F)
          ▼
┌─────────────────────────────────────────────────────────────┐
│  Phase 1.5: Cross-Agent Validator + Conflict Calculator     │
│  → Cohen's κ (pairwise) + Kendall's W (overall)            │
└───────────────────────┬─────────────────────────────────────┘
                        │ if conflicts && complex
                        ▼
              [Structured Debate ←── WS-6]
                        │
                        ▼
┌─────────────────────────────────────────────────────────────┐
│  Phase 2: Plan A 分层审计 (v8.1)                            │
│  Step 2.1: 按 verified 分类引用                              │
│  Step 2.2: 预审仅验证 verified=false 的引用 (物理溯源)        │
│  Step 2.3: 修正失败引用 → 重新委派 SA                        │
│  Step 2.4: 合成 9 模块报告草案                                │
│  Step 2.5: Auditor 抽检 (跳过 verified=true, 10-20%抽检)     │
└───────────────────────┬─────────────────────────────────────┘
                        │
                        ▼
┌─────────────────────────────────────────────────────────────┐
│  submit_mdt_report: 三重关卡                                 │
│  Gate 1: Audit marker   Gate 2: Structure   Gate 3: Safety  │
│          (EGR≥0.85)     (9 Modules)         (15 Invariants) │
└─────────────────────────────────────────────────────────────┘
```

---

## 2. SubAgent 完整矩阵 (v7.1: 1+7 体系)

| # | Agent | 名称 | 标准输出 Schema | 核心职责 | 工具预算 | 图片预算 |
|:--|:------|:-----|:----------------|:---------|:--------:|:--------:|
| 0 | **triage-gate** | 分诊门 | `TriageOutput` | 病例复杂度分级 + SA 动态路由 | 5 | 0 |
| 1 | **imaging-specialist** | 神经影像专家 | `ImagingOutput` | 客观几何参数提取（病灶数/大小/中线移位）| 15 | 3 |
| 2 | **primary-oncology-specialist** | 原发系统专家 | `PrimaryOncologyOutput` | 原发灶状态 + CNS 穿透率 + 治疗线 | 25 | 0 |
| 3 | **neurosurgery-specialist** | 神经外科专家 | `NeurosurgeryOutput` | 手术指征 + 围手术期风险 | 15 | 3 |
| 4 | **radiation-oncology-specialist** | 放疗科专家 | `RadiationOutput` | SRS/WBRT 方案 + 双轨剂量验证 | 20 | 3 |
| 5 | **molecular-pathology-specialist** | 分子病理专家 | `MolecularOutput` | OncoKB 证据解读 + 检测建议 | 15 | 0 |
| 6 | **evidence-auditor** | 证据审计专家 | `AuditorOutput` | 三重审计 (物理/支撑一致/EBM等级) | 30 | 3 |

> Triage Gate 始终被 Orchestrator 首先调用。其余 SA 仅在 `required_subagents` 列表中时被激活。

---

## 3. v8.0 核心创新点 (论文贡献点)

### 3.1 WS-1: 自适应复杂度路由 (Triage Gate)
- **文件**: `agents/triage_prompt.py`, `schemas/triage_schema.py`
- **机制**: 5维特征分析（病灶数/中线移位/原发知否/治疗线/急症标志）→ simple/moderate/complex 三级路由
- **价值**: 避免 simple 病例过度激活 SA（节约 token/时间），complex 病例激活 Debate

### 3.2 WS-2: 统计冲突量化 (Conflict Quantification)
- **文件**: `schemas/conflict_schema.py`, `tools/conflict_calculator.py`
- **机制**: 每个 SA 对 5 个标准 KDP (Key Decision Points) 投票 → 计算 Cohen's κ (成对) + Kendall's W (整体)
- **价值**: 冲突不再是"有/无"二元，而是统计量化的连续值，可作为论文核心指标

### 3.3 WS-3: LLM-as-Judge 评估管线
- **文件**: `evaluation/llm_as_judge.py`
- **机制**: 8维度40分制 Rubric（D1指南遵循~D8内部一致性），支持多模型聚合
- **价值**: 提供自动化评估信号，驱动 R1-R3 进化迭代

### 3.4 WS-4: 不确定性量化 (Uncertainty Quantification)
- **文件**: `schemas/v6_expert_schemas.py` (CitedClaim 扩展)
- **机制**: `CitedClaim.confidence` (0-1) + `uncertainty_type` (epistemic/aleatoric) + 决策级 `decision_confidence`
- **价值**: 实现声明级不确定性的精细化表达

### 3.5 WS-5: 形式化安全不变量 (Safety Invariants)
- **文件**: `core/safety_invariants.py`
- **机制**: 15条规则（6 Critical / 4 Major / 5 Minor），Critical 一票否决提交
- **关键规则**: SI-001 (KRAS+抗EGFR), SI-002 (SRS≤24Gy), SI-006 (T790M→奥希替尼)

### 3.6 WS-6: 结构化辩论协议 (Structured Debate)
- **文件**: `schemas/conflict_schema.py` (DebateRecord/DebateResponse)
- **机制**: complex 病例触发最多 2 轮 Round-Robin 辩论，持反对意见的 SA 互发 rebuttal
- **价值**: 透明化冲突解决过程，可追溯

### 3.7 WS-7: 三要素自进化引擎 (Self-Evolution)
- **文件**: `core/arbitration_weights.py`, `core/experience_library.py`
- **机制三要素**:
  1. **Prompt Refinement** — 基于 R0 失败 Case 分析，修改 SA prompt 文件
  2. **Experience Library** — JSONL 存储历史 Case，检索相似经验注入 Orchestrator context
  3. **Arbitration Weight Tuning** — JSON 配置可进化仲裁权重，开发者通过 `adjust_weight()` 微调
- **进化不需要模型微调**: qwen3.6-plus 始终 API 调用，进化改变 prompt/context/规则参数

### 3.8 WS-8: 视觉证据结晶化 (Visual Evidence Crystallization)
- **文件**: `schemas/kg_schema.py`, `core/guideline_kg.py`, `core/vlm_kg_extractor.py`
- **痛点**: pdf-inspector Dual-Track 每次遇到剂量/决策关键词触发 VLM 图片分析，单 case 10-20 次调用 (~30K tokens)
- **机制**: VLM 输出从"一次性文本"升级为"可进化知识图谱"
  - 5 种节点: Decision / Treatment (含剂量分层) / Condition / Evidence / Footnote
  - 8 种边: LEADS_TO / REQUIRES / CONTRAINDICATES / SUPPORTED_BY / HAS_FOOTNOTE / FOLLOWS / UPDATES / CONFLICTS_WITH
  - 置信度贝叶斯更新: `conf_new = conf_old + 0.1 × (1 - conf_old) × match_score`
  - VLM 缓存: 同一页面同一查询不重复调用 VLM
- **集成**: pdf-inspector 先查 KG → 命中则跳过 VLM → 未命中则提取后写入 KG
- **价值**: 预期节省 70-80% VLM 调用，剂量查询从 ~5s 降至 <10ms，知识从"每次重算"变为"持续积累"

### 3.9 WS-9: 分层审计协议 (Plan A: Layered Audit)
- **文件**: `agents/orchestrator_prompt.py` (Phase 2), `agents/auditor_prompt.py`, `schemas/v6_expert_schemas.py`
- **痛点**: v8.0 Auditor 全量三重审计与 SA 自身 Dual-Track 验证重复，单 case 1400+ 工具调用
- **机制**:
  - SA 输出的每条 `CitedClaim` 标记 `verified: bool`（True=已自证，False=未验证）
  - Orchestrator Phase 2.2: 仅对 `verified=false` 做物理溯源预审
  - Orchestrator Phase 2.5: Auditor 跳过 `verified=true`，仅做 10-20% 随机抽检
  - 不通过的引用回传 SA 修正（最多 1 轮）
- **价值**: 预期减少 60-70% Auditor 工具调用，同时保持审计覆盖率（抽检兜底）

### 3.10 多模型后端 (Multi-Model Backend)
- **文件**: `config.py`, `utils/llm_factory.py`
- **机制**: Orchestrator 和 SubAgent 默认使用 `deepseek-v4-flash`（13B active, $0.14/M），VLM 使用 `qwen3-vl-flash`
- **接入**: `ChatOpenAI` + DeepSeek OpenAI 兼容端点，零新依赖
- **切换**: 环境变量 `BRAIN_MODEL_NAME` / `SUBAGENT_MODEL_NAME` / `VLM_MODEL_NAME`，无需改代码
- **DeepSeek 兼容**: 通过 `extra_body={"thinking": {"type": "disabled"}}` 禁用思考模式
- **价值**: 开发阶段成本降低 ~75%，生产环境可一键切回 qwen3.6-plus

### 3.11 per-Agent 工具预算 + 用户审批 (Per-Agent Budget)
- **文件**: `config.py`, `interactive_main.py`
- **机制**: 每个 SubAgent 独立工具调用上限（5-30 次）+ 图片分析上限（3 次）
- **审批**: 图片超限时终端弹出 `y/n` 提示，用户批准后该 Agent 本次任务后续 VLM 全部放行
- **价值**: 从"全局 200 次粗控"升级为"per-Agent 细控 + 人工兜底"，防止 SubAgent 冗长循环

### 3.12 工具调用安全治理 (v8.1)
- **文件**: `interactive_main.py`
- **强制停止**: `_force_stop` 标志触发后终止整个会话流（流式循环 `break`）
- **重复检测**: 连续 5 次相同 `execute` 命令 → 自动触发强制停止
- **Agent 追踪**: 通过 `msg.name` 和 task 结果中的 `agent_name` 自动设置当前活跃 Agent
- **全局上限**: `MAX_TOOL_CALLS_PER_RUN = 500`，超限设 `_force_stop=True`
- **价值**: 彻底解决 LLM 重试死循环（如 1323 次 echo "hello"）

---

## 4. 关键文件索引

### 4.1 必须了解的文件（修改前必读）
| 文件 | 角色 | 修改风险 |
|:-----|:-----|:-------:|
| `interactive_main.py` | 全局入口，SA注册，三重关卡，per-Agent预算，用户审批，流式输出，强制停止，SA输出保存 | 🔴 极高 |
| `agents/orchestrator_prompt.py` | 5阶段工作流协议 + Plan A 分层审计 + 效率优先协议 | 🔴 极高 |
| `agents/auditor_prompt.py` | 三重审计协议 + 分层审计（跳过 verified + 抽检） | 🟡 中 |
| `utils/llm_factory.py` | 多模型工厂（DashScope/DeepSeek/VLM），DeepSeek 思考模式禁用 | 🟡 中 |
| `config.py` | 模型配置 / .env 自动加载 / per-Agent 预算常量 | 🟡 中 |
| `core/safety_invariants.py` | 15条临床安全规则 | 🟡 中 |
| `schemas/v6_expert_schemas.py` | 所有 SA 输出 Schema（含 verified 字段） | 🟡 中 |
| `tools/cross_agent_validator.py` | 5条跨Agent一致性规则 (CR-001~CR-005) | 🟢 低 |
| `tools/conflict_calculator.py` | Cohen's κ + Kendall's W 冲突量化 | 🟢 低 |
| `skills/pdf-inspector/SKILL.md` | KG 集成的 Dual-Track 协议 (v3.1.0) | 🟡 中 |
| `skills/pdf-inspector/scripts/kg_query.py` | KG 查询/存储入口脚本 | 🟢 低 |

### 4.2 v7.0~v8.0 新增文件（可独立修改）
```
schemas/
  triage_schema.py          # Triage Gate 输出 Schema
  conflict_schema.py        # KDP投票/冲突记录/辩论协议
  debate_schema.py          # 辩论Schema导出
  kg_schema.py              # WS-8: 知识图谱 Schema (5节点+8边+查询模型) ← v8.0 新增

agents/
  triage_prompt.py          # 分诊门 System Prompt

core/
  safety_invariants.py      # 15条安全不变量
  arbitration_weights.py    # 可进化仲裁权重
  experience_library.py     # JSONL经验库存取
  episodic_memory.py        # SQLite FTS5跨会话记忆
  guideline_kg.py           # WS-8: 知识图谱核心 (SQLite持久化+查询+置信度更新) ← v8.0 新增
  vlm_kg_extractor.py       # WS-8: VLM-to-KG 结构化提取器 ← v8.0 新增

tools/
  conflict_calculator.py    # Cohen's κ + Kendall's W计算
  cross_agent_validator.py  # 5条横向一致性检查

utils/
  llm_factory.py            # Orchestrator/SubAgent 独立 LLM 客户端工厂（v7.1 新增）

evaluation/
  llm_as_judge.py           # 8维度LLM-as-Judge管线

scripts/
  setup_workspace.py        # 部署一键初始化

docs/
  V7_Implementation_Plan.md       # 技术实施方案 (v1.1)
  V7_Test_Plan_and_Config_Guide.md # 测试规划书 + 配置说明
  TiantanBM_Gap_Analysis.md       # 科研范式 Gap 分析
  KG_Design_V1.md                 # WS-8: 知识图谱设计文档 ← v8.0 新增
```

---

## 5. 协作铁律 (The Iron Laws)

### 5.1 临床安全铁律
1. **Safety First**: `run_safety_check()` 是 `submit_mdt_report` 的第三道关卡，任何 Critical 违规一票否决
2. **引用零容忍**: 严禁伪造引用。EGR (Evidence Grounding Rate) 阈值 = 0.85
3. **双轨验证**: 剂量相关声明（Gy 值）必须文本 + 视觉双轨验证（`dose_dual_track_verified=True`）

### 5.2 开发协作铁律
4. **版本锁定**: `interactive_main.py` 和 `orchestrator_prompt.py` 修改前必须创建 git tag
5. **安全推送**: Push 前核查 `.env`、`config.py` 确保 API Key 未硬编码
6. **单轮单机制**: 每个进化轮次（R1/R2/R3）只新增一个进化机制（增量消融设计）
7. **权重阻尼**: `adjust_weight()` 每次调整 ≤ 5%，防止单 Case 导致过拟合
8. **后台禁止**: 禁止在后台静默运行 `interactive_main.py`
9. **工具调用上限**: `MAX_TOOL_CALLS_PER_RUN = 500`，全局 Session 上限；per-Agent 预算为主要控制手段，重复命令检测（5次阈值）+ `_force_stop` 为兜底保护
10. **流式输出**: 使用 `agent.stream()` 而非 `agent.invoke()`，确保终端实时可见 SubAgent 委派和工具调用状态
11. **per-Agent 预算**: 每个 SubAgent 有独立工具调用上限（5-30 次），超限强制停止返回当前结果
12. **图片分析审批**: VLM 调用超过 per-Agent 限额时，必须向用户请求批准，不得静默阻断
13. **KG 查询优先**: pdf-inspector Dual-Track 中，VLM 调用前必须先查询知识图谱，KG 命中则跳过 VLM
14. **模型后端隔离**: API Key 通过 `.env` 文件加载，严禁硬编码在 `config.py` 中

---

## 6. 数据与评估

### 6.1 数据资产
- **训练集**: 56 Cases（Set1: 10例 + Set2: 46例）
- **多中心数据**: 接入中（待定）
- **进化轮次**: R0（基线）→ R1（Prompt）→ R2（Experience）→ R3（Weight）

### 6.2 评估指标体系
| 指标 | 类型 | 含义 |
|:-----|:----:|:-----|
| **EGR** | 自动 | Evidence Grounding Rate（引用覆盖率）|
| **SCR** | 自动 | Support Consistency Rate（引用一致性）|
| **ESR** | Judge | Expert Scoring Rate（8维度LLM评分，/40）|
| **CCR** | 自动 | Clinical Correctness Rate（安全不变量通过率）|
| **PTR** | 自动 | Protocol Adherence Rate（指南遵循率）|
| **Kendall's W** | 自动 | 多专家整体一致性系数 |
| **Cohen's κ** | 自动 | 成对专家一致性系数 |

---

## 7. 运行环境

```bash
# 环境激活
conda activate tiantanBM_agent

# 首次部署（服务器端）
python3 scripts/setup_workspace.py

# 单 Case 测试
python3 scripts/run_batch_eval.py --max_cases 1

# 批量基线（R0）
python3 scripts/run_batch_eval.py --max_cases 56 --output_dir workspace/analysis_output/R0/ --evolution_round R0

# LLM-as-Judge 评估
python3 evaluation/llm_as_judge.py --report path/to/report.md --case-id CASE-001 --round R0

# 进化信号提取
python3 evaluation/llm_as_judge.py --signals --round R0

# 主交互入口
python3 interactive_main.py

# 使用 DeepSeek V4 作为 SubAgent 后端（开发阶段，低成本）
SUBAGENT_MODEL_NAME=deepseek-v4-flash python3 interactive_main.py
```

### 7.1 必需环境变量
```bash
DASHSCOPE_API_KEY   # Qwen3.6-plus 推理 + VLM
ONCOKB_API_KEY      # OncoKB 分子证据
PUBMED_EMAIL        # PubMed 文献检索
```

### 7.2 可选环境变量
```bash
DEEPSEEK_API_KEY    # DeepSeek V4 后端（替代 DashScope）
NCBI_API_KEY        # PubMed 速率提升
JUDGE_API_KEY       # Secondary LLM-as-Judge (optional)
JUDGE_BASE_URL      # Secondary Judge API 地址
JUDGE_MODEL         # Secondary Judge 模型名

# 模型切换（通过环境变量，无需改代码）
BRAIN_MODEL_NAME    # Orchestrator 模型（默认 deepseek-v4-flash）
SUBAGENT_MODEL_NAME # SubAgent 模型（默认 deepseek-v4-flash）
VLM_MODEL_NAME      # VLM 模型（默认 qwen3-vl-flash）
```

---

## 8. 进化调整 SOP (Standard Operating Procedure)

```
R0 完成 → 分析失败 Case:
  1. python3 evaluation/llm_as_judge.py --signals --round R0
  2. 识别最弱 3 个维度 → 定位对应 SA prompt
  3. 修改 SA prompt → git tag v7.0-R1-[sa]-prompt → run R1

R1 完成 → 填充经验库:
  1. 将 R0+R1 高质量 Case (ESR≥30) 写入 experience_library.jsonl
  2. 在 run_batch_eval.py 中启用 experience 注入 → run R2

R2 完成 → 权重调整:
  1. 对比专家标注 vs 系统裁决，找系统性偏差
  2. from core.arbitration_weights import adjust_weight
  3. adjust_weight(factor_path=..., direction=..., case_id=..., reason=...)
  4. 验证 5 个历史 Case → run R3
```
