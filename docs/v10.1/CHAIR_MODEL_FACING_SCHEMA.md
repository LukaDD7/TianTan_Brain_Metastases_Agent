# Chair 模型可见 Schema 与请求契约

> **最终状态补充：** 新接口 B/C 的实际冻结请求 body、动态 Schema 与指纹均已保存并独立核验，二者 Schema 完全相同；但没有向 Provider 发送，故“实际接收/遵从/Runtime 接纳”仍 **NOT RUN**。D 的冻结 body 仅比 C 多 `function.strict=true`，因 enforcement 未验证而未执行。最终 V10.1 全量回归 542 项通过。

## 1. 文档边界

本文区分三种对象：

1. **VERIFIED 基础语义 Schema：** `mdt_v10_multi/chair_schema.py` 的 Pydantic 模型；离线回执 `new_schema.provider_schema` 是其 `ChairSynthesis.model_json_schema()`。
2. **IMPLEMENTED BUT NOT FULLY VERIFIED 生产请求 Schema：** 正常链应由 `RequestContract` 按当前快照再生成，不能直接把离线基础 Schema 称为已实际发送的 Provider Schema。
3. **NOT RUN 新接口真实请求：** 当前没有新接口真实 Provider 请求/响应回执，本文不预写 function、Schema 或语义通过率。

当前 `fields.py` 和 `contract.py` 已登记 `ChairSynthesis`，`recovery.py` 已定义 `SemanticChairRecovery`，生产导入检查通过；最新无 Provider 扩大测试为 **64 passed in 1.03s**，包括 projection on/off 共享 Prompt/Schema 的生产测试，但真实完整链尚未验收。所有临床输出仍 **REQUIRES CLINICAL REVIEW**。`INFERRED/PROPOSED/UNKNOWN` 分别表示推断、建议和未知，不当作实测事实。

## 2. 顶层模型

`ChairSynthesis`（`chair_schema.py:90-103`）继承 StrictModel，禁止额外字段；以下五项全部 required：

| 字段 | 类型 | 模型职责 |
|---|---|---|
| `overall_assessment` | `OverallAssessment` | 整体临床判断或唯一来源的原文采纳 |
| `specialist_dispositions` | `list[ChairDisposition]` | 对本请求每个 J 的临床处置 |
| `actions` | `list[ChairAction]` | MDT 行动集合与本答复内依赖 |
| `unresolved_issues` | `list[UnresolvedIssue]` | 影响决策的缺口及行动关联 |
| `no_action_reason` | 非空字符串或 null | 无行动时的完整理由 |

交叉约束：有 actions 时 `no_action_reason` 必须为 null；actions 为空时必须给出非空理由。该约束由 model validator 和 `semantic.py` 双重检查。

模型不再生成旧接口的 `current_status/timeline/sequence/specialist_differences/uncertainties`，也不生成 `p_refs/e_refs/action_id/pharmacy_match/pharmacy_review_status`。分歧通过 disposition 内的 `difference + related_judgment_keys` 表达；时序通过 action 的 `depends_on + coordination` 表达。

## 3. 请求内引用词法

| 类型 | 正则/含义 | 绑定者 |
|---|---|---|
| `SemanticKey` | `^[a-z\u3400-\u9fff][a-z0-9_\-\u3400-\u9fff]{0,47}$` | action key、depends_on、action_keys |
| `JudgmentKey` | `J` 加至少三位数字（该分支无 48 字符上限），或小写开头的描述 key（最长 48 字符） | judgment_key、related_judgment_keys |
| `SpecialistRef` | `^S[0-9]{3,}$` | basis_refs |

这些是语法约束，不等于引用存在或临床支持成立。`chair_assembly.py` 再检查 S/J/action 是否属于同一请求快照、是否重复、依赖是否成环；真实可见允许值来自当前 context，而不是模型自行创造。

## 4. 嵌套字段清单

### 4.1 OverallAssessment

- required：`statement`、`basis_refs`。
- `statement=null` 表示原文采纳，必须恰好一个 S；该 S 必须有非空 `statement`，由 Runtime 原文复制并标记 inherited。
- `statement` 为非空字符串时表示新综合，至少一个 S；装配后其来源并集必须含至少一个 P，并标记 unresolved。
- 不能以整份 specialist opinion 作为原子 basis；不能使用未知 S。

### 4.2 ChairDisposition

required：`judgment_key`、`disposition`、`rationale`。

可选/默认：`basis_refs=[]`、`difference=null`、`related_judgment_keys=[]`。

- disposition 枚举：`adopt/conditional/correct/decline/no_effect`。
- `correct` 必须有显式 S basis；装配时只采用这些明确依据，不把被纠正 target 当作纠正支持。
- `difference` 与 `related_judgment_keys` 必须同时为空或同时有值；装配要求相关 J 存在、至少两个不同的 completed roles。
- 每个登记的 J 必须恰好一个 disposition；这是装配约束，不是靠数组长度自行保证。

### 4.3 ChairAction

required：`action_key`、`action`、`rationale`、`kind`、`intent`、`basis_refs`。

| 字段 | 内容 |
|---|---|
| `kind` | testing/followup/surgery/radiation/systemic/supportive/perioperative/urgent |
| `intent` | consider/conditional/defer/avoid |
| `priority` | preferred/alternative/supporting；默认 supporting |
| 临床正文数组 | prerequisites、risks、alternatives，默认空 |
| 依赖 | depends_on 默认空；非空时 coordination 必须为非空文本 |
| 药学/操作 | components、procedure、pharmacy_conditions、pharmacy_change |
| 参数 | parameters，元素为 ChairParameter |

`components` 的每项 DrugComponent 使用一个已确认的英文通用成分名，并保留确切产品后缀；病历名称不确定时保持原文，route/formulation 可为 null。`procedure` 可含 name 与 pharmacy_risk。模型不填写药学匹配或审核状态。

`basis_refs` 在基础 Schema 中可为空数组，但装配要求行动来源并集至少含一个 P；因此“Pydantic 可 parse”不等于可接纳。

### 4.4 ChairParameter

required：`name`、`value`、`conditions`、`basis_refs`；`unit` 可空。

- `conditions` 和 `basis_refs` 均至少一项。
- 不允许模型直接写 `e_refs`。
- 装配时每个 basis 必须指向参数级 S，且对象至少含 `name/value/conditions/e_refs`；参数自己的 E 并集不能为空。
- 行动级证据不会自动广播给参数。

### 4.5 UnresolvedIssue

required：`missing_information`、`why_it_matters`、`how_to_obtain`、`responsible_specialty`、`decision_branch`；`action_keys=[]` 可选。

装配检查 action key 不重复且必须存在，再映射为正式 action IDs。责任专科短文本在语义校验中不套用普通短正文/单英文 token 警告，但空白、占位等仍可拒绝。

## 5. Prompt 对齐

`mdt_v10_multi/prompts/orchestrator.md` 与上述职责一致：

- 不生成 P/E、正式 Action ID、时间线、执行状态或药学审核状态；
- 每个 J 恰好一个处置，correct 使用明确纠正依据；
- 真实行动关系用 depends_on，临床时序/触发条件用 coordination；
- provisional 只形成受限综合，missing/failed 不是阴性；
- 临床正文不得单字、占位、截断、Schema 字段名循环或无意义重复；
- 保留实际暴露、治疗线、疗效、偏好、证据适用性和关键阴性发现。

**VERIFIED：** `fields.py` 已将 `ChairSynthesis` 登记到 `OUTPUT` 和 `STAGES['orchestrator']`，`CHAIR_INPUT` 已包含 `independent_judgments`；`contract.py::_fields` 将 S/J 引用绑定为当前请求快照的允许值。因此 Prompt 所需 J 已具备模型请求视图入口，基础语义模型也有生产 RequestContract 映射。

**IMPLEMENTED BUT NOT FULLY VERIFIED：** projection on/off 共享 Prompt/Schema 的生产测试已通过；B/C 冻结待发送 body、动态 Schema 与指纹已保存并核验。由于 B/C 未发送，Provider 实际接收、模型遵从和真实 Runtime 接纳仍为 **NOT RUN**，不能由代码登记、冻结 Schema 或 Fake 测试推断真实请求已成功。

## 6. 离线 Schema 回执的正确读法

`offline_r0_r4.json:new_schema` 记录：

- 顶层五项与本文一致；
- `contains_p_refs=false`、`contains_e_refs=false`；
- `provider_schema` 保存基础模型的完整 JSON Schema。

这里的键名 `provider_schema` 不能证明它曾被 Provider 实际接收。R4 使用人工构造对象调用 `ChairSynthesis.model_validate()`，不是 wire function 调用。实际生产 wire Schema 的生成、严格枚举绑定、Provider 接受和模型遵从均为 **IMPLEMENTED BUT NOT FULLY VERIFIED / NOT RUN / UNKNOWN**。

## 7. 验收要求（PROPOSED，当前 NOT RUN）

1. 保存实际 `roles/orchestrator/request_1.json` 和 Provider request body，确认五项 Schema、J 可见性、同一 S 快照和无 P/E/执行字段。
2. 对首答与定点修复使用同一请求快照；验证非法 S/J/action、同现多错、非目标字段保留和跨请求隔离。
3. 分别记录 function JSON、基础/实际 Schema、Runtime assembly、内容充分性和独审，不以 `finish_reason` 代替成功。
4. 新旧接口真实对照、显式 strict 对照、跨病例和临床评审均未运行，不预写通过率或临床结论。
