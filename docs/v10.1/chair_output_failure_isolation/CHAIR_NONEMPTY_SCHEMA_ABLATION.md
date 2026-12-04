# Chair NonEmpty 字符约束对照

**VERIFIED** · 使用相同强制工具调用和冻结输入，原始约束两次输出 21 个单字符，放宽约束两次输出 0 个。放宽还恢复了整体判断、行动、理由、专科处置和未决问题中的完整文本。两份放宽候选均通过冻结 Semantic Validator，随后被关联字段完整性检查拒绝。

## 历史观察

**VERIFIED** · 七份历史 HTTP 200 样本中，250 个单字符叙述值有 235 个对应 `minLength: 1` 与 `pattern: "\\S"`，另外 15 个来自未加这两项约束的列表条目。单字符值已出现在 Provider 原始参数中。A1 的内部分析字段有 6,469 字符，最终参数中的整体判断、两条行动和两条理由共五处退化为单字符。A1 完整结束，Provider 报告 completion 1,908、reasoning 1,698、text 209 tokens，返回理由为 `tool_calls`。生产语义检查拒绝该候选，并发现专科覆盖不足。[历史定位与逐字段对照](CHAIR_OUTPUT_FAILURE_ROOT_CAUSE.md)

## 受控变量

**VERIFIED** · 条件 B 和 D 仅在发给 Provider 的 Schema 中移除 14 个叙述字段的两个关键字。递归差异检查录得 28 项删除。保留操作和判断引用、枚举、对象所需字段与额外属性限制。普通 JSON 也携带完整 Schema。两个放宽组随后经过同一冻结 Runtime 和同一语义检查。离线把已知历史单字符响应放到 B 的 Wire Schema 下，结构可校验，语义拒绝仍触发。[输出机制与预算](CHAIR_OUTPUT_MODE_ABLATION.md)

| 对象 | 放宽字段 |
| --- | --- |
| OverallAssessment | `statement` |
| ChairAction | `action`、`rationale`、`coordination`、`procedure` |
| ChairDisposition | `rationale`、`difference` |
| UnresolvedIssue | `missing_information`、`why_it_matters`、`how_to_obtain`、`responsible_specialty`、`decision_branch` |
| DrugComponent | `name` |
| ChairSynthesis | `no_action_reason` |

冻结 B 请求没有可直接采纳的行动，因此工具 Schema 中没有 `ChairAdoptedAction` 分支。三个列表的字符串原本没有这两项约束。

## 分字段结果

下表为单字符数 / 已完整观察的字符串数。破折号表示字段未出现。处置列合计理由与差异，未决问题列合计五个叙述字段。† 表示按完整前缀离线审读，仅用于诊断。

| 样本 | 整体判断 | 行动 | 理由 | 协调 | 专科处置 | 未决问题 | 操作 | 药名 | 前提 / 风险 / 替代 | 总计 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| A1 | 1/1 | 2/2 | 2/2 | — | — | — | — | — | — | 5/5 |
| A2 | 1/1 | 1/1 | 1/1 | 1/1 | 4/4 | 5/5 | 1/1 | — | 2/3 | 16/17 |
| B1 | 0/1 | 0/7 | 0/7 | 0/4 | 0/4 | 0/25 | 0/5 | — | 0/17 | 0/70 |
| B2 | 0/1 | 0/8 | 0/8 | 0/8 | 0/4 | 0/25 | 0/8 | 0/2 | 0/31 | 0/95 |
| C1† | 0/1 | 0/8 | 0/8 | 0/8 | 0/4 | 0/15 | — | — | 0/48 | 0/92 |
| C2 | 0/1 | 0/7 | 0/7 | 0/7 | 0/4 | 0/30 | 0/1 | 0/2 | 0/37 | 0/96 |
| D1† | 0/1 | 0/8 | 0/8 | 0/8 | 0/4 | 0/10 | — | — | 0/47 | 0/86 |
| D2 | 0/1 | 0/7 | 0/7 | 0/7 | 0/4 | 0/30 | — | — | 0/41 | 0/97 |

**VERIFIED** · B1 与 B2 的叙述诊断各有一项短专科名称供审阅。冻结 Semantic Validator 允许较短的专科名称，给两份候选均返回 PASS。B1 有两项 `depends_on` 缺少 `coordination`，有两项 `related_judgment_keys` 缺少 `difference`。B2 有四项 `related_judgment_keys` 缺少 `difference`。D2 没有单字符，但仍有一处不完整片段。语义完整性、结构合规和候选接纳分别判定。

**INFERRED** · A1、A2 与 B1、B2 的结果支持叙述约束会影响这一冻结请求的强制工具生成。A2 在原始约束下复现退化，降低了用历史样本作基准这一时间差的影响。在 JSON 正文中，两种 Schema 都能产生长叙述，说明叙述约束的作用可能依赖它是工具参数 Schema 还是正文中的任务说明。B1 的推理用量低于两个 A 样本，增加推理用量不足以解释放宽后的改善。

**UNKNOWN** · 未拆分 `minLength` 和 `pattern` 各自的影响，无法定位 Boyue 适配层与上游模型内部的各自作用。两次重复和单一合成病例不足以评估跨病例、模型版本或路由的普遍性。[输出机制、交互因素与原始回执位置](CHAIR_OUTPUT_MODE_ABLATION.md)
