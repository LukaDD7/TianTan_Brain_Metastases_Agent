# TianTan Brain Metastases MDT Agent — AI 协作与开发协议

> **版本**: v8.4.3
> **更新**: 2026-05-07
> **宣言**: *"We build an intellectual Agent, not an LLM with skills."*

本项目致力于打造具备**自适应路由、统计冲突量化、形式化安全保障、自进化能力、视觉证据结晶化**的医疗多智能体系统，面向 Nature Medicine 等顶级期刊。

---

## 1. 核心开发理念
- **Clinical Logic First**: 任何技术实现必须先符合临床决策路径（Diagnostic Manifold Alignment）。
- **Traceability**: 所有结论必须在物理层对应到指南原文（CitedClaim）。
- **Safety as Invariant**: 安全性不是评测指标，而是不可逾越的硬约束（SI-001~015）。
- **Agentic reasoning**: 我们不只是在调用 LLM，而是在构建具备反思和辩论能力的智能体集群。

## 2. 交互与命令规范
- **默认操作**: 使用 `python3 interactive_main.py` 启动交互。
- **工具调用**: 严格遵守 `200` 次工具调用上限及 `15` 条安全不变量。
- **输出格式**: 始终通过 Pydantic Schema 返回结构化 JSON。绝不能在底层客户端强制使用 `response_format={"type": "json_object"}`，否则会破坏大模型的工具调用链路。
- **API 与环境变量**: 所有通过 Shell 被唤醒的独立子脚本（如 `query_oncokb.py`）必须内建 `python-dotenv` 加载逻辑，并兼容 Aliyun Bailian 等平台的计费与鉴权协议。
- **日志记录**: 运行日志必须使用 `run_{patient_id}_{timestamp}` 时间戳文件夹进行物理沙盒隔离归档，重要决策点记录在 `CHANGELOG.md`。

## 3. 架构组件 (Workflow States)

### 3.1 WS-1: 智能分诊门 (Triage Gate)
- **文件**: `agents/triage_prompt.py`
- **机制**: 对输入进行复杂度评估（Simple/Moderate/Complex），决定是否触发后续 MDT 流程。
*   **约束 (v7.2)**: 仅限文本分析，不具备影像原片识别能力。

### 3.2 WS-2: 航道隔离机制 (Stay in Your Lane)
- **机制**: 物理隔离专家权限。神外专家严禁给出具体放疗剂量建议，放射科仅做影像征象描述。
- **实现**: 不同的 SubAgent 对应不同的 Prompt 和 Toolset。

### 3.3 WS-3: LLM-as-Judge 进化管线
- **文件**: `evaluation/llm_as_judge.py`
- **机制**: 使用顶级专家共识作为 Ground Truth，对 Agent 输出进行多维评分（Clinical Accuracy, Safety, EBM Strength）。

### 3.4 WS-4: 统计冲突量化 (Conflict Quantification)
- **文件**: `tools/conflict_calculator.py`
- **机制**: 量化专家间的意见分歧度（Agreement Matrix），对 KDP (Key Decision Points) 进行加权投票。

### 3.5 WS-5: 形式化安全审计 (Safety Invariants)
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
- **机制**: VLM 输出从"一次性文本"升级为"可进化知识图谱"
  - 5 种节点: Decision / Treatment (含剂量分层) / Condition / Evidence / Footnote
  - 8 种边: LEADS_TO / REQUIRES / CONTRAINDICATES / SUPPORTED_BY / HAS_FOOTNOTE / FOLLOWS / UPDATES / CONFLICTS_WITH
- **集成**: pdf-inspector 先查 KG → 命中则跳过 VLM → 未命中则提取后写入 KG
- **价值**: 预期节省 70-80% VLM 调用，剂量查询从 ~5s 降至 <10ms。

### 3.9 WS-9: 分层审计协议 (Layered Audit)
- **文件**: `agents/orchestrator_prompt.py` (Phase 2), `agents/auditor_prompt.py`, `schemas/v6_expert_schemas.py`
- **机制**:
  - SA 输出的每条 `CitedClaim` 标记 `verified: bool`
  - Orchestrator 仅对 `verified=false` 做物理溯源预审
  - Auditor 跳过 `verified=true`，仅做 10-20% 随机抽检
- **价值**: 预期减少 60-70% Auditor 工具调用。

### 3.10 多模态混合云架构 (Hybrid-Cloud Multi-Model Backend)
- **文件**: `config.py`, `utils/llm_factory.py`, `.env`
- **机制**: 
  - **文本推理 (Serverless)**: Orchestrator 和 SubAgents 默认使用 Azure MaaS 端点的 `DeepSeek-V4-Flash`。引入 1800 秒长超时以应对 Azure 的 Reasoning 零流式缓冲（Silent Buffering）特性。
  - **视觉推理 (Native)**: VLM (`analyze_image`) 独占式引流至 Azure OpenAI 原生端点 (`gpt-4o-mini`)，借助 `AzureOpenAI` 客户端实现亚秒级图片解析。
- **价值**: 兼顾极致的医学推理深度与无感知的多模态解析速度，100% 运行于 Microsoft Azure 生产架构。

### 3.11 动态串行与预算并发锁 (Dynamic Sequential Routing & Thread Lock)
- **文件**: `agents/orchestrator_prompt.py`, `interactive_main.py`
- **机制**: 
  - **串行路由**：彻底禁用 SubAgent 并行唤醒，改为由 Orchestrator 自主决定的动态串行调度，消除底层大模型平台 429 频控报错。
  - **工具限额锁**：使用 `threading.Lock()` 包装预算超额检查器。当单个 SubAgent 并发输出多个工具调用（如同时执行多次 `analyze_image`），终端 `y/n` 审批界面不再发生并发重叠踩踏。

### 3.12 v7.2-v8.2 架构微调 (Architecture Refinement)
- **文本模态硬约束**: `triage-gate` 显式增加文本模态约束，严禁分析图像。
- **辩论轮次硬约束**: `MAX_DEBATE_ROUNDS = 2` 注入 Orchestrator 提示词，代码层面强制收敛。
- **CR-003 强化**: 跨 Agent 校验逻辑扩展，支持内科治疗线与神外/放疗 KDP 投票及 Rationale 的多维验证。

---

## 4. 关键文件索引

### 4.1 必须了解的文件（修改前必读）
| 文件 | 角色 | 修改风险 |
|:-----|:-----|:-------:|
| `config.py` | 全局开关、模型选择、路径配置 | 高 (全局影响) |
| `interactive_main.py` | 系统心脏、Orchestrator 调度逻辑 | 极高 (慎重修改) |
| `core/safety_invariants.py` | 15 条临床安全死线 | 高 (关乎生命安全) |
| `agents/` | 专家 Prompt 工程、Agent 行为控制 | 中 (影响单一专家) |
| `tools/` | 物理世界接口 (PubMed, OncoKB, PDF) | 中 (影响工具精度) |

### 4.2 数据与结果
- `workspace/evolution/`: 存储自进化所需的 Prompt 片段和权重
- `workspace/memory/`: Episodic Memory (SQLite) 数据库
- `workspace/analysis_output/`: 最终 MDT 报告输出
- `logs/`: 原始执行 Trace (用于审计和论文素材)

---

## 5. 开发建议 (Best Practices)
1. **先 Prompt 后代码**: 复杂的临床逻辑优先通过 `agents/` 中的 prompt 修正，而非修改 `interactive_main.py`。
2. **遵守 Pydantic**: 所有新增 schema 必须在 `schemas/` 下定义，严禁在 Agent 内部使用拼凑的字典。
3. **重视 Trace**: 如果 Agent 报错，请查看 `logs/subagent_full_trace_xxx.jsonl` 获取完整的工具调用链路。
4. **版本隔离**: 所有的架构升级需在 `CHANGELOG.md` 记录，并根据需要创建 `git tag`。
