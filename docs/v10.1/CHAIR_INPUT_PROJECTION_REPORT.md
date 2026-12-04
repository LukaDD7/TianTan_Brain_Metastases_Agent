# Chair 输入投影与保留边界报告

> **最终状态补充：** 冻结实验已保存 B/C 输入投影与请求快照；B 为 14,299 字符、C 为 12,545 字符，且 B/C 使用相同 Provider Schema。受停止规则影响，B/C 真实调用均 **NOT RUN**，所以投影对模型输出的增量效果仍 **UNKNOWN**。V10.1 最终全量回归为 542 项通过；这些离线结果不构成临床等价证明。

## 1. 目的与状态

`mdt_v10_multi/projection.py` 将 Chair 交接快照深拷贝为模型视图，同时保留审计视图、独立判断注册表、逐项 retention ledger 和保留不变量结果。目标是减少引用空壳、精确重复证据和严格收束后缀，不让程序猜测或改写临床事实。

**VERIFIED：** 冻结输入的 R3 离线回执为 14,005→12,545 字符、episodes 32→8、retention passed=true。

**IMPLEMENTED BUT NOT FULLY VERIFIED：** 当前代码有合成与冻结输入测试，生产导入和 J 白名单已接通；最新无 Provider 扩大测试为 **64 passed in 1.03s**，包括 projection on/off 共享 Prompt/Schema 的生产测试。真实 Provider 使用投影后的效果仍为 **NOT RUN**，不能宣称完整生产链已通过。

同一离线回执中的 R4 明确为 `CONSTRUCTED_CORRECTION_NOT_HISTORICAL_MODEL_OUTPUT`，即人工构造校正，不是模型输出；它不能作为投影改善真实模型表现的证据。

**REQUIRES CLINICAL REVIEW：** retention invariant 通过表示程序定义的保留规则通过，不证明临床摘要等价、证据适用或决策正确。

其他标记：`INFERRED` 表示未经隔离实验的解释；`PROPOSED` 表示后续方案；`UNKNOWN` 表示现有材料不能确定；`NOT RUN` 表示明确未执行。

## 2. 输入、输出和生产位置

- 冻结输入：`workspace/traces/v10_1_chair_semantic_reliability_20261204/frozen_9cf6cd0/controlled_experiment/revised_context.json`。
- 离线输出：`workspace/traces/v10_1_chair_cognitive_redesign/offline_r0_r4/input_projection.json`。
- 逐项台账：同目录 `retention_matrix.json`；汇总见 `offline_r0_r4.json:R3`。
- 离线脚本：`scripts/v10_1_chair_offline_r0_r4.py:34-39,61-71`。
- 生产调用点：`mdt_v10_multi/pipeline.py:521-532`。`chair_projection=true` 时使用完整投影；false 时保留原 payload，仅加入投影得到的 `independent_judgments`。
- 默认值：`mdt_v10_multi/budget.py:92-93` 声明 `chair_interface='semantic'`、`chair_projection=True`。默认值存在不等于当前完整链路可运行。

投影返回四类对象（`projection.py:262-305`）：`context` 给模型，`audit_context` 保留 dedup 元数据，`judgment_registry` 保存规范路径，`retention_ledger/retention_invariants` 供审计。原始输入先 deepcopy，不被原地修改。

## 3. 允许的三类有损变换

### 3.1 引用空壳 episode

`_reference_only_episode()` 仅识别字段集合不超出 `source_id/p_refs/e_refs` 的对象。`_filter_episodes()` 只从 `specialty_details.episodes` 删除这种空壳；只要还有日期、治疗线、组件、疗效或其他临床字段就保留。被引用 P 原文不删除，ledger 记录原路径、S、P 和 SHA-256。

**VERIFIED：** 冻结主诊 32 个 episodes 中 24 个引用空壳被删除，8 个含 `administration_dates_as_reported` 的条目保留。不能将其表述为“删除 24 个治疗事实”。

### 3.2 严格收束后缀

`trim_closure_suffix()` 只处理 `statement/claim` 且长度至少 240 的文本；仅删除末尾连续至少 3 句、逐句 NFKC/标点规范化后精确属于 `CLOSURE_PHRASES` 的非临床收束语，并要求前面仍有非空临床正文。两句收束、混入“继续观察”等临床内容、或非目标字段均不裁剪。

R3 台账记录一处 `pure_closure_suffix` trim：放疗 `upstream_opinions/4/opinion/patient_findings/0/statement`，原 515 字符、保留 446，删除 16 句，并保存 removed text/hash。其余未命中严格条件的冗余正文默认保留，不做概括式“临床等价”压缩。

### 3.3 精确证据段落去重

`_deduplicate_evidence()` 按空行分段，仅对完全相同的段落去重；保留所有 E 记录、ID、locator 和其他元数据，并在模型视图添加 `equivalent_excerpt_refs`，在审计视图保存每段 hash、原位置和 retained_at。

**VERIFIED：** 冻结输入 7 段 excerpt 仅 3 段唯一，E0002/E0003 的重复段指向首次保留位置；E0001/E0002/E0003 三条记录均仍存在。R3 台账有 4 条 `deduplicate`，不是删除四条证据。

## 4. 默认保留与独立判断注册

未分类顶层字段逐值深拷贝并记 `unclassified_default_retained`，包括患者 P、时间边界、`synthesis_mode`、`missing_opinions`、药学 targets/checks 和隔离项。专科记录数、角色、执行状态、失败/缺失状态、未分类字段和列表结构必须保留；失败角色不得获得虚构 opinion。

`_judgment_specs()` 只从 completed 且有 opinion 的上游登记：

- 通用 `assessment`、`proposed_actions`、`decision_gaps`；
- neurosurgery 的 `procedure_goals/urgency/operative_conditions_and_risks`；
- radiation 的 `plans`；
- oncology_pharmacy 的 `checks/interactions/perioperative_conditions/monitoring`。

模型视图仅显示 `judgment_key/source_ref/role`，规范原路径留在 registry。冻结 R3 的精确映射为：

| J | S | role |
|---|---|---|
| J001 | S056 | radiation |
| J002 | S057 | radiation |
| J003 | S064 | oncology_pharmacy |
| J004 | S065 | oncology_pharmacy |

`missing_opinions` 仍为 molecular_pathology=failed、neurosurgery=failed。它们是缺席，不是阴性判断，也不生成 J。

## 5. R3 数字与可解释范围

| 指标 | 原输入 | 投影后 | 变化 |
|---|---:|---:|---:|
| JSON 字符数（ensure_ascii=False、紧凑分隔符） | 14,005 | 12,545 | -1,460，约 -10.43% |
| 主诊 episodes | 32 | 8 | -24 个引用空壳 |
| 证据 excerpt 段落 | 7 | 3 | -4 个精确重复段 |
| 独立 J | 未注册 | 4 | 新增请求内语义句柄 |
| retention invariant | 不适用 | passed=true | 程序保留规则通过 |

字符减少包含新增 J 等投影结构后的净变化，不是 token 减少，也不是临床信息压缩率。上游重复与接口过载是重要失败条件的判断为 **INFERRED**；投影对真实模型 Schema、正文退化和循环的影响为 **UNKNOWN / NOT RUN**。

## 6. 保留不变量与失败方式

`validate_retention_invariants()`（`projection.py:395-478`）检查：

1. 未分类顶层字段不变；E 记录、ID、locator、元数据对齐，每个原始唯一段落恰好保留一次，禁止新造段落。
2. 上游 run 数、角色、执行状态、失败记录不变；非空壳 episode 全保留；除批准 trim 外不得改字段、列表或文本。
3. J 的数量、顺序、来源、规范路径和连续 `J001...` 身份与原始 completed 快照一致。
4. ledger 每项具有原字段、来源、原因、等价信息、原值 SHA-256 和保留位置。

`project_chair_context(verify=True)` 发现问题会抛 `RetentionInvariantError`，不是静默接受有损视图。`verify=False` 只返回问题，不表示问题消失。

## 7. 验证与未决事项

**VERIFIED：** 本次运行 `test_chair_assembly.py`、`test_chair_projection.py`、`test_semantic_validation.py`、`test_chair_recovery.py`、`test_chair_production.py` 共 **64 passed in 1.03s**。其中投影测试覆盖冻结 32→8、7→3、关键临床 atom、J/缺席状态、严格 trim、非分类字段默认保留、病人事实/独立 plan 丢失检测和非原地修改。

`mdt_v10_multi/tests/test_chair_production.py::test_unprojected_and_projected_semantic_conditions_share_prompt_and_schema` 本次通过，覆盖 projection on/off 两种条件的 Prompt 与 `model_json_schema()` 一致性；这只是无 Provider 的 Fake/offline 验证。

**IMPLEMENTED BUT NOT FULLY VERIFIED：** `PROMPT_FIELDS['orchestrator']` 已通过 `CHAIR_INPUT` 纳入 `independent_judgments`，RequestContract 与 Recovery 也已有实现和测试。这些无 Provider 结果不覆盖真实 Provider 对新视图的使用，也不替代完整生产链验收；本文不改代码。

**PROPOSED / NOT RUN：** 后续应冻结投影前后 hash，分别运行 projection on/off 的真实对照，核查非法引用、同现多错、非目标字段保留、跨请求隔离和下游独审；由临床人员复核保留的影像对照、暴露日期、实际/拟议治疗、偏好、关键阴性与分歧。当前无这些实验结果。
