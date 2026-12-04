# Chair 四次历史调用失败归因（更新版）

> **最终状态补充：** 第 2–8 节是四次历史调用的离线归因。后续新实验只执行 A_flash_1/A_pro_1，未产生新接口 B/C 输出；因此“新接口是否改善历史失败”仍为 **UNKNOWN**。A_flash_1 的重复循环在 Provider 原始 arguments 中已存在；A_pro_1 的 HTTP 400 不能归因于模型能力。详见 `REAL_PROVIDER_CONTROLLED_EXPERIMENT.md`。

## 1. 范围与结论

本文保留四次历史真实 Provider 调用的原始退化数据，并用 R0–R4 离线回执更新归因。除这四次历史调用外，本次文档核查 **未调用 Provider**。

**VERIFIED：** 四次 function 名均匹配、`wire_arguments` 均可解析为 JSON object、`finish_reason=tool_calls`，但对当次实际 Function Schema 均失败，Schema 通过为 **0/4**。原始 arguments 在 Runtime 处理前已存在 required 字段缺失、单字正文或重复循环，因此不是 JSON 解析、Pydantic 或 Recovery 把完整答案裁坏。

**INFERRED：** 旧接口的高结构密度、跨字段耦合与上游冗余是重要失败条件；但不能把所有问题归结为接口，也不能把模型与 Provider 工具层的内部贡献拆开。

**NOT RUN：** 新接口真实 Provider 对照、显式 strict 对照、跨病例复现及新接口临床验收均未执行。R4 是人工构造校正的离线绑定测试，**不是模型输出或成功率证据**。

状态标记：`VERIFIED` 为直接证据；`INFERRED` 为未隔离的因果解释；`PROPOSED` 为后续方案；`UNKNOWN` 为不能确定；`NOT RUN` 为未执行；`IMPLEMENTED BUT NOT FULLY VERIFIED` 为已有实现/离线结果但真实链未验收；所有临床判断均 `REQUIRES CLINICAL REVIEW`。

## 2. 原始证据定位

实验根目录：

`workspace/traces/v10_1_chair_semantic_reliability_20261204/frozen_9cf6cd0/controlled_experiment/`

| 调用 | 模型 | invocation |
|---|---|---|
| B1 | `deepseek-v4.1-flash` | `20261203T201954_8364f6b53a1e` |
| D1 | `deepseek-v4-pro` | `20261203T202039_29019e6fffcb` |
| D2 | `deepseek-v4-pro` | `20261203T202339_0166d5cfda1a` |
| B2 | `deepseek-v4.1-flash` | `20261203T202916_1b4b39de347b` |

每次原始响应为 `invocations/<invocation>/provider_outputs.json`，实际请求为 `invocations/<invocation>/roles/orchestrator/provider_requests.json`。校验使用请求 `body.tools[0].function.parameters`；四次均与 `revised_schema.json` 相等。四次请求递归均无 `strict` key，这只能说明未显式传参，不能推断服务端内部机制。

离线更新回执：`workspace/traces/v10_1_chair_cognitive_redesign/offline_r0_r4/offline_r0_r4.json`；生成逻辑见 `scripts/v10_1_chair_offline_r0_r4.py`。

## 3. 四次原始量化（不得改写成“全部正文为空”）

| 指标 | B1 | D1 | D2 | B2 |
|---|---:|---:|---:|---:|
| 原始 arguments 字符数 | 8,850 | 9,049 | 56,021 | 6,482 |
| reasoning 字符数 | 19,819 | 31,748 | 25,030 | 17,925 |
| Schema 错误（全部 required） | 53 | 5 | 13 | 38 |
| sequence 错误 | 8 | 2 | 8 | 12 |
| differences 错误 | 6 | 0 | 2 | 2 |
| dispositions 错误 | 39 | 3 | 3 | 24 |
| 原始 action 正文 | 7 个完整 | 6 个单字 | 4 个单字 | 5 个完整 |
| 其他显著现象 | 尾部对象仅剩引用 | 行动/理由单字化、重复引用 | 22 个 current_status；risks 3,358 项；重复循环 | 尾部对象仅剩引用 |

精确 required 缺失：

- B1：`sequence[0..3]` 各缺 `statement/action_refs`；`specialist_differences[0..2]` 各缺 `statement/roles`；`specialist_dispositions[0..12]` 各缺 `statement/target/disposition`。
- D1：`sequence[0]` 缺 `statement/action_refs`；`specialist_dispositions[0]` 缺 `statement/target/disposition`。
- D2：`sequence[0..3]` 各缺 `statement/action_refs`；`specialist_differences[0]` 缺 `statement/roles`；`specialist_dispositions[0]` 缺 `statement/target/disposition`。
- B2：`sequence[0..5]` 各缺 `statement/action_refs`；`specialist_differences[0]` 缺 `statement/roles`；`specialist_dispositions[0..7]` 各缺 `statement/target/disposition`。

描述性 usage 合计：Flash 两次 input 20,766、output 20,537、reasoning 12,585、耗时 82.471 秒；Pro 两次 input 20,734、output 40,198、reasoning 14,200、耗时 516.564 秒。成本 **UNKNOWN**。字符数不是 token 数；样本不足以作稳定模型排名。

## 4. 正文退化与重复的精确原始值

### 4.1 单字正文

| 调用 | 原始路径 | 按数组顺序的值 |
|---|---|---|
| D1 | `actions[0..5].action` | `由、调、获、由、安、在` |
| D1 | `actions[0..5].rationale` | `两、缺、当、间、当、当` |
| D2 | `actions[0..3].action` | `调、药、正、重` |
| D2 | `actions[0..3].rationale` | `左、云、患、左` |

这些值满足旧 Schema 的非空字符串要求，所以 D1 只有 5 个 Schema 错误并不代表“接近成功”。

### 4.2 D1 引用重复

| 原始路径 | 总项数 / unique | 精确频次 |
|---|---|---|
| `sequence[0].p_refs` | 297 / 7 | `P0008=291`；`P0002/P0003/P0004/P0005/P0006/P0007` 各 1 |
| `specialist_dispositions[0].p_refs` | 264 / 7 | `P0005=247`、`P0004=5`、`P0008=3`、`P0006=3`、`P0002=2`、`P0007=2`、`P0003=2` |

### 4.3 D2 Schema 词汇循环

`actions[3].risks` 共 **3,358 项、15 种唯一字符串**：`risks=422`、`rationale=421`、`prerequisites=212`、`pharmacy_conditions=211`、`p_refs=211`、`priority=210`、`intent=210`、`kind=210`、`action_key=209`、`parameters=209`、`alternatives=208`、`action=208`、`components=208`、`procedure=208`、`活=1`。除“活”外，其余 14 种均是 `$defs.MDTAction.properties` 字段名；未出现的两个属性是 `e_refs` 与 `pharmacy_change`。

这直接证明原始 arguments 已有字段名进入 risks 的循环，但仍不能唯一归因于模型解码、网关序列化或 constrained decoding。历史 rubric 将合法枚举 `conditional` 重复计为循环的 B1/B2 flag 属假阳性，不纳入模型循环结论；D2 有上述独立直接证据。

## 5. R0/R1/R2 对归因的更新

| 调用 | R0 Schema | R0/R2 语义结果 | 主要定位 findings | R1 映射 |
|---|---|---|---|---|
| B1 | 53 | REJECT；4 REJECT / 0 WARNING | 4 个 `missing_action_reference` | UNMAPPABLE_WITHOUT_CLINICAL_REGENERATION |
| D1 | 5 | REJECT；66 REJECT / 3 WARNING | 59 单字、3 截断、1 占位、2 极端引用重复、1 缺行动引用等 | 同上 |
| D2 | 13 | REJECT；46 REJECT / 19 WARNING | 36 单字、数组扩张、字符串重复、Schema 字段名循环、4 缺行动引用、2 未知行动引用等 | 同上 |
| B2 | 38 | REJECT；6 REJECT / 0 WARNING | 6 个 `missing_action_reference` | 同上 |

R2 是对同一原答再次报告语义校验，不是新样本。四次 R1 均 `new_provider_call_claimed=false`：缺失的临床 statement、disposition、action 或 coordination 不能由 P/E 引用、reasoning 或 Runtime 猜出。

R0 的 `original_preserved=true` 是离线回执记录；原始响应仍位于第 2 节目录，replay 没有用修复文本覆盖历史原答。

## 6. 分层归因

| 层级 | VERIFIED 事实 | 归因判断与边界 |
|---|---|---|
| 接口 | 旧接口同时要求状态、时间线、行动、时序、分歧、处置、缺口、不确定性和无行动理由，并维护 S/P/E/action 跨字段约束 | **INFERRED 强相关**，尤其符合 B1/B2 尾部高结构密度对象失字段；对 D1/D2 正文单字化不是充分解释 |
| 上游输入 | 冻结 Chair payload 14,005 字符；upstream opinions 10,085（72.0%）；32 episodes 中 24 个仅引用空壳；7 段证据 excerpt 仅 3 段唯一；上游已有收束循环 | 输入噪声是已确认条件，但不是唯一根因；R3 投影只证明离线保留约束和压缩，不证明新模型会改善 |
| 原始模型/Provider 生成 | B1/B2 尾部 required 缺失；D1/D2 单字；D2 3,358 项 risks；四次 reasoning 规划与最终 arguments 不完全一致 | 原始结构化生成失效 **VERIFIED**；模型、工具层、网关和 constrained decoding 各自贡献 **UNKNOWN** |
| JSON/Function Calling | 函数名匹配、JSON object、tool_calls 均正常；请求未显式 strict | Function 外层可用，但任务 Schema/语义失败；“Provider 不会 Function Calling”与“function 成功即任务成功”均不成立 |
| 旧 Runtime | 原始 arguments 在 Runtime 前已缺字段或退化；历史 Runtime 未接纳 | fail-closed 合理，不是原始缺字段的制造者；校验不能补写临床语义 |
| 新 Runtime/校验器 | R1 不强行映射；R2 能定位退化；R3/R4 有离线结果 | **IMPLEMENTED BUT NOT FULLY VERIFIED**；真实接纳率、隔离行为和下游独审尚未用新 Provider 验证 |
| 临床与发布 | 冻结输入缺分子病理和神经外科，synthesis_mode=provisional | 缺席不是阴性；Final 未运行/未通过是安全边界，不应为提高通过率放宽 |

## 7. R4 的正确解释

R4 输入在回执中明确标为 `CONSTRUCTED_CORRECTION_NOT_HISTORICAL_MODEL_OUTPUT`。人工构造的一条 `review` 行动经新 Schema、装配、结构、来源和语义校验均为 PASS，`review→A1`，相关 provenance 为 unresolved。它只证明该构造样例可走通离线绑定，不证明：

- 四次历史模型在新 Prompt/Schema 下会生成这些字段；
- 单字、重复循环或尾部缺字段已消失；
- 真实 Runtime、独立 Auditor、Readiness 或 Final 发布已通过；
- 构造文本具有临床正确性。

上述真实效果均为 **NOT RUN / UNKNOWN**，临床内容 **REQUIRES CLINICAL REVIEW**。

## 8. 不可外推与后续原则

1. 同一合成病例、同一旧接口、每模型两次；0/4 能否定“旧接口已证明稳定”，不能证明所有模型普遍不能完成 MDT。
2. 历史 A1/A2 属旧接口，不与本四次混合计算成功率。
3. **PROPOSED：** 新旧接口必须在冻结代码、输入、生成参数下分别验收 Function→Schema→Binding→Content→Specialty→Provenance/Temporal→Audit→Publication。
4. 新接口真实结果、strict 效果、跨病例稳定性、误报/漏报率与临床安全性均为 **NOT RUN**；不得预写改善百分比或模型排名。
