# V10.1 Chair 真实验证报告

两种真实模型在同一合成病例的 B/C 受控实验中均未达到初步工程准入。8 个计划槽位全部执行并结算。7 份原答通过 JSON 和实际发送的 Schema，均在 Provider 返回的函数参数中出现单字文本退化，生产 Runtime 拒收。Flash-B2 返回 HTTP 408，Provider 处理状态为 **UNKNOWN**。四个单元的完整通过数均为 0/2。 [逐次验收](CHAIR_OUTPUT_ACCEPTANCE_MATRIX.md)

| 模型 | B 原始交接 | C R3 投影 |
| --- | --- | --- |
| `deepseek-v4.1-flash` | 0/2，1 份退化原答，1 次 408 | 0/2，2 份退化原答 |
| `deepseek-v4-pro` | 0/2，2 份退化原答 | 0/2，2 份退化原答 |

## Q1 · Chair 的职责

**VERIFIED** 实际发送的 Schema 移除了 `basis_refs`、P/E 引用数组、药学工作流字段和结构化执行参数。Chair 表达当前状态、临床理由、专科处置、行动和未决事项。最小 J 键指向上游独立判断，行动局部键表达非线性依赖。Runtime 分配正式身份、保留病历时间线，并继承逐项精确采纳的既有来源和参数。新临床综合作为来源待核实项进入独审，Pharmacy 按临床行动接收增量核对目标。 [接口职责](CHAIR_INTERFACE_RESPONSIBILITY_FINAL.md)

**INFERRED** 字段迁移降低了模型手工维护身份、引用和药学结构的负担。模型实际认知负担及其对输出质量的影响为 **UNKNOWN**。结构修复和来源闭合经过离线验证。冻结实验之后的适配器与调度修订有离线回归证据，真实 Provider 验证状态为 **IMPLEMENTED BUT NOT FULLY VERIFIED**。 [独立复核](INDEPENDENT_REVIEW.md)

## Q2 · Flash 的临床综合

**VERIFIED** 三份可评价的 Flash 原答均退化。B1 的整体判断和两条行动只有单字，两条行动重复，原答未提交任何专科处置。C1 和 C2 各有一条单字行动，专科处置只及 J001。整体判断、跨科分歧处理和可执行行动集合无可接纳的成稿。B2 的 Provider 处理情况和模型生成内容为 **UNKNOWN**。 [原答核对](CHAIR_OUTPUT_ACCEPTANCE_MATRIX.md)

## Q3 · 历史 A 与本轮 B

| 历史 A 槽位 | 已观察结果 |
| --- | --- |
| 12 月 3 日 Flash A1 | 200，旧接口整体判断缺来源绑定，无行动，Runtime 拒绝 |
| 12 月 3 日 Flash A2 | 200，旧接口缺来源绑定且正文循环，无行动，Runtime 拒绝 |
| 12 月 4 日前轮 Flash A | 200，整体判断陷入重复，缺结构化来源，Runtime 拒绝 |
| 12 月 4 日前轮 Pro A | 400，无可评价模型答复，用量 UNKNOWN |

**VERIFIED** 本轮 B 的三份 HTTP 200 原答均通过发送的 Schema，结构化 P/E 填写故障已从首答契约中消除。三份答复的关键文本均退化，两种模型的 B 完整准入均为 0/2。**UNKNOWN** 新接口的真实可靠性是否提高。历史 A 使用旧 Prompt、Schema、交接方式及 32,768 输出上限，且样本组合不同。可比较的是故障形态与原始验收事实。 [12 月 3 日 A](CHAIR_MODEL_COMPARISON.md) · [12 月 4 日历史 A](REAL_PROVIDER_CONTROLLED_EXPERIMENT.md)

## Q4 · R3 投影的增量

**VERIFIED** 投影上下文从 14,307 减至 12,553 字符，实报输入在同模型已取得的 B/C 回执中均相差 549 tokens。四个独立 J 判断、病例时间条目、关键阴性或边界、实际用药与拟议行动的区分、未确认因素、四份可用意见和两份缺席状态均有可定位的保留记录。 [受控实验](CHAIR_CONTROLLED_EXPERIMENT.md)

两组完整准入均为 0/2，**UNKNOWN** 是否有独立的输出质量增益。Flash B 只有一个可评价原答。Pro 在两组完整采样后持续出现单字文本。行动数量的变化对应退化输出，无法据此判断临床覆盖改善。 [原答逐项对照](CHAIR_OUTPUT_ACCEPTANCE_MATRIX.md)

## Q5 · 失败定位

| 层 | 当前结论 |
| --- | --- |
| Provider 返回内容 | **VERIFIED** 7 份 `tool_calls` 原始参数中已有单字文本，整体判断长度均为 1 字。实报输出为 1,328–7,588 tokens，均低于 8,192。 |
| Model capability | **UNKNOWN** 两个精确模型 ID 在共同设置下均退化。由当前回执无法区分模型本身、工具解码和 Provider 转发各自的贡献。 |
| Prompt / Schema | **VERIFIED** 接口形状可形成合法 JSON，语义充分性由额外校验识别。**UNKNOWN** 首答任务负荷或强制工具对文本退化的因果贡献。 |
| Input Context | **VERIFIED** R3 保留矩阵通过，两组均退化。**UNKNOWN** 个别上下文特征对失败的因果贡献。 |
| Provider behavior | **VERIFIED** Flash-B2 的 408 原始错误代码为 `request_read_timeout`，一次物理尝试。该次 Provider 处理、计费与网关内部行为为 **UNKNOWN**。Comparator 的四个新请求均返回 200。 |
| Runtime / Binding | **VERIFIED** 退化已存在于 Runtime 解析前的原答。七份稿件在生产链拒收，Readiness 将八份结果标为 `incomplete`。正向装配、来源修订和配对独审路径有离线回放。 |
| Budget / Scheduler | **VERIFIED** 八个槽位均按冻结次序结算，无全局停机。确认用量 84,227、未知预留 40,796、剩余容量 124,977 tokens。缺用量及单模型 400 的继续调度路径另有故障注入。 |

后续最小诊断应固定同一模型和合成快照，单独改变输出传输形态，配对检查强制函数参数与普通 JSON 文本是否都出现逐字段截短。保持临床内容要求与拒收规则一致，使用独立冻结的调用编号和预算。诊断状态为 **NOT RUN**。 [调度与预算](CHAIR_BUDGET_SCHEDULER_FIX.md)

## Q6 · 完整 MDT E2E 准入

**NOT RUN** 四个单元都缺少可接纳的 Chair 草稿。当前病例还缺分子病理和神经外科意见，真实 Evidence Auditor 无当前规范稿可复核。八次生产 Readiness 检查均阻断决策发布。后续准入要求同模型同条件的两份有效 Chair 首答、同稿独审及完整发布边界验证。任何临床正确性判断均为 **REQUIRES CLINICAL REVIEW**。 [生产边界与离线同稿回放](INDEPENDENT_REVIEW.md)
