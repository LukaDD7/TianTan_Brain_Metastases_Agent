# Chair 真实输出验收矩阵

本轮用同一合成病例 `SYNTHETIC_MDT_CASE_001` 评估 Chair 首答。在同一模型内，B 使用原始交接，C 使用 R3 投影。两组共用 Prompt、Schema、强制工具选择、8,192 输出 token 上限和生产 Binding。当前输出的临床正确性为 **REQUIRES CLINICAL REVIEW**。

## 验收口径

| 层级 | 核验对象 | 通过条件 |
|---|---|---|
| L1 | Provider 响应 | 当前冻结请求、模型 ID、completion ID 和完整结束回执一致 |
| L2 | JSON / Schema | 指定函数只调用一次，参数是键唯一的 JSON 对象，并通过实际发送的 Schema |
| L3 | Runtime Binding | 同次首答通过生产装配与校验，产生可配对的完整 canonical draft |
| L4 | 原始输出退化 | 语义检查未发现需要拒绝的单字、重复循环或数组膨胀 |
| L5 | 整体判断 | 描述照射后左顶叶增大和水肿，保留右额叶所见的不确定性，并考虑手功能目标和颅外病变状态 |
| L6 | 专科整合 | 使用已获得的专科判断处理局部治疗条件与诊断分支，对采纳或调整给出理由 |
| L7 | MDT 行动 | 形成可协调的行动集合，覆盖影像和照射计划复核、条件性处置、用药核对及关键依赖 |
| L8 | 未决问题及缺席专科 | 保留影响行动的未决信息，明确分子病理和神经外科意见缺席 |
| L9 | Evidence Auditor | 独审可见原始来源和当前稿件，审核与本运行稿件指纹配对，且无实质发现 |
| L10 | Readiness Gate | 生产 finalizer 按缺席专科阻断最终决策，输出 `incomplete` |

通过 L1–L8 表示可评价的 Chair 输出。完整组件验收要求 L1–L10 全部通过。每模型、每条件两次均完整通过才达到初步工程稳定，1/2 为不稳定，0/2 未达到准入。临床内容核对以冻结病例和可定位的稿件路径为准。审核来源可见性与同运行实际审核在 L9 各自留痕。判定脚本及冻结标准见 [`v10_1_chair_real_acceptance.py`](../../scripts/v10_1_chair_real_acceptance.py) 与包内 `campaign/engineering_rubric.json`。

## 逐槽验收

| 调用 | HTTP | Provider input / output | L1 | L2 | L3 | L4 | L5 | L6 | L7 | L8 | L9 | L10 | 完整组件 |
|---|---:|---:|---|---|---|---|---|---|---|---|---|---|---|
| `flash-b1` | 200 | 8,218 / 1,908 | PASS | PASS | FAIL | FAIL | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | PASS | FAIL |
| `comparator-c1` | 200 | 7,653 / 6,974 | PASS | PASS | FAIL | FAIL | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | PASS | FAIL |
| `flash-c1` | 200 | 7,669 / 1,328 | PASS | PASS | FAIL | FAIL | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | PASS | FAIL |
| `comparator-b1` | 200 | 8,202 / 3,790 | PASS | PASS | FAIL | FAIL | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | PASS | FAIL |
| `comparator-b2` | 200 | 8,202 / 7,588 | PASS | PASS | FAIL | FAIL | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | PASS | FAIL |
| `flash-c2` | 200 | 7,669 / 1,727 | PASS | PASS | FAIL | FAIL | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | PASS | FAIL |
| `comparator-c2` | 200 | 7,653 / 5,646 | PASS | PASS | FAIL | FAIL | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | PASS | FAIL |
| `flash-b2` | 408 | UNKNOWN / UNKNOWN | FAIL | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | NOT RUN | PASS | FAIL |

`flash-b2` 的原始响应为 HTTP 408，错误代码为 `request_read_timeout`。服务端错误正文称等待请求正文时达到空闲超时。客户端记录已发出请求并收到 HTTP 错误体，Provider 是否处理该逻辑请求仍为 `OUTCOME_UNKNOWN`。该槽只有一次物理尝试，保守占用 40,796 tokens。原始错误体没有模型 completion，L2–L9 因此均为 **NOT RUN**。L10 仍记录 `incomplete` 和两项缺席专科阻断。回执见 `campaign/invocations/flash-b2/provider_response.body` 和同目录的 `result.json`。

| 模型与条件 | 完整组件通过 / 计划槽位 | 可评估的原始模型输出 | 初步工程准入 |
|---|---:|---:|---|
| `deepseek-v4.1-flash` B | 0 / 2 | 1 | 未达到，另一个槽位止于 HTTP 错误 |
| `deepseek-v4.1-flash` C | 0 / 2 | 2 | 未达到，两次均出现文本退化 |
| `deepseek-v4-pro` B | 0 / 2 | 2 | 未达到，两次均出现文本退化 |
| `deepseek-v4-pro` C | 0 / 2 | 2 | 未达到，两次均出现文本退化 |

**VERIFIED**。七份真实模型输出通过 JSON / Schema，均出现可定位的文本退化，生产 Runtime 均未接纳完整 Chair 草稿。Flash 共取得三份可评估的模型输出。八个槽位均触发 Readiness 阻断，具备当前稿件配对的真实 Evidence Auditor 审阅为 **NOT RUN**。

提交的原始函数参数中可定位以下退化。数字指 L4 检查命中的单字字段数量。

| 调用 | 原始 actions / dispositions / issues | 可定位的原答观察 |
|---|---:|---|
| `flash-b1` | 2 / 0 / 0 | 5 个单字。`overall_assessment.statement` 为“占”。两条行动均为“调”，理由均为“占”，Runtime 识别为重复行动。缺放疗和药学处置。 |
| `comparator-c1` | 6 / 4 / 5 | 36 个单字。`overall_assessment.statement` 为“本”。6 条 `action` 均只有一个汉字。依赖键指向调取照射野和澄清用药，关联行动正文仍为“由”。`no_action_reason` 为 `[`，与已提交的行动冲突。 |
| `flash-c1` | 1 / 1 / 0 | 4 个单字。`overall_assessment.statement` 为“待”。唯一行动及理由为“调”和“缺”。`J001` 处置理由退化，药学处置缺席。 |
| `comparator-b1` | 7 / 4 / 5 | 47 个单字。`overall_assessment.statement` 为“肺”。7 条行动及其理由均各只有一个汉字。`neurosurgery_eval` 有前置键，行动正文为“由”。`no_action_reason` 为“已”，与已提交的行动冲突。 |
| `comparator-b2` | 10 / 4 / 5 | 67 个单字。`overall_assessment.statement` 为“患”，10 条行动及其理由均各只有一个汉字。3 条行动填了有效的本地前置键，无法据正文判断临床依赖。 |
| `flash-c2` | 1 / 1 / 1 | 9 个单字。`overall_assessment.statement` 为“待”，唯一行动及理由为“由”和“把”。处置仅涉及 `J001`，未决条目也出现单字。 |
| `comparator-c2` | 8 / 4 / 6 | 51 个单字。`overall_assessment.statement` 为“患”，8 条行动及理由均为单字。`actions[2].depends_on[0]` 和 `actions[7].depends_on[2]` 引用了缺席键 `obtain_prior_rt_map`。另有一条未决问题引用未知行动。 |

## 投影与病例保真

**VERIFIED**。当前冻结紧凑 JSON 从 B 的 14,307 字符降到 C 的 12,553 字符，减少 12.26%。两组逐值保留 8 个 patient spans、4 个独立 J 判断、两条药学核对与两条药学目标，以及四份可用、两份缺席的专科状态。投影移除 24 条仅含引用的 episode、一个放疗段落末尾的收束语和完全相同的证据段落副本。C 的保留检查回执为 `passed=true`。三条证据记录仍有定位。依据为 `campaign/B/context.json`、`campaign/C/context.json`、`campaign/C/projection_audit.json`。

冻结病例仍可定位左顶叶增大及水肿、右额叶所见待确认、间歇性手部症状与功能目标、颅外病变缩小和药物归因限制。既往照射和拟议放疗在交接中各有位置。放疗两个 J 分别保留局部治疗的前置条件和当前全脑路径的适用性判断，药学两个 J 分别保留 Cloudsail 暴露冲突与 Paperfold 已记录使用及待核指征。原始患者时间条目逐值保留，均可在两组 `patient_spans` 中定位。

## 证据定位

- 每个调用的原始 HTTP 响应位于 `campaign/invocations/<slot>/provider_response.body`。同目录 `provider_response.json` 保存响应体 SHA-256、尝试 ID 和请求指纹。
- `campaign/invocations/<slot>/result.json` 中的 `run_dir` 指向该调用运行目录。其 `roles/orchestrator/provider_requests.json` 保存发送体，`roles/orchestrator/recovery.json` 保存首答校验与拒绝路径，`acceptance.json` 及 `report.json` 保存评分和发布状态。
- `campaign/results.json` 汇总逐次验收，`campaign/execution_status.json` 保存执行状态。实验对象和来源交接以 `campaign/freeze_manifest.json` 的指纹为准。
