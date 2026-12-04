# Chair 语义校验器报告

> **最终状态补充：** A_flash_1 的 Provider 原始 arguments 已含重复循环，当前校验器在 fresh replay 中给出 `repetition_loop` REJECT，证明它不是 Runtime 裁切产生；这只是一例旧接口真实检测，不是新接口或跨病例准确率。A_pro_1 无响应候选，语义为 **NOT_EVALUABLE**。B/C/D 真实校验均 **NOT RUN**。最终 V10.1 全量回归 542 项通过。

## 1. 定位与结论

`mdt_v10_multi/semantic.py::validate_semantics` 是结构校验之上的保守规则层，输出 `PASS/WARNING/REJECT` 和可定位 findings。它检查正文可理解性、重复/扩张、重复行动和行动引用图，不推断临床正确性。

**VERIFIED：** 四次历史原答在 R0/R2 中均为 REJECT；D1/D2 的单字、重复引用和 3,358 项 risks 能被独立规则识别。R4 的人工构造输入为 PASS，但它不是模型输出。

**IMPLEMENTED BUT NOT FULLY VERIFIED：** 当前 `semantic.py` 有离线脚本与测试证据，`recovery.py::SemanticChairRecovery._validated` 已将语义 findings 接入 Recovery；最新无 Provider 扩大测试为 **64 passed in 1.03s**，包括 projection on/off 共享 Prompt/Schema 的生产测试。真实 Provider 修复、隔离或接纳结果 **NOT RUN**，不能把离线 REJECT/PASS 或 Fake 测试等同于真实生产结果。

**REQUIRES CLINICAL REVIEW：** 每次返回都固定包含 `clinical_correctness='REQUIRES CLINICAL REVIEW'`，PASS 也不例外。

`INFERRED` 表示未经隔离实验的解释；`PROPOSED` 表示后续验证建议；`UNKNOWN` 表示误报、漏报或真实效果未知；`NOT RUN` 表示实验未执行。

## 2. 返回契约

`semantic.py::validate_semantics(value, *, schema=None)`：

- 非 dict 候选：`invalid_candidate_type`，REJECT。
- 任一 finding 为 REJECT：总状态 REJECT。
- 无 REJECT 但有 WARNING：总状态 WARNING。
- 无 findings：PASS。
- finding 含 `status/path/code/reason`；相同行去重，路径以 `/` 连接。
- 接受 Pydantic BaseModel 并先转 JSON；不修改输入来“修复”正文。

WARNING 不是临床通过，REJECT 也不是程序可以自行补写临床内容的授权。

## 3. 正文充分性

`_content_walk()` 递归检查：

- 标量：`action/rationale/statement/assessment/missing_information/why_it_matters/how_to_obtain/decision_branch/responsible_specialty/no_action_reason/coordination/difference`。
- 字符串数组：`prerequisites/risks/alternatives/pharmacy_conditions/conditions/uncertainties/limitations`。

底层 `content.py::assess_content` 将以下情况判为 degenerate，并映射为 REJECT：空白/纯标点、纯数字符号、占位符、重复循环、末尾截断片段、单个孤立汉字、非字符串。`semantic.py` 对应代码包括 `blank_content/placeholder_content/repetition_loop/incomplete_fragment/single_character_content/non_narrative_content/non_string_content`。

短但有潜在临床意义的表达不统一按字符数拒绝：`观察` 等短中文和单英文 token 产生 WARNING；`current_status/timeline/patient_findings` 的短 statement，以及 `responsible_specialty`，关闭普通短中文和单英文 token 检查。这样保留“性质待定”等短事实与专科名称的场景区分。

数组正文逐项最多检查 64 个不同 marker，避免退化大数组造成额外放大；数组本身另受扩张和重复规则约束。

## 4. 数组、重复与 Schema 词汇循环

`_array_checks()` 使用以下确定性阈值：

| 规则 | 阈值/条件 | 结果 |
|---|---|---|
| `array_expansion` | 任意数组 >512；或 LIST_NARRATIVE_FIELDS >128 | REJECT |
| `large_array` | 未触发上条且数组 >64 | WARNING |
| `extreme_reference_repetition` | 引用数组 >=32；最高频 >=16，或最高频 >=8 且重复项占比 >=0.5 | REJECT |
| `repeated_string_items` | 非引用纯字符串数组最高频 >=3 | REJECT |
| `duplicate_string_items` | 非引用纯字符串数组最高频=2 | WARNING |
| `schema_field_name_loop` | 至少 3 个不同 Schema/兄弟字段名且总计至少 3 次进入字符串数组 | REJECT |

引用字段包括 `p_refs/e_refs/basis_refs/action_refs/action_ids/action_keys/depends_on/related_judgment_keys`。这些阈值是工程防护，不是临床最佳长度。

`_duplicate_actions()` 对 action 做规范化签名，忽略 request/formal ID、P/E、药学执行状态及前提/风险/替代/药学条件等指定字段；若剩余临床提案完全相同，则后项 `duplicate_action` REJECT。它不能判断两个不同措辞的方案是否在临床上重复。

## 5. 行动引用图

`_dependency_checks()` 检查：

- 重复 action key/action ID；
- actions 为空而理由缺失，或有行动却给 no_action_reason；
- sequence 至少一个有效行动引用；sequence/decision_gaps/unresolved_issues 的引用类型、重复和未知 key；
- actions.depends_on 的类型、重复、自依赖、未知 key；
- 显式依赖图循环。

它兼容旧字段 `action_refs/action_ids` 与新字段 `action_keys/depends_on`，发现非法对象引用时给定位 REJECT 而不是校验器崩溃。Pydantic 和 `chair_assembly.py` 仍须独立执行各自约束，语义函数不替代它们。

## 6. 四次历史原答的 R2 结果

来源：`workspace/traces/v10_1_chair_cognitive_redesign/offline_r0_r4/offline_r0_r4.json:R2`。这是对旧原答的离线分析，不是新接口模型输出。

| 调用 | 总状态 | findings | 主要代码精确计数 |
|---|---|---:|---|
| B1 | REJECT | 4 REJECT / 0 WARNING | missing_action_reference=4 |
| D1 | REJECT | 66 REJECT / 3 WARNING | single_character_content=59；incomplete_fragment=3；placeholder_content=1；extreme_reference_repetition=2；missing_action_reference=1；duplicate_string_items=1(WARNING)；large_array=2(WARNING) |
| D2 | REJECT | 46 REJECT / 19 WARNING | single_character_content=36；array_expansion=1；repeated_string_items=1；schema_field_name_loop=1；extreme_reference_repetition=1；missing_action_reference=4；unknown_action_reference=2；short_english_expression=19(WARNING) |
| B2 | REJECT | 6 REJECT / 0 WARNING | missing_action_reference=6 |

D1 的 59 个单字 finding 不只包括 12 个 action/rationale，还包括其他决策缺口、前提、风险和不确定性字段；不能用“12 个单字”替代完整 findings 计数。D2 的 19 个短英文 WARNING 与 46 个 REJECT 分开计量。

B1/B2 的完整 action 正文不会因尾部缺引用而被误述为全文退化；D1/D2 则证明仅减 P/E 字段不足以覆盖正文失败。

## 7. 正常文本、R4 与临床边界

**VERIFIED：** 合成测试中“复查脑部增强MRI”及长不确定性说明可 PASS；“观察”为 WARNING；“调/左”为单字 REJECT。空白、TBD、具体原因待定、N/A（待补）等占位被拒绝；未知行动、重复依赖、自依赖、重复 action、空决策和冲突 no_action_reason 均有定位测试。

R4 人工构造样例 `semantic.status=PASS`、`findings=[]`，同时仍带 `REQUIRES CLINICAL REVIEW`。它只说明该构造文本未触发当前规则，不能证明：

- 真实模型已能在新 Schema 下生成完整临床语义；
- PASS 对临床错误、来源错配或证据不适用有检出能力；
- 当前生产 Recovery 已按 WARNING/REJECT 正确修复或隔离；
- Final Readiness、独立 Auditor 或发布安全通过。

这些真实效果均为 **NOT RUN / UNKNOWN**。

## 8. 本地验证和生产状态

本次无 Provider、无网络运行：

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m pytest -q -p no:cacheprovider \
  mdt_v10_multi/tests/test_chair_assembly.py \
  mdt_v10_multi/tests/test_chair_projection.py \
  mdt_v10_multi/tests/test_semantic_validation.py \
  mdt_v10_multi/tests/test_chair_recovery.py \
  mdt_v10_multi/tests/test_chair_production.py
```

结果 **64 passed in 1.03s**，包括 `test_unprojected_and_projected_semantic_conditions_share_prompt_and_schema` 对 projection on/off 的 Prompt 与 `model_json_schema()` 一致性检查。该合计数不是语义校验器单独测试数，也不是真实样本准确率。

**IMPLEMENTED BUT NOT FULLY VERIFIED：** `recovery.py` 已定义 `SemanticChairRecovery`，其 `_validated` 已调用 `validate_semantics`，并把 REJECT findings 转为 Recovery problems；生产导入也通过。但语义修复和隔离的真实效果仍为 **NOT RUN / UNKNOWN**，上述无 Provider 测试全绿也不能宣称完整 Runtime 已通过。

## 9. 后续验证（PROPOSED / NOT RUN）

1. 在真实首答和定点修复同一快照中接入语义结果，分别记录检测、修复尝试、应用、隔离、接纳和失败。
2. 验证同现多错、非目标字段保留、非法 J/S/action、依赖 sibling 保留、跨请求隔离和下游 Auditor/Readiness 安全出口。
3. 用真实多样化文本评估短临床事实、英文药名/基因名和合理重复前提的误报，以及换措辞重复、临床错误但语句通顺的漏报；当前误报率/漏报率 **UNKNOWN**。
4. 真实 Provider、新旧接口、跨病例和医生验收均尚未运行，不预写改善率、临床安全性或模型排名。
