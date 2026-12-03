# V10.1 Chair Contract Audit 与稳定性修复记录

基线为 `13dce92c441a9bd8a21a9b37248077bbaad2c543`。本轮只处理 Chair 组件、上游交接完整性和 Readiness，不启动第三次完整 MDT E2E。历史 Run 1/2 保持原样。

## 历史证据与归因边界

Run 2 为 `20261203T102644_a470c819e9f7`，历史提交 `6565f069905c963ea3a7e05e2b74da86a3a9bd68`。其 Chair 首答使用 `deepseek-v4.1-flash`、`reasoning_effort=low`、temperature 0、`max_tokens=32768`，未发送 top_p 或 seed。首答达到 32,768 completion tokens，finish_reason 为 `length`；原始参数停在首个 `current_status.statement` 的长重复文本中。第二次恢复确有完整 function call，但省略 `actions` 且未提供有效 `no_action_reason`，Runtime 拒收是正确的语义验收结果，不能把 HTTP 200 或 JSON 可解析当作通过。

固定历史首答的离线指标为：JSON 对象未完成，24 字符重复 shingle 比例 0.954627，检测到重复循环。该指标用于工程诊断，不证明临床内容错误，也不单独证明循环根因。模型退化、Schema、Prompt、上下文和 Provider 网关的独立贡献仍为 **UNKNOWN**；2×2 对照只能估计“模型”和“整套接口修复包”的联合效应。

## 逐字段契约对照

| 字段/约束 | Model-facing / Provider Schema | Prompt | Runtime | 本轮处理 |
|---|---|---|---|---|
| `current_status` | 至少一项；新综合状态至少一个合法 P；也可提交带 P 的类型匹配 S adoption | 状态必须回到患者来源 | P 域、可见 S 域、水化后规范对象复验 | 修复空 P 及合法 E-only 意见被提供为状态采纳后必拒的问题；E-only 仍可供 disposition |
| `timeline` | 可有合法空数组；dated finding 或 S adoption | 保留日期、对照和区室，不重复抄写 | 只接受有日期兼容性的 PatientFinding adoption；重复 adoption 局部定位 | 由 Runtime 恢复原对象，模型不抄内部字段 |
| `actions` | 字段必须显式存在，可为空数组 | 有行动时逐项表达；无行动时给理由 | 与 `no_action_reason` 做业务互斥和决策内容检查 | 缺失不再等价于合法空数组 |
| `no_action_reason` | 必填、可空非空白字符串 | 有行动为 null，无行动为具体原因 | 空白、矛盾组合和无语义决策被拒绝或局部修复 | 对齐 Run 2 第二答的实际失败点 |
| `sequence` | 合法空数组或每步至少一个 `action_refs` | 引用本答行动语义键，不生成 Runtime ID | 绑定到本次行动；缺失、未知或重复引用可定点修复 | 非目标字段由原答保留 |
| `specialist_dispositions` | 合法空数组；target 使用当前可见 S 枚举 | 只对关键原始意见采纳、条件采纳、纠正或不采纳 | 目标须属于完成且可见的真实专科意见 | 不允许伪造阴性意见或失败专科意见 |
| `specialist_differences` | roles 来自实际完成专科 | 只记录影响决策的真实分歧 | 角色和 P/E 来源复验 | 不由程序猜临床分歧 |
| `decision_gaps` | 合法空数组；可引用行动 | 写最小信息缺口及改变决策的方式 | 行动引用与正文来源复验 | 不把缺席角色变成无问题 |
| `uncertainties` | 合法空字符串数组 | 保留证据边界 | 非空白文本 | 不以形式数组代替内容 |
| TreatmentEpisode | wire 至少有线次、成分、日期、疗效或停止原因之一；日期项非空白 | 实际治疗与拟议方案分开 | 同一语义约束进入规范模型；单个 reference-only episode 生成 whole-item 定点修复 | 24 个历史 reference-only episode 不会被当作完整治疗记录；修复只替换目标条目并保留有效 assessment |
| Pharmacy reconciliation | `entry_kind` 是模型必须判断的临床语义 | 区分药物暴露与信息类别 | 仅 medication 建 target；信息缺口进入 limitations | 防止非药物类别扩大药学目标 |

实际 Boyue 参数由 `RequestContract` 的请求内动态模型生成，再经 `StageBoyue._parameters/_body` 压缩和绑定强制函数名。离线测试直接对这份 wire Schema 使用 JSON Schema Draft 2020-12 校验，不只检查 Python/Pydantic 模型。跨字段互斥、引用存在性及临床语义没有伪装成 Provider 原生 Schema 能力，而由 Runtime 统一验收。

## 局部恢复与规范对象边界

Chair wire 答先按 `ChairDraft` 的请求内 Schema 校验。S adoption 由 Runtime 按本次请求快照恢复原 statement、日期、比较对象和 P/E；恢复后改用 `MDTDraft` 作为规范对象复验。该顺序避免把内部 action ID 或上游全文重新交给模型生成。

无效行动引用、重复 adoption 和缺失决策内容只开放必要字段；原答、允许范围、合并结果、隔离项和接纳状态分别保存。程序不自动创造行动、纠正临床判断或把缺失专科补成 NOT_APPLICABLE。无法安全隔离的 JSON 截断仍拒绝，不能从半个 JSON 捏造有效稿。

## Chair 输入重组

生产 Chair 输入包含统一 P/E、上游独立交接、药学交接、明确的 `missing_opinions` 和 `synthesis_mode`。首次 Chair 的可精确绑定药学 checks 压缩为 S 引用、target 和 status；可精确绑定的 medication report 以 S 引用替代重复正文。修订视图仍保留完整 checks，避免修订时丢失药学评估细节。

对 Run 2 冻结快照的实际离线比较：

- 患者 P、证据 E 和六科交接逐字段相同；Molecular Pathology、Neurosurgery 仍明确失败，没有伪造意见。
- 两个药学 target、两项 check 及全部 medication report 均可按原路径恢复，内容一致。
- 可见输入由 23,098 降至 22,083 UTF-8 bytes，重复字符串实例由 152 降至 140。减少幅度有限，不把该结果夸大为显著优化。
- 上述为字符/字节估算，不是 Provider 实报 token；真实输入 token 以实验 usage 为准。

历史 Primary Oncology 的 24 个 reference-only episode 和 Pharmacy 缺失 `entry_kind` 使当前模型不能直接重读旧档案。实验脚本使用固定历史提交的只读结构构造适配，并核验迁移前后逐字段等值；不删除、不补写、不修改历史产物。该适配只属于合成组件实验，不是生产验收绕过。

## 独立审查后的追加闭环

独立 Interface Auditor 不只检查测试，还实际构造并执行了反例。主 Agent 逐项复现后完成以下修复：

1. **E-only 状态采纳**：采纳域现仅含带 P 的 AssessmentItem；该意见仍是合法专科对象，可参与 disposition，不会被程序补造 P。
2. **reference-only episode**：Pydantic wire 入口曾接纳而规范模型整稿拒绝。现定位到 `specialty_details/episodes/<item>`，一次修复只开放该条目，原始回复及其他有效字段保留。
3. **历史 S 日期修复**：只有实际需要 `observation_date/date_precision` 修复的 timeline adoption 才在修复视图中水合。全局水合曾使重复 adoption 补丁混入 `source_ref` 与完整字段；选择性水合后，重复采纳补丁和历史日期补丁分别通过。
4. **实验评分**：函数名错误、Provider Schema 失败、Runtime 失败、预算/调用错误、重复循环、单字符语义退化或缺少第二次实际执行均不能产生 `CHAIR_COMPONENT_PASS`。
5. **评价器健壮性**：旧 wire 使用 `action_key/action_refs`；`null`、非字符串键和非字符串引用只记为拒绝/非法引用，不再中断整批评分。
6. **重复检测**：24 字符 shingle 与句子重复阈值不再额外要求 `finish_reason=length`。因此 A2 的 `tool_calls` 回复也正确计为重复退化。

上述均为 **VERIFIED（离线反例与固定合成回复）**。它们证明具体程序路径已闭合，不证明真实模型下一次输出必然正确。

## 验证状态

- Schema、Prompt、Validator 对齐和局部恢复：**VERIFIED（离线最小反例与固定回复）**。
- 输入压缩的字段和引用完整性：**VERIFIED（Run 2 合成快照离线对照）**。
- 新接口的真实模型稳定性：以本轮 2×2 实际回执为准；两次采样不足以证明普遍能力或永久消除重复循环。
- 临床语义正确性：**REQUIRES CLINICAL REVIEW**。
