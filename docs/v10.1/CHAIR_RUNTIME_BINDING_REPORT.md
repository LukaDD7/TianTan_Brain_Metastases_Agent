# Chair Runtime 确定性绑定报告

> **最终状态补充：** `SemanticChairRecovery` 已定义并接入；V10.1 542 项、V10.0 82 项回归通过。真实新接口 Binding/Auditor 链因 B/C 未发送而 **NOT RUN**。A_flash_1 的旧接口候选在 fresh replay 中被拒绝，A_pro_1 无候选；二者均未形成 canonical output、未发布。

## 1. 结论

`mdt_v10_multi/chair_assembly.py` 将请求内 `ChairSynthesis` 装配为规范 `MDTDraft`，把模型语义与正式身份、来源展开、对象路径和下游结构分离。程序可以绑定和拒绝，不能补写临床判断。

**VERIFIED：** R4 的人工构造样例完成 Pydantic 装配、结构、来源与语义校验，`review→A1`。当前生产导入通过，最新扩大后的无 Provider 测试为 **64 passed in 1.03s**。

**IMPLEMENTED BUT NOT FULLY VERIFIED：** Recovery、RequestContract 和 J 请求白名单已有实现，projection on/off 共享 Prompt/Schema 的生产测试也已通过；真实 Provider 首答→装配→独审→发布完整链 **NOT RUN**。R4 不是模型输出，也不是 Auditor/Final 通过。

所有 provenance 和校验均不证明临床正确，仍 **REQUIRES CLINICAL REVIEW**。`INFERRED/PROPOSED/UNKNOWN/NOT RUN` 不用于冒充已验证结果。

## 2. 装配输入与快照身份

入口 `assemble_chair_draft(synthesis, payload)`（`chair_assembly.py:206-364`）先复验 `ChairSynthesis`，再从同一 payload 建立：

- S 对象表：递归索引 `upstream_opinions` 中带 `source_id` 的对象；重复 S 直接失败。
- J 表：`independent_judgments` 的 key 必须唯一，`source_ref` 必须存在，且 registry 的规范 `source_paths` 必须能解析。
- completed roles：仅 `execution_status=completed` 且有 opinion 的角色；分歧不能使用 failed/missing 角色。
- action graph：key 唯一，depends_on 不重复、无自依赖、无未知 key、无循环。

整份带 `opinion + role` 的 specialist record 不能作为原子 basis。S 必须指向具体对象；缺失临床语义不能由 Runtime 从 P/E 推导。

## 3. S→P/E 来源展开

`_source_union()` 和 `_combined_sources()`（`chair_assembly.py:30-67`）递归收集 basis 对象内的 `p_refs/e_refs`，保持首次出现顺序去重，并检查：

- S 必须存在；P/E 引用值必须是字符串；对应字段必须是 list。
- overall assessment 与每个 action 的来源并集至少含一个 P。
- 模型不提供 P/E，Runtime 不根据文本相似度猜来源；只展开明确 S 对象已有引用。

这减少抄写，但不自动证明新综合或纠正获得临床支持。新对象仍为 unresolved，需下游审核。

## 4. 各规范对象的绑定

### 4.1 整体评估

- `statement=null`：只取唯一 S 的原始 statement，生成一条 `current_status`，`provenance['current_status/0']='inherited'`。
- 新 statement：保留模型文本并合并 S 来源，标为 `unresolved`。
- 两种情况都要求至少一个 P；原文采纳的 S 没有有效 statement 时失败。

### 4.2 行动与正式 ID

`action_mapping` 按 actions 当前顺序分配 `A1...An`。行动正文、kind、intent、priority、前提、风险、替代、成分、操作和药学条件被结构化复制；P/E 来自 S 并集，action 的 provenance 为 unresolved。

参数单独绑定：每个 parameter basis 必须是含 `name/value/conditions/e_refs` 的参数级 S，且 E 非空；模型提交的 name/value/unit/conditions 与参数自身 E 合并，不能借用其他行动或参数的证据。

### 4.3 依赖与 sequence

`depends_on` 表达本答复内真实前提，`coordination` 表达临床时序/触发。对有 coordination 的行动生成 `SequenceStep`：

- `action_ids=[当前行动, 直接依赖...]` 的正式 A ID；
- P/E 为上述行动来源的有序并集；
- provenance 为 unresolved。

依赖图检查覆盖全图；sequence 的行来源只合并当前行动及其直接依赖，不把间接依赖静默写成直接引用。

### 4.4 J 处置与分歧

- 每个 J 必须恰好一个 disposition，缺项、重复、未知 J 都失败。
- target 使用 registry 中的规范路径，例如 `specialists/<role>/...`，模型不填写该内部路径。
- `correct` 仅展开显式 basis；其他 disposition 展开 target S 加显式 basis。
- rationale 写入规范 disposition statement，provenance 为 unresolved。
- difference 将当前 J 与 related J 绑定，角色由对象确定且至少两个不同 completed roles；生成 `SpecialistDifference`，不伪造成员或缺席意见。

### 4.5 决策缺口与空字段

`unresolved_issues` 映射为 `decision_gaps`，action_keys 必须不重复且存在，再换成正式 A ID。新装配的 `timeline=[]`、`uncertainties=[]`；`no_action_reason` 按模型显式值进入规范稿。程序不从空 actions 自动编造理由。

## 5. 隔离闭包与非目标保留

`dependency_isolation_closure()`（`chair_assembly.py:173-193`）从被拒 action 出发，纳入所有传递 dependent；独立 sibling 不在闭包内。`isolate_actions()`：

- 保留未受影响的原始 action 对象，不改写非目标字段；
- 未知隔离 key 失败；
- 若所有 actions 都被隔离，抛出“需要新的 Chair 决策”，不能自动转成 no-action。

**IMPLEMENTED BUT NOT FULLY VERIFIED：** 这些规则有合成测试和 R4 单节点闭包证据，`SemanticChairRecovery` 已定义并接入；真实新接口多错误修复、隔离回执和跨请求隔离仍 **NOT RUN**。

## 6. R4 逐项复核

来源：`workspace/traces/v10_1_chair_cognitive_redesign/offline_r0_r4/offline_r0_r4.json:R4`；构造输入见 `scripts/v10_1_chair_offline_r0_r4.py:73-113`。

| 项目 | 回执结果 | 解释 |
|---|---|---|
| input_status | CONSTRUCTED_CORRECTION_NOT_HISTORICAL_MODEL_OUTPUT | 人工构造，不是四次原答或新模型答复 |
| Pydantic / structure / source | PASS / PASS / PASS | 仅该构造样例的离线校验 |
| action_mapping | `{'review':'A1'}` | 请求内 key 到正式 ID |
| semantic | PASS，findings=[] | 无规则 findings；临床仍需审阅 |
| dependency closure | `['review']` | 单行动隔离闭包 |
| auditor_input | canonical MDTDraft，unresolved provenance | 仅准备独审对象，未自动确认 |
| final_readiness | NOT_RUN_PROVISIONAL_MISSING_SPECIALTIES | Final 未运行且本输入缺两科 |

provenance 精确为：`current_status/0`、`actions/0`、`specialist_dispositions/0..3`、`decision_gaps/0` 全部 `unresolved`。R4 没有 inherited overall assessment，也没有真实 Auditor 执行结果。

## 7. 下游链与当前验证状态

设计上，`pipeline.py` 的 `chair_validator` 还应执行 disposition/结构、P/E 合法性和药学状态处理；`audit()` 与 `audit_matches()` 将独审和当前 run/draft 指纹配对；`execute()` 在 Chair 前设置 final/provisional readiness，缺专科不得借装配通过变成 Final。

**VERIFIED：**

1. `import mdt_v10_multi.pipeline` 当前通过，`recovery.py` 已定义 `SemanticChairRecovery`。
2. `contract.py` 与 `fields.py` 已登记新 `ChairSynthesis`，并将 S/J 引用绑定到当前请求快照。
3. `fields.py:CHAIR_INPUT` 已包含 `independent_judgments`。
4. `recovery.py::SemanticChairRecovery._validated` 已调用 `validate_semantics`，并将 REJECT findings 转为 Recovery problems。

**IMPLEMENTED BUT NOT FULLY VERIFIED：** 最新扩大后的无 Provider 测试为 **64 passed in 1.03s**，其中 `test_unprojected_and_projected_semantic_conditions_share_prompt_and_schema` 已通过 projection on/off 的 Prompt 与 `model_json_schema()` 一致性检查。这些 Fake/offline 测试不能当作真实链路通过。

因此完整 Runtime 尚未验收；真实 Provider 首答、独立 Auditor、修订、跨请求配对和发布安全均为 **NOT RUN**。

## 8. 后续验证（PROPOSED / NOT RUN）

冻结同一请求快照后，至少验证：未知/重复 S、J、action；缺 disposition；correct 不继承被纠正来源；参数广播失败；DAG 环；同现多错；隔离传递 dependent 且保留 sibling；全隔离不自动 no-action；非目标字段原样保留；跨请求陈旧引用失败；独审只接受同 run/draft 指纹。随后才运行真实 Provider 组件和临床流程验收，不预写通过率。
