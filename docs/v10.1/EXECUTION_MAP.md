# V10.1 从病例入站到报告发布

**VERIFIED（代码与离线执行）**。生产入口是 `python -m mdt_v10_multi`。`Run.execute` 串行调度一个 Prepare、六个临床专科、主席和独审。肿瘤药学是第六科，药学变更复核是同一角色的条件性第二阶段。给定基线为 `76426788e88b57db0c6f2a72916a9807bf169b2f`，直接父提交为 `8ebd11e9795b4e66b4bd885adb8982c928918f27`。正文中的函数均来自本轮工作树。[命令入口](../../mdt_v10_multi/__main__.py) · [调度与落盘](../../mdt_v10_multi/pipeline.py) · [角色与规范模型](../../mdt_v10_multi/models.py)

```mermaid
flowchart TD
  I["CLI / run_mdt：病例字节、配置、时间边界"] --> R["新 Run：身份、P 原文跨度、预算、证据注册表"]
  R --> P["本地目录 → Prepare → 来源事实、用药、取证任务"]
  P --> B["共享与基础三科取证"]
  B --> F["依次执行 Imaging、Primary Oncology、Molecular Pathology；三科互不可见"]
  F --> L["局部两科取证；Neurosurgery、Radiation 各读同一基础三科快照"]
  L --> RX["建立药学目标、标签与药学取证；Oncology Pharmacy 读前五科"]
  RX --> E["保存药学对账；冻结本运行 E 集"]
  E --> C["Chair 综合六个角色记录"]
  C -->|无有效稿| X["记录独审未执行"]
  C -->|有稿| D["按需单次药学 delta；保存初稿"]
  D --> A["Evidence Auditor 独立初审"]
  A -->|可修的重要问题且有预算| V["Chair 对初稿定点修订"]
  V -->|有有效修稿| Y["若 delta 尚未用可触发；保存修稿，独立重审"]
  V -->|无有效修稿| O["保留初稿和对应初审"]
  Y -->|修稿与重审配对| S["选修稿和重审"]
  Y -->|重审不可用| O
  A -->|无须修订或审阅失败| O
  X --> G["finalize：源、完整性、审核、行动与发布门槛"]
  S --> G
  O --> G
  G --> H["默认 report.json / report.md"]
  G --> K["授权科研稿、原始角色产物、审核历史、execution.json"]
```

图中基础三科和局部两科各自是串行循环。`foundation = tuple(self.specialists)` 在两科局部会诊之前截取，神经外科的输出不会因为实际先执行而成为放疗输入。主席收到六个具名状态，一个专科失败会带上 `opinion=null`。其余科室仍能完成研究评估。最终完整性门槛检查所有必需专科。[Run.execute / Run.specialist](../../mdt_v10_multi/pipeline.py) · [实测可见内容](CONTEXT_ASSEMBLY_AUDIT.md)

## 角色、请求与消费者

表中的输入是 `stage_prompt` 实际投影的 JSON。每个模型阶段都经 `Run.generate → StructuredLLM.generate → StageBoyue.complete`，传递本次 `RequestContract.schema`。规范输出列给出了转换后的 Pydantic 类型。`CandidateRecovery._validated` 负责调用角色级校验器。完整字段表见 [fields.py](../../mdt_v10_multi/fields.py)。

| 阶段与入口 | Prompt | 输入和角色任务 | 规范输出与附加校验 | 下一消费者、失败行为 |
|---|---|---|---|---|
| Prepare，`Run.prepare`，必调 | [prepare](../../mdt_v10_multi/prompts/prepare.md) | 全部 P、时间边界、已列出的本地目录。提取观察、药物事件及按科取证任务 | `Preparation`；`validate_preparation` 检查非空语义与实际 corpus | 调度取证、六科、药学目标。失败留记录，给各科带限制说明和原 P，终局 incomplete |
| Imaging，`Run.specialist`，必调 | [imaging](../../mdt_v10_multi/prompts/roles/imaging.md) | Prepare 临床字段、本科及共享 E/取证状态。给出影像病灶、日期、部位、比较及不确定性 | `ImagingAssessment`；原始观察需 P，日期与精度联合校验 | 两个局部专科、药学、主席及独审；失败投递状态和空意见 |
| Primary Oncology，同入口，必调 | [primary_oncology](../../mdt_v10_multi/prompts/roles/primary_oncology.md) | 同类来源、无其他科意见。整理原发病程、治疗线、实际用药与系统治疗备选 | `OncologyAssessment`；治疗事件、来源及行动结构 | 两个局部专科、药学 episode 聚合、主席、独审；缺失进入药学来源说明 |
| Molecular Pathology，同入口，必调 | [molecular_pathology](../../mdt_v10_multi/prompts/roles/molecular_pathology.md) | 独立读取 P、可用 E、准备材料。区分标本、检测、变异和适用边界 | `MolecularAssessment`；结果、日期与来源 | 局部两科、药学、主席及独审；失败保留角色缺项 |
| Neurosurgery，同入口，必调 | [neurosurgery](../../mdt_v10_multi/prompts/roles/neurosurgery.md) | 基础三科状态、意见及显式来源。判断手术目标、时机、风险和所缺资料 | `NeurosurgeryAssessment`；术式、条件、P/E 及行动校验 | 药学、主席、独审；缺席会阻止完整默认决策 |
| Radiation，同入口，必调 | [radiation](../../mdt_v10_multi/prompts/roles/radiation.md) | 基础三科及本科可见 E。判断既往照射、靶区、拟议计划、参数支持 | `RadiationAssessment`；参数、条件与引用，最终另经 `safety` | 药学、主席、独审；失败有具名记录 |
| Oncology Pharmacy，同入口，必调 | [oncology_pharmacy](../../mdt_v10_multi/prompts/roles/oncology_pharmacy.md) | 前五科、实际药物事件/冲突、方案和术式的 RX。判断核对状态与实施条件 | `PharmacyAssessment`；`complete_checks`、`supplement_reconciliation`、适用性与新增来源校验 | 主席和独审同时收到有效核对与未核对目标；失败时核对空、目标保留、报告 incomplete |
| MDT Chair，`Run.chair`，必调 | [orchestrator](../../mdt_v10_multi/prompts/orchestrator.md) | 冻结的 P/E、六科状态与 S、准备限制、药学目标及核对。综合差异、选择行动与时序 | `MDTDraft`；`chair_validator`、dispositions、行动唯一性、依赖和来源 | 可选 delta、独审；失败无稿，独审记录 not_attempted |
| Pharmacy delta，`Run.review_changes`，有新增药学范围时 | [pharmacy_delta](../../mdt_v10_multi/prompts/pharmacy_delta.md) | 当前草稿行动、六科意见、旧目标释义、本次可写 RX | `PharmacyDeltaOutput`；强制当前目标域，`complete_checks` 核对来源 | 只更新药学覆盖与行动状态。全运行最多一次，失败且所选稿仍需此核对时默认决策受限 |
| Evidence Auditor，`Run.audit`，有稿必调 | [evidence_auditor](../../mdt_v10_multi/prompts/evidence_auditor.md) | 当前稿、冻结来源、源意见、已纠正或重复的原陈述、药学范围 | `AuditorOutput → ReviewRecord`；核验目标/确认资格、作用域、run/draft/call/有效审阅指纹 | 修订调度和最终选稿。失败保留科研稿和 `findings=null` |
| Revision，`Run.revise_once → chair`，条件性 | [revise](../../mdt_v10_multi/prompts/revise.md) | 初稿、同次初审 F、原对象 target_id、六科与药学上下文 | `DraftRevision → MDTDraft`；`apply_revision` 在原稿上装配，再校验整稿 | 有效稿进入重审；失败保留初稿和初审 |
| Re-review，`Run.audit`，有有效修稿必调 | [与初审相同的独审指令](../../mdt_v10_multi/prompts/evidence_auditor.md) | 修稿、初稿、原 F 与实际 edits、冻结来源，原稿目标带 `prior.` | `ReReviewOutput → ReviewRecord`；复核修订内容和未闭合 F | 选取可独立配对的一版；重审失败回落初稿/初审，失败尝试仍在历史 |
| Report / Publication，`Run.finalize` | 确定性渲染 | 当前成对选稿、有效行动、缺科、隔离项、来源和时间边界 | `MDTReport`；`audit_matches`、`restrict_actions`、`publish_specialist` | 默认与科研各一份 JSON/Markdown；最终台账登记选稿和报告哈希 |

## 从准备请求到接纳

1. `run_mdt` 核对配置与适配器，`Run.__init__` 生成本次目录、输入和源码摘要，建立本运行独有的角色列表、请求预算及证据缓存。`parse_source_spans` 给每个非空原文行分配 P 和字符偏移。目录时间和随机后缀共同标识运行。[初始化](../../mdt_v10_multi/pipeline.py) · [原文分段](../../mdt_v10/pipeline.py)
2. `RunEvidence.load_catalog / retrieve / labels` 按 Prepare 的任务选择读源。每组先为每科处理一个本地任务，缺省时用本科查询，再轮转处理其余任务。命中、空、未尝试、实读和缓存复用各有回执。`view` 给该科共享、本科及其可见上游引用的 E。`freeze` 在首次主席请求之前固定证据集。[取证与冻结](../../mdt_v10_multi/evidence.py)
3. `Run.generate` 以本阶段的可见对象建立引用映射，再建首答、修复同源的契约。`StageBoyue.prepare_request_prompt` 给逻辑调用分配新身份。`_body` 发 system、user 两条消息及单个强制函数。`GlobalBudget.before_request` 持久化预留，`transport.send` 为每个物理 POST 登记独立 attempt。参数、函数名、请求体指纹在一次逻辑重发中固定。[角色调用](../../mdt_v10_multi/pipeline.py) · [结构化调用](../../mdt_v10/llm.py) · [Provider 与预算](../../mdt_v10_multi/budget.py) · [HTTP 路径](../../mdt_v10_multi/transport.py)
4. 只有完整函数身份和可解析参数进入契约验证。`CandidateRecovery` 检查来源、解码模型表示、赋正式身份、复验规范对象及跨对象约束。可定位错误请求限定字段补丁，无法定点时最多再生成一次。第一份可分割原答在补丁不可用时可本地重验；受损项进入科研隔离，生产校验仍会拒绝损坏核心来源或身份。运输重发、结构补丁、整答再生成和临床修订分别计数。[请求契约](../../mdt_v10_multi/contract.py) · [接纳与隔离](../../mdt_v10_multi/recovery.py) · [故障实测](WORKFLOW_FAILURE_AUDIT.md)
5. `roles/<stage>/` 保存请求、Provider 返回参数、候选、校验/修复、接纳输出及角色回执；有本地映射时保存 `references.json`。`sources/` 保存 P、E 和取证回执，`drafts/` 保存初稿、修稿、审阅和研究稿。`execution.json` 通过原子写入反复更新。`finalize` 先验证选稿及审阅指纹，再根据缺项、隔离、审核意见和药学/来源约束投影。科研稿保留被限制的候选，默认报告可能仅显示来源事实或可发布的独立行动。[配对与发布](../../mdt_v10_multi/pipeline.py) · [安全范围](../../mdt_v10_multi/safety.py) · [渲染](../../mdt_v10_multi/render.py)

**取消与重启。** 预算会给后续必需阶段预留时间和调用资源，`observe` 首发使用告警，额外传输重发仍有硬限制。传输中断后可能已在网关处理。Ctrl+C 进入 `abort('cancelled')`，保留已有材料，已写的默认报告改名为 `unfinalized_*`，CLI 返回 130。一般工程异常进入 `abort('failed')`。新 CLI 调用建立新 Run。`execution.json` 是台账，当前生产入口没有自动从旧阶段续跑或跨运行命中旧候选的实现。历史接口回放另有显式输入/来源/角色指纹校验，本轮没有调用该历史入口。断电时最后一次未完成的写前记录只能按未知结果解释。[历史回放入口](../../scripts/v10_1_replay_interface.py) · [完整排演与预算停止点](FULL_SYNTHETIC_E2E_REPORT.md)
