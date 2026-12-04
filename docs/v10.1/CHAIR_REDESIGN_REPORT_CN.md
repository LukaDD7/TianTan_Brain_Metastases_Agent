# V10.1 Chair 认知接口重设计报告

> **最终状态补充：** 实现与离线验证完成为 **VERIFIED**（V10.1 542 项、V10.0 82 项回归通过）；真实 Chair Component **未通过**。本轮只执行旧接口 A 的 Flash/Pro 各一次：Flash 原始重复循环并被拒绝，Pro 为 HTTP 400、无候选；B/C 全部 **NOT RUN**，Strict enforcement **UNVERIFIED**，D 与完整 E2E **NOT RUN**。不得据此排名模型或宣称新接口有效。详见 `REAL_PROVIDER_CONTROLLED_EXPERIMENT.md`、`CHAIR_COMPONENT_ACCEPTANCE_REPORT.md`。

## 1. 结论与证据边界

**VERIFIED：** 当前工作树包含新的 Chair 语义 Schema、输入投影、确定性装配、保守语义校验和新 Prompt；四次历史真实调用的原始退化数据仍完整保留。`offline_r0_r4.json` 是一次 **OFFLINE_REPLAY_NOT_PROVIDER**，不是新 Provider 实验。

**IMPLEMENTED BUT NOT FULLY VERIFIED：** 离线模块和合成测试覆盖了主要绑定规则，当前生产导入、RequestContract、J 请求白名单和 SemanticChairRecovery 已接通；最新扩大后的无 Provider 测试为 **64 passed in 1.03s**，包括 projection on/off 共享 Prompt/Schema 的生产测试。真实链路仍未验收，不得把离线或 Fake 测试、R4 的离线 `PASS` 写成生产链路或真实模型通过。

**NOT RUN：** 新 Prompt/新 Schema 的真实 Provider 调用、新旧接口受控对照、跨病例实验、独立真实独审和医生验收均未运行，本文不预写其结果。

**REQUIRES CLINICAL REVIEW：** 所有结构、来源和语义校验通过都不等于临床正确、临床批准或 Final MDT 就绪。

状态含义：`VERIFIED`=代码、原始回执或本地命令直接支持；`INFERRED`=有证据但未经隔离实验的因果解释；`PROPOSED`=后续设计或验证建议；`UNKNOWN`=现有材料不能确定；`NOT RUN`=明确未执行；`IMPLEMENTED BUT NOT FULLY VERIFIED`=已有实现/离线证据但未完成真实链路验证；`REQUIRES CLINICAL REVIEW`=仍需临床审阅。

## 2. 可复核材料

- 新接口：`mdt_v10_multi/chair_schema.py`、`chair_assembly.py`、`projection.py`、`semantic.py`。
- 生产编排：`mdt_v10_multi/pipeline.py:295-443,499-572,857-913`；默认配置见 `mdt_v10_multi/budget.py:92-93`。
- 新 Prompt：`mdt_v10_multi/prompts/orchestrator.md`；旧对照 Prompt 为 `orchestrator_legacy.md`。
- 离线脚本：`scripts/v10_1_chair_offline_r0_r4.py`。
- 离线总回执：`workspace/traces/v10_1_chair_cognitive_redesign/offline_r0_r4/offline_r0_r4.json`，本次读取时 SHA-256 为 `5b640acb0a9bc5412157a1216056c46c6654a1493e88d1c2ef41ed2ec0a3e42f`。
- 投影产物：同目录 `input_projection.json`、`retention_matrix.json`、`run.log`。
- 四次历史原始回执：`workspace/traces/v10_1_chair_semantic_reliability_20261204/frozen_9cf6cd0/controlled_experiment/invocations/<invocation>/provider_outputs.json`；请求在各自 `roles/orchestrator/provider_requests.json`。
- 四次调用的完整原始量化与归因见 `docs/v10.1/CHAIR_FAILURE_ATTRIBUTION_UPDATED.md`。

## 3. 历史问题如何映射到重设计

| 历史证据 | 重设计职责 | 当前证据状态 |
|---|---|---|
| B1/B2 行动正文完整，但 sequence/differences/dispositions 大量缺 required 字段 | 模型只表达整体判断、逐项处置、行动、依赖和缺口；不再生成 P/E、正式 Action ID、独立时间线或执行状态 | Schema/Prompt **VERIFIED**；真实效果 **NOT RUN** |
| D1/D2 的 action/rationale 单字化 | `semantic.py` 独立检查单字、占位、截断、重复和 Schema 字段名循环 | 离线拒绝 **VERIFIED**；生产接纳链 **IMPLEMENTED BUT NOT FULLY VERIFIED** |
| D2 某 `risks` 达 3,358 项 | 数组扩张、重复字符串、引用极端重复和重复 action 分层检测 | 离线拒绝 **VERIFIED**；跨病例误报率 **UNKNOWN** |
| 上游空壳 episode、重复 excerpt、收束循环 | `projection.py` 仅删除引用空壳、精确重复段落和严格尾部收束；其余默认保留 | R3 **VERIFIED**；临床等价仍 **REQUIRES CLINICAL REVIEW** |
| 模型重复抄写来源并维护跨对象 ID | `chair_assembly.py` 从 S 递归汇集 P/E，分配 A ID，绑定 J 与 action graph | 离线装配 **VERIFIED**；真实 Provider 输入/输出 **NOT RUN** |
| 拒绝不能由程序补写临床语义 | R1 对四次均保留 `UNMAPPABLE_WITHOUT_CLINICAL_REGENERATION` | **VERIFIED** |

**INFERRED：** 大型耦合契约与上游冗余是四次失败的重要条件，但不是已证明的唯一原因；删字段或去重不能预先保证解决 D1/D2 的独立正文退化。模型、Provider 工具层和 constrained decoding 的内部贡献仍为 **UNKNOWN**。

## 4. 新接口的实际分工

### 4.1 模型负责临床语义

`chair_schema.py:90-103` 的 `ChairSynthesis` 只有五个顶层字段：

1. `overall_assessment`：新综合，或对唯一 S 评估的原文采纳；
2. `specialist_dispositions`：对每个登记的 J 判断给出 adopt/conditional/correct/decline/no_effect；
3. `actions`：临床行动、理由、优先级、条件、风险、替代、药学要素及本答复内依赖；
4. `unresolved_issues`：影响决策的缺口及关联行动；
5. `no_action_reason`：与行动集合互斥的完整无行动理由。

模型可见引用是 S、J 和 request-local action key，不是 P/E、数组下标、内部路径或执行 ID。详细字段表见 `CHAIR_MODEL_FACING_SCHEMA.md`。

### 4.2 Runtime 负责工程绑定

- `projection.py` 生成模型视图、审计视图、J 注册表、retention ledger 和保留不变量结果。
- `chair_assembly.py` 从同一上游快照绑定 S→P/E、J→规范路径、action key→A ID，并生成 `MDTDraft`。
- 行动依赖必须唯一、无自环、无未知引用、无循环；隔离采用传递依赖闭包，不误删独立 sibling。
- 新综合和行动等 `provenance` 标为 `unresolved`；原文采纳的整体评估标为 `inherited`，不自动形成独审确认。
- `semantic.py` 只给出 PASS/WARNING/REJECT 和定位 findings，始终返回 `clinical_correctness=REQUIRES CLINICAL REVIEW`。

详见 `CHAIR_RUNTIME_BINDING_REPORT.md` 与 `CHAIR_SEMANTIC_VALIDATOR_REPORT.md`。

### 4.3 Prompt 与代码的一致性

`orchestrator.md:3-16` 明确禁止模型生成 P/E、正式 Action ID、时间线、执行状态和药学审核状态；要求每项 J 恰好一次处置，并保留 provisional、缺席意见和证据适用性边界。参数必须引用参数级 S，不得把行动级证据广播到剂量等参数。

**VERIFIED：** `fields.py` 已在 `OUTPUT` 登记 `ChairSynthesis`、在 `STAGES['orchestrator']` 选用该模型，并将 `independent_judgments` 纳入 `CHAIR_INPUT`；`contract.py::_fields` 将 `basis_refs` 绑定到当前 S 域、将 judgment keys 绑定到当前 J 域。`recovery.py::SemanticChairRecovery._validated` 已调用 `validate_semantics`，并把 REJECT findings 转为 Recovery problems。

**IMPLEMENTED BUT NOT FULLY VERIFIED：** 上述登记和调用存在，不等于实际 Provider 请求已正确发出或被接受。最新无 Provider 测试已覆盖并通过 projection on/off 共享 Prompt/Schema 的断言；真实 Prompt、实际 wire Schema 和完整生产链仍为 **NOT RUN**。

## 5. R0–R4 离线结果

| 组别 | 实际执行 | VERIFIED 结果 | 不得推出的结论 |
|---|---|---|---|
| R0 | 四次原始 arguments 对历史实际 Schema，并运行新语义校验 | Schema required 错误 B1/D1/D2/B2=`53/5/13/38`；语义均 REJECT；原答保留字段均为 true | 不是新调用；不是新 Schema 下模型表现 |
| R1 | 判断旧原答能否仅映射到新语义接口 | 四次均 `UNMAPPABLE_WITHOUT_CLINICAL_REGENERATION`；`new_provider_call_claimed=false` | 不能由 P/E 或 reasoning 补写判断、处置、行动与时序 |
| R2 | 对原始 arguments 独立运行 `validate_semantics` | 与 R0 中语义结果相同，是同一离线校验结果，不是新增样本 | PASS/REJECT 均不证明临床正确 |
| R3 | 对冻结 `revised_context.json` 投影 | 14,005→12,545 字符，减少 1,460（约 10.43%）；episodes 32→8；retention passed=true | 字符减少不等于临床等价或模型改善 |
| R4 | 人工构造一个合法 `ChairSynthesis`，再离线装配和校验 | Pydantic、结构、来源、语义均 PASS；`review→A1`；依赖隔离闭包=`[review]` | **输入是 CONSTRUCTED_CORRECTION_NOT_HISTORICAL_MODEL_OUTPUT，不是模型输出** |

R3 仅登记四个独立判断：J001/J002→放疗 S056/S057，J003/J004→药学 S064/S065。分子病理与神经外科仍为 failed/missing，不是阴性意见。

R4 的 `current_status/0`、`actions/0`、四条 dispositions 和 `decision_gaps/0` 都是 `unresolved`。回执仅记录可供独审的 canonical draft，**独立 Auditor 实际执行为 NOT RUN**；`final_readiness=NOT_RUN_PROVISIONAL_MISSING_SPECIALTIES`，不得写成 Final 通过。

## 6. 本次本地验证

**VERIFIED：** 在无 Provider、无网络、`PYTHONDONTWRITEBYTECODE=1` 下运行：

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m pytest -q -p no:cacheprovider \
  mdt_v10_multi/tests/test_chair_assembly.py \
  mdt_v10_multi/tests/test_chair_projection.py \
  mdt_v10_multi/tests/test_semantic_validation.py \
  mdt_v10_multi/tests/test_chair_recovery.py \
  mdt_v10_multi/tests/test_chair_production.py
```

结果为 **64 passed in 1.03s**，包括 `mdt_v10_multi/tests/test_chair_production.py::test_unprojected_and_projected_semantic_conditions_share_prompt_and_schema` 对 projection on/off 的 Prompt 与 `model_json_schema()` 一致性检查。

**VERIFIED：** `PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -c 'import mdt_v10_multi.pipeline'` 当前通过。上述测试覆盖合成装配、冻结投影、历史退化拒绝、Recovery 和 Fake/offline 生产路径，但全部不是生产 Provider 验收；真实完整链不能据此宣称已通过。

## 7. 后续验收方案（均为 PROPOSED / NOT RUN）

1. 冻结同一代码快照并复验 projection on/off 的 Prompt/Schema 一致性；既有生产导入、RequestContract、模型可见 J 白名单和 SemanticChairRecovery 接线也需纳入该快照验收。
2. 保存每次实际发送的 Prompt、Function Schema、请求指纹和原始响应，分别计量 function JSON、Schema、绑定、语义、专科覆盖、来源、时序、独审与发布安全。
3. 用同一输入比较 legacy/semantic、projection on/off 和必要模型条件；不得混用历史旧接口 A1/A2 计算新接口成功率。
4. 对 B1/B2 型字段缺失与 D1/D2 型正文退化分别设终点；增加多错误同现、非法 J/S/action、非目标字段保留、跨请求隔离和依赖 sibling 保留。
5. 显式 `strict` 的效果目前 **UNKNOWN / NOT RUN**；只能作为单独对照因素，不能替代内容充分性与安全检查。
6. 真实样本和跨病例结果出来前，不报告改善率、稳定模型排名或临床可用性；最终临床内容仍需独立专科和医生审阅。
