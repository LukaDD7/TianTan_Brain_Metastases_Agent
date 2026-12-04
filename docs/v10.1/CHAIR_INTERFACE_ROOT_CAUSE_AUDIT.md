# V10.1 Chair 接口根因审计

## 结论摘要

**VERIFIED：四次受控调用的 0/4 不是单一“模型能力不足”，也不能归因于 JSON 解析或 Runtime 把完整答案改坏。** 原始 Function Arguments 在 Runtime 处理前就已经缺字段、退化为单字或形成重复循环。与此同时，现有接口把临床综合、证据引用、时序组织、专科处置和药学执行细节装入同一个大型事务对象；输入又包含明显的上游重复与退化文本。这些因素共同构成了失败条件。

**INFERRED：当前最直接的接口层根因是 Chair 输出契约过载及跨字段耦合，最直接的输入层根因是未抑制的上游冗余。** Flash 的失败高度集中在尾部的 `sequence`、`specialist_differences`、`specialist_dispositions`，而不是所有临床正文都不会生成；Pro  additionally 出现行动正文单字化和大规模重复，说明删引用字段不可能单独解决全部问题。

**UNKNOWN：四次样本不能区分模型内部生成、Provider 工具调用实现和 constrained decoding 对结构化字段缺失的相对贡献；也不能据此对所有模型作普遍能力排名。** 四次均成功返回可解析的 function-call JSON object，只证明传输和工具调用外层工作，不证明 Function Schema 任务完成。

## 1. 审计范围与证据边界

- 当前实测分支：`v10-multi-specialist-mdt`。
- 当前实测 HEAD：`c6f310d637e961ca3081c439e3b0a1e836a760a3`；工作区在审计开始时干净。
- 四次实验冻结源码：`9cf6cd08270a8c4b91757a58e0628a5d20e00008`。当前 HEAD 与实验源码不同，不能把当前实现的行为倒推到历史回执。
- 实验输入：`SYNTHETIC_MDT_CASE_001` 与 Run 2 `20261203T102644_a470c819e9f7` 快照；`synthesis_mode=provisional`。
- 分子病理和神经外科在快照中失败，始终作为缺席意见，不得伪造为阴性意见。
- 原始证据目录：`workspace/traces/v10_1_chair_semantic_reliability_20261204/frozen_9cf6cd0/controlled_experiment/`。
- 四次调用：B1、D1、D2、B2；Flash 与 Pro 各两次，除模型外请求配置一致，`max_tokens=32768`、`temperature=0`、`reasoning_effort=low`、`stream=false`。
- 本轮直接读取原始 `provider_outputs.json`，用原始 `wire_arguments` 对当次实际 Provider Schema 离线重算；未联网、未调用 Provider、未修改生产代码、未把 replay 当作新模型实验。

状态含义：`VERIFIED` 为源码或原始回执直接支持；`INFERRED` 为有证据的因果解释但未做隔离实验；`UNKNOWN` 为当前材料不能确定；`NOT RUN` 为本轮明确未执行。

## 2. 六专科到 Chair 的真实链路

| 阶段 | 真实职责与数据流 | 代码证据 | 对 Chair 的影响 |
|---|---|---|---|
| Imaging | 从患者记录形成影像发现、病灶、日期、对照和限制 | `prompts/roles/imaging.md`；`mdt_v10_multi/interface.py:51-70` | 完整 `patient_findings` 与 `specialty_details` 均进入 Chair，同一事实可见于多个语义层级 |
| Primary Oncology | 整理病理、治疗 episode、实际药物、疗效和主诊判断 | `prompts/roles/primary_oncology.md` | 本快照产生 32 个 episodes，其中大量只有引用和日期，显著增加输入噪声 |
| Molecular Pathology | 上游 Foundation 角色；本次失败 | `missing_opinions` 与 `upstream_opinions` 同时保留失败状态 | Chair 不得整合或虚构其意见 |
| Neurosurgery | 接收上游 Foundation 后形成手术判断；本次失败 | 同上 | 缺席不是“不建议手术” |
| Radiation | 接收 Foundation，形成既往照射和放疗计划判断 | `prompts/roles/radiation.md` | 本次交接中已有长收束循环，Chair 输入在调用前已受污染 |
| Oncology Pharmacy | 接收上游信息，核对实际药物和药学目标 | `interface.py:78-142`；`pipeline.py:508-513` | Chair 同时收到完整药学 opinion、compact checks 和 pharmacy targets |
| Evidence freeze | Chair 前冻结患者与证据快照，Chair 本身不再检索 | `pipeline.py:873-888`；`evidence.py:364-413,585-594` | 本例冻结 3 个 E；E0003 与 E0001/E0002 有整段重复 |
| Chair | 对完整 payload 做一次大型结构化生成 | `pipeline.py:495-524`；`models.py:412-446` | 同时生成九类顶层输出并满足跨字段引用与专科覆盖约束 |
| Binding / Recovery | S 水合、action key 转正式身份、action refs 绑定 | `contract.py:219-238`；`recovery.py:319-392` | 能绑定已有对象，但不能恢复模型未生成的 statement/disposition/action_refs |
| Validation | 校验引用、时序、药学及专科处置覆盖 | `decision.py:79-116`；`validation.py` | 失败时拒收是正确的 fail-closed；不是原始字段缺失的制造者 |
| Readiness / Publication | Final 前确定性检查；Provisional 限制发布 | `safety.py:77-117`；`pipeline.py:719-835` | 当前缺失两科时不应成为 Final，本实验也未生成可发布临床决策 |

`LocalReferences.specialist_view()` 并不是只传一个精简摘要：它把上游 handoff 整体序列化，再给具体条目分配 S 引用（`interface.py:51-70`）。因此“上游已经整理”不等于“Chair 收到的是去重后的临床上下文”。

## 3. 根因分层

### R1. 输出契约是过载的事务对象 — VERIFIED

冻结 Provider Schema 有 18 个 `$defs`、66 个属性定义位置和 31 个 required 槽位；仅一个 `MDTAction` 就有 16 个属性。顶层九类对象同时要求：

1. 患者当前状态；
2. 时间线；
3. 行动集合；
4. 行动时序；
5. 专科分歧；
6. 专科逐项处置；
7. 决策缺口；
8. 不确定性；
9. 无行动理由。

其中多类对象又要求 statement、P/E 引用、S target 或 action refs。问题不只是字段数量，而是模型必须在同一次生成中维持多种跨字段不变量。例如 action key 同时被 actions、sequence 和 decision gaps 使用；disposition 又必须指向真实 S 条目并满足专科覆盖（`decision.py:100-116`）。

**证据支持的影响：** B1/B2 的 action、rationale、decision gaps 和 uncertainties 可以完整生成，但尾部 sequence/differences/dispositions 大量只剩引用。这与长结构化输出后段的跨字段维护失败一致。

**不能推出的结论：** 尚不能证明“只要减少字段，所有模型就会通过”，也不能把 D1/D2 的单字行动归因于 P/E 引用本身。

### R2. 上游交接在 Chair 前已存在重复、空壳和生成退化 — VERIFIED

实际 Chair user payload 为 14,005 字符，其中 `upstream_opinions` 为 10,085 字符，占 72.0%。具体包括：

- Imaging 第一条 finding 的 statement 为 1,286 字符，包含大量“不再重复、结束、本条到此为止”等收束文本。
- Radiation 第一条 finding 为 515 字符，也有大段同义收束循环。
- Primary Oncology 有 32 个 episodes；24 个只有 `source_id + p_refs`，30 个至多再带日期。它们不会被 `independent_judgment_targets()` 自动当成独立临床判断，因为该函数只选 assessment/proposed_actions/decision_gaps 和指定专科字段（`decision.py:79-97`）；但它们仍完整占用 Chair 输入。
- 三条证据的七段 excerpt 只有三段唯一文本；E0003 重复了 E0001/E0002 的段落。

这不是 Chair 自己“复述上游”才产生的全部问题；部分重复在上游输出中已经存在，Chair 只是被迫再次阅读它们。

### R3. 输入中的必要关联与不必要的正文重复混在一起 — VERIFIED

患者 P 原文只出现一次，S 引用也只是每条一次；不能把所有 P/E/S 出现都称为重复。真正的问题是：

- 同一患者事实先以 P 出现，再以多个专科的自然语言转述出现，有时又在专科 details 中结构化重复。
- Pharmacy 的完整 opinion、compact checks 和 targets 有重复，但这三部分分别承担原判断、绑定状态和执行范围，不能仅靠去重文本删除。
- `missing_opinions` 与 `upstream_opinions` 的失败记录重复仅 112 字符，属于低优先级；显式缺失列表对安全有独立价值。

详细量化见 `CHAIR_INPUT_DUPLICATION_MATRIX.md`。

### R4. 模型输出存在独立于接口缺字段的退化 — VERIFIED

- B1/B2：复杂临床正文基本完整，缺失集中于高结构密度尾部字段。
- D1/D2：原始 action/rationale 直接出现“由、调、获、安、两、缺、当”等单字；不是 Pydantic、Normalization 或 Recovery 裁剪产生。
- D2：原始某 action 的 `risks` 有 3,358 项，并伴随大规模重复。

因此至少需要把“引用/跨字段失败”和“正文生成退化/循环”作为两个失效模式分别验证。

### R5. Function Calling 外层成功不能作为任务成功 — VERIFIED

四次均满足：

- function 名匹配；
- arguments 是 JSON object；
- `finish_reason=tool_calls`；
- Provider 返回完整响应 envelope。

但四次原始 arguments 均未通过当次实际 Schema。故“支持 Function Calling”只说明能选择函数并返回 JSON，不说明能稳定满足本任务的 Schema 和语义约束。当前证据不支持“Provider 完全不支持 Function Calling”，也不支持“模型已经通过、只是 Runtime 误拒”。

### R6. Runtime 拒收是结果保护，不是本次原始缺字段的来源 — VERIFIED

原始 `wire_arguments` 在 Runtime 之前就缺少 required 字段。Schema 校验、Pydantic、Recovery 无法把不存在的 statement 或 disposition 恢复出来。S adoption 和 action binding 能减少模型抄写工作（`contract.py:85-96,219-238`），但不能替模型作临床处置或创造行动时序。

需要保留的边界：Runtime 可确定性分配正式 ID、绑定引用、检查完整性和隔离坏条目；不得自动编造缺失的临床语句来让 Schema 变绿。

### R7. 历史 rubric 的重复检测有假阳性局限 — VERIFIED

冻结 rubric 曾把合法枚举值 `conditional` 的重复计为正文循环，因此 B1/B2 的 repetition flag 不能单独证明模型重复退化。D2 的循环另有 3,358 项 risks 等独立原始证据，不受该假阳性影响。

### R8. Provisional 与 Final 隔离不是失败原因 — VERIFIED

当前 Final Chair 必须通过 Readiness Gate（`pipeline.py:495-500`），Provisional 不得发布完整 MDT 决策。本实验缺失分子病理和神经外科，保持受限状态是正确安全行为，不应为了提高“通过率”而放宽。

## 4. 对“多个模型都失败”的因果回答

| 候选解释 | 当前判断 | 证据与限制 |
|---|---|---|
| 输入信息不够，Chair 无法知道临床事实 | **不成立为主要解释** | P/E/S 和完成专科意见均可见；B1/B2 能生成完整行动正文。输入问题是冗余和噪声，不是简单缺少信息 |
| 原始患者事实被多次完整复制 | **部分不成立** | P 原文只传一次；重复主要发生在专科转述、details 和证据 excerpt |
| Chair Schema 同时要求过多异质任务 | **VERIFIED，且为强接口解释** | 九类顶层对象、跨字段引用和专科覆盖；B1/B2 错误集中支持这一解释 |
| Provider 不会 Function Calling | **VERIFIED 不成立** | 四次函数名、JSON object 和 finish reason 均正常 |
| Function Calling 足以保证任务完成 | **VERIFIED 不成立** | 原始 arguments 全部 Schema 失败 |
| JSON parse / Pydantic / Recovery 把完整字段裁掉 | **VERIFIED 不成立** | 原始 arguments 已缺字段或已含单字/重复 |
| Runtime 校验过严导致所有失败 | **不获当前证据支持** | 本次重算的 required 错误来自真实 Provider Schema；Runtime 不应接受缺 statement 的 disposition |
| Flash 完全不能写临床综合 | **VERIFIED 不成立** | B1/B2 的 action、rationale 等正文完整 |
| Pro 只有引用问题 | **VERIFIED 不成立** | D1/D2 原始行动正文单字化，D2 另有严重重复 |
| 新接口一定会解决 | **UNKNOWN / NOT RUN** | 本轮没有修改接口或发起新 Provider 实验 |
| 0/4 证明所有模型普遍不能完成 MDT | **不成立** | 只有一个合成输入、每个模型两次、特定冻结接口；无统计外推资格 |

## 5. 字段级重构方向

完整逐项方案见 `CHAIR_FIELD_RESPONSIBILITY_MATRIX.md`。优先级如下：

1. **先减跨字段耦合，而不是再增长 Prompt。** `sequence` 只表达行动关系和临床条件，不再重复 P/E 正文；`specialist_dispositions` 只保留 target、处置和必要理由，继承 target 的来源；`specialist_differences` 只记录真实影响决策的分歧。
2. **把正式身份和对象装配留给 Runtime。** 保留 request-local action key 作为临床依赖表达的最小手段，正式 action ID 由 Runtime 分配；不要求模型维护数组下标或内部路径。
3. **让上游输入成为 ready-to-reason，而不是原始 handoff 堆叠。** 保留 P 原文、必要 E 窗口和各专科独立判断；抑制空壳 episode、收束循环和同义转述。不得删掉影像对照、暴露日期、实际与拟议治疗区别、偏好和分歧。
4. **行动仍是 Chair 核心临床产出。** action、rationale、intent、priority、prerequisites、risks、alternatives 和真实条件不能为了结构简化而删除。
5. **药学执行状态继续由 Pharmacy/Runtime/Auditor 管理。** Chair 可提出有临床意义的药物或操作条件，不维护 `pharmacy_match` 或审核通过状态。
6. **分段生成或拆成较小语义单元只能作为待验证方案。** 它可能降低单次事务耦合，也会增加绑定和一致性问题；未经对照不能直接认定为解法。
7. **不要自动从文本猜证据关系。** 能由 S target 继承的来源可确定性继承；跨来源新综合的支持关系仍需 Chair 表达或由 Auditor/人工确认。

## 6. 最小验证方案

### 6.1 离线字段消融 replay（下一轮先做）

使用四次原始 arguments，不调用模型，分别构造仅改变一个职责边界的转换：

| 组别 | 唯一变化 | 要回答的问题 | 不可宣称的结论 |
|---|---|---|---|
| R0 | 原始 arguments 对原 Schema | 固定基线错误 | 不能把 replay 当新 Provider 调用 |
| R1 | 去掉 sequence/differences/dispositions 的冗余 P/E 要求，保留临床字段 | Schema 错误是否精准消失，哪些 required 临床字段仍缺失 | 不能证明模型在新接口下会主动生成这些字段 |
| R2 | 独立校验 action 正文与 reference graph | 将 D1/D2 正文退化与 B1/B2 引用失败分开 | 不能用 action count 代替语义充分性 |
| R3 | 对输入做空壳条目、重复 excerpt 和收束循环抑制 | 字段覆盖和引用完整性是否保持 | 不能用字符减少证明临床等价 |
| R4 | 将 disposition 仅从 target 继承来源 | 能否保留可追溯性，哪些跨来源立场仍需显式绑定 | 不能伪造自动临床支持关系 |

每项分别报告：Schema 错误数、Runtime 拒绝原因、有效 action 数、缺失临床字段、非法引用、专科覆盖、重复率和原始响应保留情况。历史回复无法映射的部分标 `UNMAPPABLE`，不得补写后声称 replay 成功。

### 6.2 新接口离线契约测试（实施后）

- 合法短临床表达不被统一字符长度误杀。
- 缺 statement/disposition/action_refs 仍必须拒绝。
- 单字段错误只隔离对应对象，其他有效行动、时序和引用保留。
- 缺席专科不被要求 disposition；完成且有独立判断的专科仍有明确处理。
- Provisional 永不进入 Final 发布；Auditor 未完成不产生通过状态。
- 实际 Provider Schema、模型可见 prompt、Runtime validator 从同一快照核验。

### 6.3 受控 Provider 组件实验（需另行批准，本轮 NOT RUN）

冻结同一输入、Prompt、Schema、生成参数和 Runtime 后，再对旧/新接口及模型作受控比较。主要终点应是两次独立调用均完成 Schema、Runtime、内容充分性、专科整合、来源和时序检查，而不是 HTTP 200、JSON 可解析或输出 Token 增加。每模型两次只能作为固定病例组件证据，不能作为普遍模型排名。

## 7. 最终边界

- **已确认程序/接口问题：** 大型耦合契约；未抑制的上游空壳和退化文本；部分重复证据窗口；历史重复指标假阳性。
- **已确认模型原始输出问题：** B1/B2 尾部结构字段缺失；D1/D2 行动正文单字化；D2 重复循环。
- **未确认的深层机制：** 模型、Provider 工具层和 constrained decoding 各自贡献多少。
- **不应改变的安全条件：** 六专科与 Pharmacy 保留；缺席不等于阴性；Provisional 不冒充 Final；Runtime/Auditor 不得创造临床内容。

## 8. 原始请求/响应补充审计（2026-12-04）

本次在 `v10.1-chair-cognitive-redesign`、基线 `ccb339a60c3ba6fb37f36ca7d12b2a15f2d76b57` 上只读复核历史材料，不改变第 1 节所记录的原始实测分支与 HEAD，也不把当前代码行为倒推到冻结实验。实际原始响应位于各 invocation 根目录的 `provider_outputs.json`；请求位于 `roles/orchestrator/provider_requests.json`。四次请求内的 `body.tools[0].function.parameters` 均与 `controlled_experiment/revised_schema.json` 完全相等。

### 8.1 strict 缺失是请求事实，不是完整根因

递归检查四次完整请求 body，均不存在 `strict` key；每个 function 对象均只有 `name`、`description`、`parameters`。因此四次都没有显式请求 `strict: true`。这一事实应进入 Provider 请求契约审计，但有三个边界：

1. 无显式参数不等于 Provider 服务端没有任何内部 constrained decoding；
2. 即使 strict 能提高 required/类型遵从，原 Schema 仍允许单字 action/rationale 和无上限、无唯一性的重复数组；
3. 本轮没有新增 strict 对照调用，故“补 strict 即可解决”为 **UNKNOWN / NOT RUN**。

四次 function 名均匹配、arguments 均为 JSON object、finish reason 均为 `tool_calls`，但对各自实际请求 Schema 的错误分别为 **53、5、13、38**，即 Schema 通过 **0/4**。Function Calling 外层成功、Schema 完成、内容充分性和最终任务接纳必须分别计数。

### 8.2 Schema 盲区和原始重复证据

- D1 的 6 个 action 和 6 个 rationale 全为单字；D2 的 4 个 action 和 4 个 rationale 也全为单字。原 Schema 对二者仅要求非空非空白字符串，故这些退化不反映在上述 Schema 错误数中。
- D1 `sequence[0].p_refs` 为 **297 项/7 unique**，其中 `P0008=291`；`specialist_dispositions[0].p_refs` 为 **264 项/7 unique**，其中 `P0005=247`。完整频次见 `CHAIR_FAILURE_ANALYSIS.md` 第 7.3 节。
- D2 `actions[3].risks` 为 **3,358 项/15 unique**；其中 14 个唯一值直接等于 `$defs.MDTAction.properties` 的字段名，另一个值为 `活`。这证明原始 arguments 已发生 Schema 词汇混入风险正文的重复循环，但仍不能把内部机制唯一归因于模型、网关或 constrained decoding。

这些现象与 R1/R4/R5 一致，并进一步说明“减少 Schema 错误”不能替代内容充分性与循环检测。冻结 Schema 对 `MDTAction.action/rationale` 仅设 `minLength=1` 和 `pattern=\S`，对 `MDTAction.risks` 仅设字符串数组且没有 `uniqueItems/maxItems`；相关 `p_refs` 数组也没有唯一性或数量上限。因此 D1 仅 5 个 Schema 错误不是“接近任务成功”，D2 的 13 个错误也没有计量其 3,358 项重复。

### 8.3 复核方法与不可外推范围

逐调用错误路径、全部单字值、重复频次及可直接执行的只读 Python 命令见 `CHAIR_FAILURE_ANALYSIS.md` 第 7 节。该方法使用原始 `wire_arguments` 和当次请求内 Schema，离线运行 `jsonschema 4.19.2`，不使用 `results.json` 汇总值代替原答。

本次材料仍不能证明：显式 strict 的实际疗效、新接口在真实 Provider 上的表现、四种模型/网关内部机制的相对贡献、或跨病例的模型排名。历史 replay 不是新 Provider 实验；function 调用完成也不是 Runtime、临床内容或发布安全通过。
