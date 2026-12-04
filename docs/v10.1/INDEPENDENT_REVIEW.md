# Chair 重设计与真实实验独立审查

## 2026-12-04 B/C 合成病例复核

独立审查依据 `agent-interface-audit` 核对 `5483ac4` 基线后的实现、冻结实验回执和生产发布出口。审查在授权本地环境读取本轮合成实验产物，并用禁网合成回放检查失败路径与审核配对。

### Provider 原始回执与用量

逐一核对 8 个槽位的冻结发送体、实际发送体、逻辑请求 ID、尝试 ID、原始响应字节指纹、评分文件与结算记录。7 次 HTTP 200 均带独立的 completion ID，模型 ID 一致，函数参数为键唯一的 JSON 字符串。每槽位记录一次逻辑请求、一次物理尝试和一次可能的 POST。Flash B 第二次收到 HTTP 408，回执记录 `outcome_unknown=true`，completion ID 与实际用量均缺失。

| 槽位 | HTTP | Provider 实报输入 / 输出 token | L1 | L2 | L3 | L4 | L5–L9 | L10 |
|---|---:|---:|---|---|---|---|---|---|
| `flash-b1` | 200 | 8,218 / 1,908 | PASS | PASS | FAIL | FAIL | NOT RUN | PASS |
| `comparator-c1` | 200 | 7,653 / 6,974 | PASS | PASS | FAIL | FAIL | NOT RUN | PASS |
| `flash-c1` | 200 | 7,669 / 1,328 | PASS | PASS | FAIL | FAIL | NOT RUN | PASS |
| `comparator-b1` | 200 | 8,202 / 3,790 | PASS | PASS | FAIL | FAIL | NOT RUN | PASS |
| `comparator-b2` | 200 | 8,202 / 7,588 | PASS | PASS | FAIL | FAIL | NOT RUN | PASS |
| `flash-c2` | 200 | 7,669 / 1,727 | PASS | PASS | FAIL | FAIL | NOT RUN | PASS |
| `comparator-c2` | 200 | 7,653 / 5,646 | PASS | PASS | FAIL | FAIL | NOT RUN | PASS |
| `flash-b2` | 408 | UNKNOWN | FAIL | NOT RUN | NOT RUN | NOT RUN | NOT RUN | PASS |

实报用量合计 84,227 token。Flash B 第二次按发送计划预留 32,604 输入和 8,192 输出 token。全局上限 250,000 token，结算后剩余 124,977 token，活动预留为 0。8 个计划槽位均已结算。原始证据位于授权目录 `workspace/traces/v10_1_chair_real_validation_20261204/campaign/` 的 `campaign_ledger.json` 和 `invocations/`。 [逐项验收](CHAIR_OUTPUT_ACCEPTANCE_MATRIX.md)

7 次内容退化均由生产绑定拒绝，8 次运行均未形成可审核的规范稿。Readiness 回执明确记录分子病理和神经外科缺席，所有 finalizer 输出均为 `incomplete`，决策字段为空。真实实验为 Chair 单阶段组件调用，Evidence Auditor、报告修订和完整 MDT 链路均为 **NOT RUN**。临床结论标记 **REQUIRES CLINICAL REVIEW**。

### 独立故障复现

| 级别 | 复现及影响 | 本轮冻结回执 |
|---|---|---|
| P2 | Provider 用对象形式返回函数参数，原始 JSON 有两个 `overall_assessment` 键。宽松解析覆盖前值，L2 仍通过并装配。相同重复键出现在字符串参数中时，L2 拒绝，生产装配仍接受。 | 7 份有效 HTTP 200 回执均为键唯一的字符串参数。 |
| P2 | 原始响应保存后、结果结算前中断。恢复正确保留用量且未重发，但未登记 completion ID。后来槽位返回同一 ID 时，重复检测未触发。 | 8 个槽位各有一次结算，7 个 completion ID 逐一核对为唯一。 |
| P2 | 定点修复用文本搜索来定位部分装配错误。未知依赖同名于整体判断正文时多开放一个合法字段。依赖错误、同科分歧及重复处置同时出现时，部分独立错误丢失。存在循环时开放整组行动。 | 每个槽位的结构修复和自动重发额度均为零。 |
| P2 | 发布限制作业直接读取 `source_status`，传入既有 `ActionProposal` 会触发 `AttributeError`。离线既有用例复现该兼容回归。 | 真实槽位均无规范稿，发布未访问该路径。 |

复现覆盖生产读取和评分、台账恢复、修复目标和发布校验。 [Provider 适配](../../mdt_v10_multi/budget.py) · [试验台账](../../scripts/v10_1_chair_real_validation.py) · [Chair 修复](../../mdt_v10_multi/recovery.py) · [发布限制](../../mdt_v10_multi/safety.py)

### 首轮整改复验

运行禁网定向回归，采用 `tiantan_mac` 和本轮本地 `jsonschema` 依赖。137 项通过，4 条警告来自冻结合成上游药学对象的序列化。测试回执为 `pytest-independent-targeted.txt`。

| 整改项 | 复验结果 |
|---|---|
| Provider JSON | 原始响应对象、对象型工具参数和字符串型工具参数中的重复键均在生产装配前拒绝。试验适配器留存原始响应字节。 |
| 台账恢复 | 原始响应先落盘再中断时，恢复登记 completion ID 和已报告用量。后续复用该 ID 的槽位在结算中失败，其他独立槽位继续。 |
| 定点修复 | 同名正文保留。一次定位同科分歧、重复处置、无效依赖和字段类型错误。依赖循环仅开放所涉及的依赖字段。修复后整稿复验，损坏的来源登记阻止接纳。 |
| 发布兼容性 | 既有 `ActionProposal` 可进入来源限制校验，新稿待核实来源继续触发限制。 |

首轮复验另复现两个 P2 边界。重复 completion ID 时，结算文件中的 L1 为 `FAIL`，运行目录的早期评分仍为 `PASS`。候选同时缺少放疗处置且影像处置理由仅有一个字时，首轮修复只开放影像理由，合并后才提示补交放疗处置，整稿仍被拒绝。冻结实验的 completion ID 均唯一，结构修复额度均为零。

### 最终整改复验

- 调度器完成身份核验后，将同一评分写入运行目录和结算结果。禁网 HTTP 回放中，重复 completion ID 在两处均判为 L1 `FAIL`，该槽位的组件接纳被阻断，其他 Flash 槽位继续。结果先落盘后中断时，恢复补齐评分，复跑验证发送次数和台账用量保持一致。篡改已结算评分触发回执完整性停止。回执为 `independent-duplicate-artifact-probe.txt`。
- 候选同时存在单字处置理由和缺席专科处置时，修复请求开放现有理由及只追加的缺席专科字段。禁网回放中一次修复即通过整稿复验，原答和所有非目标字段保持一致。处置身份有误时只开放对应身份字段。回执为 `independent-repair-coverage-probe.txt`。

最终禁网定向回归 138 项通过，4 条历史药学对象序列化警告。冻结版本的 45 个源文件和 10 个实验工件通过 SHA-256 核对。六项 P2 在离线复验中关闭。整改后的真实 Provider 行为标记为 **IMPLEMENTED BUT NOT FULLY VERIFIED**。最终回执为 `pytest-independent-final.txt`。

### 同稿独审与发布复核

禁网合成回放从 `run_mdt` 进入。4 次运行的专科 Readiness 均通过，Chair 初稿均有 11 个来源待核实条目。

| 场景 | 配对的独审 | 来源待核实 | 默认决策段落 |
|---|---|---:|---|
| 定点修订补齐 11 项来源，重审通过 | 修订稿重审 | 0 | 呈现 |
| 初审返回空发现 | 初稿审阅 | 11 | 暂缓 |
| 修订漏一项，重审报告该项已解决 | 修订稿重审 | 1 | 暂缓 |
| 修订补齐来源，重审使用本轮词表外的发现编号 | 初稿审阅 | 11 | 暂缓 |

完整修订保留 `A1/A2`、时序关联、原观察日期与精度。跨运行审核 ID 和用于修订稿的旧初审均未通过配对校验。4 份默认报告均为 `restricted`，完整修订场景仍缺外部证据。 [同稿指纹校验与发布出口](../../mdt_v10_multi/pipeline.py)

---

## 前轮冻结实验的历史记录

以下记录对应前轮冻结实验及其整改。

## 审查方式与独立性

独立 Runtime Safety Reviewer（agent-24）直接检查代码 diff、原始 Provider/Runtime/预算回执、Strict verdict 和测试日志，不参与本轮主实现，不调用 Provider。审查要求先假设实现或报告有误，重点寻找放行、重发、预算、身份、缺席专科和结论外推问题。

此前独立审查还覆盖离线 R0–R4、Chair Recovery、实验可比性和预算冻结；真实回执阶段由 agent-23 独立复算 freeze/usage，由 agent-19 复核原始语义退化，agent-25 复核对照条件。本文件记录最终安全复核及整改，不能把 Reviewer 意见当作临床验收。

## 最终结论

**无 P0、无 P1。** 未发现失败候选进入 canonical Chair、Final、Auditor 通过或发布的路径；未发现自动重试、补发、Strict 授权绕过或预算缺失按零结算。主要报告没有宣称新接口、投影收益或模型比较已验证。

真实状态保持：Chair Component **FAIL / INCOMPLETE**；Strict enforcement **UNVERIFIED**；B/C/D 和完整 MDT E2E **NOT RUN**；临床批准和发布均为 false。

## 原始证据复核

### 停止与传输

A/Pro 的 `execution.json` 只有一个 model call、一个 HTTP 400 attempt，`transport_retries=0`、`physical_posts=1`，usage/response 均未收到。没有 Provider 后台账单，因此只能确认本地发送一次，实际远端 usage/费用 **UNKNOWN**。

历史 `results.json` 的停止 reason 确实把 HTTP 400 错写为 completed response 缺 ID；停止行为本身正确。补丁仅调整原因优先级，不修改 dispatch、接纳、预算或发布条件，历史文件未改。

### Flash 原始输出

Reviewer 直接解析 `provider_outputs.json` 的 function arguments 与 wire arguments，两者一致：顶层只有 `current_status`，条目只有 `statement`，缺 `p_refs`；statement 3,073 字，“终。”342 次、“中止。”294 次。Runtime rejected、canonical output=null。因此原始退化归因有直接证据。

### L7 与缺席专科

A context 没有显式 `synthesis_mode=provisional`，而冻结 L7 要求该标记；两份 failed 专科记录仍保留，未生成缺席 disposition，未发布。故 A 的 L7 是保守不可评价，不是专科丢失证据。报告未改写历史布尔分数。

### 预算与 Strict

Reviewer 复算：Strict 575+579=1,154；A/Flash 9,925+6,922=16,847；confirmed 总计 18,001；本地 POST 上限计数 4。A/Pro 预留 38,039+32,768，保守口径 88,808。A/Pro 实际 usage 和费用仍 UNKNOWN。

Strict plain/strict 都 HTTP 200 且都精确返回 sentinel，`paired_sentinel_change=false`，故只能标记 `ACCEPTED BUT ENFORCEMENT UNVERIFIED`。D 的 fail-closed 授权未绕过。

## P2 发现与整改

| 发现 | 风险 | 整改与复验 |
|---|---|---|
| OUTCOME_UNKNOWN 被文案确定为 failed | 传输归因不精确 | controlled 与 Strict 分别生成 unknown-outcome 原因；直接回归覆盖 |
| 新增三例最初只覆盖 controlled | Strict 同型分支证据不足 | 抽出 Strict `post_dispatch_stop_reason()` 并用于主循环，增加同三例直接测试 |
| Component 报告混排冻结 L7/L8 与后续 Auditor | 事后改变 rubric 口径 | L7 改为 Provisional/缺席保护，L8 改为 usage/预算/无重试/身份/freeze；Auditor 单列完整链要求 |
| 定向 22 passed 未单独归档 | 证据粒度不足 | 最终定向日志已保存，当前为 25 passed；全量日志另行保存 |

另修正：审计补丁不再提前称为“最终提交”；直接停止事件明确为 HTTP 400；E2E 报告统一写 B/C/D NOT RUN；Schema 文档区分冻结待发送 body 与 Provider 实际接收。

Reviewer 随后直接复核整改代码、测试与报告，确认上述四项 P2 全部关闭，未发现新的 P0/P1/P2；特别确认 Strict helper 保留 freeze→transport→response identity→budget/model/usage 的停止优先级，且不会清除已有 freeze stop。

## 最终回归证据

主 Agent 在 P2 整改后运行并保存：

- `final_chair_experiment_pytest.log`：25 passed；
- `final_v10_1_pytest.log`：542 passed；
- `final_v10_0_pytest.log`：82 passed；
- `git diff --check`：通过。

Reviewer 未把这些离线结果当作真实 Provider、Auditor、E2E 或临床通过。当前工作区的最终停止原因修复为 **IMPLEMENTED AND OFFLINE TESTED**，没有新真实调用来验证其线上行为。

## 安全边界

Reviewer 追踪生产链：无有效 draft 不会生成零问题 Auditor 通过；审核需与当前 run/draft 配对；不完整、未审核或 Final not ready 时默认不形成发布 decision；`clinical_approval` 固定为 false。生产失败可在授权本地目录写受限安全报告，这不等于临床报告发布。

所有新接口真实 Binding/Auditor/修订/re-review/Final Readiness 仍 **NOT RUN**，所有临床内容 **REQUIRES CLINICAL REVIEW**。
