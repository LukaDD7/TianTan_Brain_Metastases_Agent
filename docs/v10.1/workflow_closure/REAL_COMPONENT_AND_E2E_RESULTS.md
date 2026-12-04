# Real component and E2E results

固定合成病例 `SYNTHETIC_MDT_CASE_001`，实际模型 `deepseek-v4.1-flash`，所有实验窗口独立保存。实报 token 与无响应预留分开结算。实际模型列表、请求正文、输出 Schema、系统提示、上下文指纹、原始响应、计时及角色结果在讨论包 `campaign/` 下。

| 窗口 | 运行 ID | 结果 |
|---|---|---|
| 放疗来源首答 | `20261204T162624_ef62db0f4e9a` | VERIFIED · HTTP 和结构完成。当时接受结果。现有验收复查命中两条结束语变体循环，并缺 P0005 finding。仅作诊断。 |
| 放疗定点修复 | `20261204T164429_ad7bc75e9dd5` | VERIFIED · 一次修复被接纳。两条修复字段与原始工具参数逐项对应。其余字段及两项放疗计划保留。 |
| 原始资料 E2E | `20261204T162924_febe2feac0e9` | VERIFIED · 真实 Prepare、六个专科、Chair 与 Auditor 均派发。Chair 装配成功，Auditor 请求发出后连接被重置，终态 `incomplete/provisional`，未发布决策。 |
| 初次独立交接 | `20261204T165655_58f3a05c7b97` | VERIFIED · Pharmacy 一次字段修复后接纳，Chair 首答及增量核对接纳。审核前触发 22,000 上下文门控。沿用有残留变体循环的放疗首答，留作反例诊断。 |
| 合格独立交接 | `20261204T170729_ccc610bbb83e` | VERIFIED · 使用当前验收下合格的真实放疗定点修复。Pharmacy 与 Chair 的有限再生成被接纳，增量核对一次完成。Auditor 推理上下文检查通过，全局输入预算差 78 tokens，未发出请求。 |
| 合格候选独审 | `20261204T171831_0e103e3a3bf4` | VERIFIED · 重建上一窗口未发出的实际审核上下文和 Schema，仅使用新的执行身份。独立审核再生成一次后接纳，同稿绑定成功。Revision 因长度截断，Re-review 未执行。 |
| 主要肿瘤专科定点复验 | `20261204T173021_8b09f0285fcd` | VERIFIED · 冻结原有上下文，以更新后的角色提示及 Wire Schema 发出单次请求。一个 episode 仍缺必需 P。`tool_calls` 正常结束，1,926 完成 tokens，低于 16,384 上限。未派发恢复。 |

## 从原始资料运行

**VERIFIED** · Prepare 的两条用药名称与 Imaging 的部分操作、解剖标签退化为单字符。一次字段修复后各得到部分交接。Primary Oncology 的初答与有限再生成均漏了嵌套 episode 的必需来源。Molecular Pathology 完整接纳。Neurosurgery 漏了操作目标的必需 statement。Radiation 与 Pharmacy 到达 10,000 完成 tokens 上限。前三个上游恢复机会用完后，后续专科恢复和初始 Pharmacy Delta 未派发。Chair 得到可供审阅的 Provisional 规范稿。Auditor 传输在 `REQUEST_SENT` 后约 101.5 秒重置，`errno 54`，`OUTCOME_UNKNOWN`，没有响应正文和实报用量，也没有自动传输重发。

## 合格候选、药学及审核

**VERIFIED** · 合格交接使用逐项重验的历史上游和真实 Radiation 修复。其中肿瘤内科有参考项壳被隔离，历史分子病理、神外与 Prepare 存在缺口。Chair 首答截断，有限再生成形成 8 项行动、13 条时间线、4 项专科处置和 5 项未决问题。Pharmacy Delta 提交 8 项对应核对，终态保留 5 项条件性、1 项已核对及 2 项未核对。药学限制进入同稿 Auditor 输入。

**VERIFIED** · 同一候选在新增审核运行中重新校验稿件、药学产物和 P/E/S 映射。首个 Auditor 应答将 8,192 个完成 tokens 全部用于推理，未提交工具参数。有限再生成提交有效审核。审核与新运行 ID、稿件 SHA-256、正式 Auditor 阶段、完成回执和审阅摘要一一对应。6 项重大问题涉及无来源锚点的总体判断和行动、药学参与遗漏、两个药学安全前提、日期字段和时间线重复。1 项轻微问题涉及一条影像观察的冗余与跨段来源。核对 13 条时间线的结构化日期确实为空。引用或药学匹配存在时仍须核查适用性。

**VERIFIED** · 当次确有可修复发现，因此派发一次生产 `semantic_revision`。Provider 在 8,192 个完成 tokens 处截断，实报 4,492 个推理 tokens 和 3,699 个文本 tokens。工具参数在 6,606 字符处截断于未闭合的 JSON 字符串，未通过结构验收。Runtime 未生成替代稿，未用旧稿审核批准新稿。Re-review `NOT RUN`。报告保留原稿和配对审核，`status=incomplete`、`synthesis_mode=provisional`、`review_status=major_findings`、`decision=null`。

**REQUIRES CLINICAL REVIEW** · 该工作流研究稿及审核所作的医疗判断、举证适用性和建议的修改均需医生评估。

## 物理请求台账

**VERIFIED** · 27 次物理 POST，零传输重发。Provider 实报 236,631 输入 tokens 和 113,362 完成 tokens，共 349,993。一次结果未知的请求保留 69,355 tokens。保守结算为 419,348 tokens。剩余 180,652 tokens 和 13 次 POST。费用 `UNKNOWN`。

表中生成状态取自运行时回执。各窗口的稿件接纳和限制见上文与对应角色记录。推理和文本计数采用 Provider 原值，细项与完成总数可能相差 1。空值表示未收到实报。完整请求、响应、Schema、提示和上下文指纹见包内 `campaign/verified_dispatches.json`，可用物理尝试 ID 前缀定位原件。

| 窗口 | 阶段 | 操作 | 尝试 ID 前缀 | 生成状态 | finish_reason | 输入 | 完成 | 推理 | 文本 | 秒 |
|---|---|---|---|---|---|---:|---:|---:|---:|---:|
| `radiation` | `radiation` | `initial` | `cc1fb735b1f0` | `completed` | `tool_calls` | 6,836 | 1,896 | 1,396 | 499 | 27.1 |
| `e2e` | `prepare` | `initial` | `0039947692f4` | `failed` | `tool_calls` | 4,903 | 5,167 | 2,082 | 3,084 | 48.8 |
| `e2e` | `prepare` | `field_repair` | `33fcdbed8f62` | `completed` | `tool_calls` | 5,090 | 124 | 43 | 80 | 3.3 |
| `e2e` | `imaging` | `initial` | `aa5de2137e79` | `failed` | `tool_calls` | 5,257 | 3,242 | 580 | 2,661 | 26.0 |
| `e2e` | `imaging` | `field_repair` | `0aced82f8658` | `completed` | `tool_calls` | 6,309 | 1,078 | 632 | 445 | 47.8 |
| `e2e` | `primary_oncology` | `initial` | `23d5354ffdb0` | `failed` | `tool_calls` | 5,845 | 2,402 | 1,232 | 1,169 | 29.1 |
| `e2e` | `primary_oncology` | `regenerate` | `bca555f3bfb0` | `failed` | `tool_calls` | 5,872 | 985 | 606 | 378 | 64.0 |
| `e2e` | `molecular_pathology` | `initial` | `02599e0f5eaf` | `completed` | `tool_calls` | 5,347 | 2,659 | 2,023 | 635 | 37.8 |
| `e2e` | `neurosurgery` | `initial` | `657d0970a1f4` | `failed` | `tool_calls` | 8,381 | 2,139 | 2,028 | 110 | 44.4 |
| `e2e` | `radiation` | `initial` | `15cf23e88880` | `failed` | `length` | 8,747 | 10,000 | 2,405 | 7,594 | 114.3 |
| `e2e` | `oncology_pharmacy` | `initial` | `129c70f264d0` | `failed` | `length` | 9,405 | 10,000 | 1,670 | 8,329 | 37.0 |
| `e2e` | `orchestrator` | `initial` | `30a65dfa6d79` | `completed` | `tool_calls` | 7,744 | 6,196 | 1,069 | 5,126 | 87.5 |
| `e2e` | `evidence_auditor` | `initial` | `f0378312b47e` | `failed` | — | — | — | — | — | 101.5 |
| `repair` | `radiation` | `field_repair` | `e8bbce579b62` | `completed` | `tool_calls` | 6,345 | 402 | 171 | 230 | 7.5 |
| `handoff` | `oncology_pharmacy` | `initial` | `664ec6fab369` | `failed` | `tool_calls` | 8,151 | 5,918 | 2,315 | 3,602 | 49.1 |
| `handoff` | `oncology_pharmacy` | `field_repair` | `8eccd29a1481` | `completed` | `tool_calls` | 8,922 | 261 | 123 | 137 | 9.9 |
| `handoff` | `orchestrator` | `initial` | `dd8d55f51819` | `completed` | `tool_calls` | 12,335 | 6,064 | 1,957 | 4,106 | 60.8 |
| `handoff` | `pharmacy_delta` | `initial` | `e90ab53c5d92` | `completed` | `tool_calls` | 13,957 | 5,008 | 2,990 | 2,017 | 40.8 |
| `handoff_qualified` | `oncology_pharmacy` | `initial` | `84ef7edb07ef` | `failed` | `tool_calls` | 8,442 | 4,882 | 1,220 | 3,661 | 26.7 |
| `handoff_qualified` | `oncology_pharmacy` | `regenerate` | `b270df916b5c` | `completed` | `tool_calls` | 8,465 | 1,847 | 1,359 | 487 | 19.8 |
| `handoff_qualified` | `orchestrator` | `initial` | `766a75cddc57` | `failed` | `length` | 8,113 | 8,192 | 6,097 | 2,094 | 64.5 |
| `handoff_qualified` | `orchestrator` | `regenerate` | `be001a6b00f3` | `completed` | `tool_calls` | 8,163 | 4,507 | 496 | 4,010 | 33.0 |
| `handoff_qualified` | `pharmacy_delta` | `initial` | `63ee16c14fd5` | `completed` | `tool_calls` | 10,146 | 7,571 | 5,967 | 1,603 | 45.1 |
| `audit_qualified` | `evidence_auditor` | `initial` | `b204967a2005` | `failed` | `length` | 17,369 | 8,192 | 8,192 | 0 | 78.6 |
| `audit_qualified` | `evidence_auditor` | `regenerate` | `5abed9b4db6f` | `completed` | `tool_calls` | 17,416 | 4,512 | 2,808 | 1,703 | 48.1 |
| `audit_qualified` | `revise` | `semantic_revision` | `1ea105e686b6` | `failed` | `length` | 23,211 | 8,192 | 4,492 | 3,699 | 42.6 |
| `oncology_prompt` | `primary_oncology` | `initial` | `5328dfd78541` | `failed` | `tool_calls` | 5,860 | 1,926 | 1,652 | 273 | 14.1 |
