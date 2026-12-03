# 每个角色实际收到的上下文

**VERIFIED（离线实发请求体）。** 本次从 HTTPX 接收端取回完整 POST，逐条比对角色系统提示、本次 JSON 视图、强制函数名、参数 Schema 与本地请求快照。临床输入只有 `SYNTHETIC_MDT_CASE_001` 的八段虚构文字。生产入口通过 `Run.context → stage_prompt → StageBoyue._body` 投递 system 与 user 两条消息。系统消息来自对应 Prompt 文件。首答没有单独的 developer 消息、聊天历史、旧患者会话或长期记忆。用户消息携带本阶段允许的完整字段。模型通过一个绑定本次逻辑身份的函数提交结果。[执行图与 Prompt 索引](EXECUTION_MAP.md) · [请求构造](../../mdt_v10_multi/budget.py) · [字段投影](../../mdt_v10_multi/fields.py)

## 增量分支的十二个请求

所有行都收到 P0001–P0008、病例时点和知识截止。下表用 E1/E2 表示 E0001/E0002。“前三科”指影像、原发肿瘤、分子病理。“前五科”另含神经外和放疗。输入估算是请求 JSON 的 UTF-8 字节数加 512，包含工具定义。模拟端按字节生成 usage；本次真实 Provider 输入/输出均为 `null`。十二次模拟回执均为 `tool_calls`，参数完整，未观察到输入删 P 或输出截断。[固定病例](../../mdt_v10_multi/tests/fixtures/workflow/patient.txt) · [数据与计量来源](../../mdt_v10_multi/tests/workflow_gateway.py) · [轨迹摘要](receipts/workflow_synthetic_20261203.json)

| Agent / 阶段 | 上游、证据和对象 | 输入估算 | 模拟输入 tokens | 请求输出上限 | 模拟输出 tokens |
|---|---|---:|---:|---:|---:|
| Prepare | 虚构目录 synthetic_orbit，无 E，尚无专科 | 10,615 | 2,673 | 32,768 | 164 |
| Imaging | Prepare 有来源的观察与用药、取证覆盖、E1，无上游意见 | 12,727 | 3,198 | 32,768 | 85 |
| Primary Oncology | 同一准备视图、自己的覆盖、E1，无影像科意见 | 14,672 | 3,694 | 32,768 | 98 |
| Molecular Pathology | 同一准备视图、自己的覆盖、E1，无另两科意见 | 13,085 | 3,290 | 32,768 | 79 |
| Neurosurgery | 前三科完整可见意见与 S、Prepare、本科覆盖、E1 | 14,409 | 3,603 | 32,768 | 43 |
| Radiation | 同一前三科快照、Prepare、本科覆盖、E1/E2，无神外意见 | 15,862 | 3,978 | 32,768 | 46 |
| Oncology Pharmacy | 前五科、Prepare、E1、含两条原始报告的 Cloudsail/RX001 | 19,364 | 4,875 | 32,768 | 178 |
| Chair | 六科 S、准备限制、E1/E2、RX001 冲突核对和新增 RX002 | 20,444 | 5,139 | 32,768 | 395 |
| Pharmacy delta | 六科、主席行动、旧 RX001/002 释义和待写 RX003、E1/E2 | 13,036 | 3,165 | 32,768 | 33 |
| Evidence Auditor | 六科、初稿和行动目标、基础/delta 核对、可确认范围、E1/E2 | 18,438 | 4,530 | 32,768 | 61 |
| Revise | 六科、准备限制、药学、带 target_id 的初稿、F001、E1/E2 | 29,712 | 7,553 | 32,768 | 70 |
| Re-review | 六科、修稿和初稿、prior 目标、F001、实际编辑、药学与 E1/E2 | 22,311 | 5,501 | 32,768 | 13 |

基础三科均可看到完整 P。影像科能将左顶叶变化与右额不确定病灶分开，原发科能从 P0006 区分胸部和颅内变化，分子科能从 P0002 判断 Q7 的标本来源。神外与放疗各自能使用这三份解释，分别看 P0008 的手功能偏好及 P0004 的缺靶区图。药师有 P0003 和 P0007 原文，即使 Prepare 未提取 Paperfold，仍可主动报告这次用药。它收到 E1；E2 被放疗读到，但上游意见没有引用。主席和独审通过冻结证据集同时收到 E1、E2。[可见证据规则](../../mdt_v10_multi/evidence.py) · [逐对象交接](DATA_LINEAGE_AUDIT.md)

**工具与限制。** Prepare 首答可选择 guideline、PubMed 或 OncoKB 的有类型取证任务。实际检索、参数校验、读取与回执由 Runtime 调度。六个专科的调用都只有本角色结构输出工具。本次外部工具配置为空，真实本地目录、检索和正文读取仅访问虚构文本。默认检索、空结果、同运行内复用与角色可见范围可在 `sources/retrieval.json` 区分。Prompt 中既有通用文献查询示例，也有缺来源时说明局限的要求。仅凭模型请求选择的 provider 名称不能证明有工具调用或有证据。[取证路由](../../mdt_v10_multi/evidence.py) · [Prepare 提示](../../mdt_v10_multi/prompts/prepare.md)

**重复、裁剪和可见范围。** 专科收到原始 P 与 Prepare 提取的来源摘要。药学部分同时保留来源科意见与核对视图，须按 episode/RX 对照；本次实测冲突已降为 conditional。主席只收 Prepare 限制、全 P 与六科意见；未进入专科意见的 Prepare 摘要不在主席的 prepared 字段中。修订和重审需要同时提供前后代次，最长输入出现在修订。原文窗口受本地读取的 1,800 字符约束。`bounded` 模式的 Prepare 可移除末尾目录条目并重建契约，`observe` 下本次病例各 stage 的八个 P 均逐字比对。对长真实病例的临床要点覆盖与模型注意力为 **UNKNOWN**。本地绝对路径已从模型侧指南定位移除，完整来源落在授权本机。[证据窗口与过滤](../../mdt_v10_multi/evidence.py) · [来源投影](../../mdt_v10_multi/fields.py)

## 逐次复核前轮八个真实 Boyue 探针

八个请求由各自独立的合成夹具产生。历史原始脱敏回执与本机归档逐字节相同，SHA-256 为 `1364849f8c5e3e0ce528784979bb92c5725fe7f24a39bd77525368a0cec9e14b`。历史 execution 保存每次逻辑/物理身份、指纹、响应长度、错误、usage、finish_reason、网关和 completion ID。该次运行只持久化了 execution，完整原始响应体及非空 arguments 现为 **UNKNOWN**。本机使用虚构夹具、原执行身份和配置重建请求，逐个对 Prompt、参数 Schema、完整 POST 三个指纹。下表“同”表示三项都相同。“异”表示三项均不同，该重建只能解释任务意图。[历史原始回执](receipts/transport_synthetic_20261203.json) · [探针任务与断言](../../scripts/v10_1_synthetic_provider_smoke.py)

| 请求与动态 Schema | 三哈希 | HTTP / 指定函数 / JSON / 当时 Runtime / 指定绑定 | finish_reason | 参数字符 | 实际输入 / 输出 / 推理 tokens | 最后到达的位置 |
|---|---|---|---|---:|---:|---|
| Imaging，色卡观察带 P 与 E | 同 | 200 / 是 / 是 / 否 / 否 | tool_calls | 185 | 2,567 / 209 / 97 | 一个 assessment 缺 P 或 E，未接纳 |
| Pharmacy，Lumenmint 的单 RX 核对 | 同 | 200 / 否 / 否 / 否 / 否 | length | 0 | 2,969 / 512 / 512 | 输出额度耗尽，未取得函数参数 |
| Chair，read_card 行动、时序与 S 采纳 | 同 | 200 / 否 / 否 / 否 / 否 | length | 0 | 2,920 / 512 / 512 | 输出额度耗尽，未取得函数参数 |
| Revision，原行动 target_id、F001、替换 key | 异 | 200 / 是 / 是 / 是 / 是 | tool_calls | 559 | 4,929 / 272 / 48 | 当时断言确认原行动 0、F001 和 read_lilac → A1 |
| Evidence Auditor，色卡行动与出处 | 同 | 200 / 是 / 是 / 是 / 是 | tool_calls | 368 | 1,251 / 231 / 71 | 问题绑定 actions/0 与 P0001 |
| FieldCorrections，仅编辑无效 RX | 异 | 200 / 是 / 是 / 是 / 是 | tool_calls | 19 | 745 / 69 / 6 | 当时单项补丁命中，本地合并核对通过 |
| Prepare，选择 guideline 任务分支及 corpus | 同 | 200 / 是 / 是 / 是 / 否 | tool_calls | 217 | 2,911 / 386 / 281 | 未命中同一任务的联合断言 |
| Re-review，关闭 prior finding | 同 | 200 / 是 / 是 / 是 / 是 | tool_calls | 50 | 1,619 / 161 / 80 | F001 映回原 finding 0 |

**Imaging。** 同哈希请求的 user JSON 含 P0001 的色卡观察和 E0001 原文，系统提示要求引用两者，Schema 引用域亦包含这些值。本地错误是 `assessment requires a P or E reference`。证据支持“返回条目的引用缺失”；无法从原件确认模型为何漏填或重建完整回答。

**Pharmacy 与 Chair。** 两个回执均记录 `length`、512 输出、512 reasoning 和零参数字符。可以定位到此次输出侧上限。输入和 Schema 已到达网关。换用生产输出上限后的函数完成率为 **UNKNOWN**。

**Prepare。** 请求内确有 `swatch-index` 目录和 P0001。历史断言要求同一条任务同时满足 `provider=guideline`、`corpus_ids=['swatch-index']`、含 P0001。一个合法 Preparation 可以通过局部校验却没有满足三项的任务。具体缺失的子项和原参数为 **UNKNOWN**。六份哈希相等的重建请求、两份有差异的请求和逐项机器比对均在本机讨论包 `probe-reconstruction/`。这些材料均未沿用为本轮模型回答。[历次验收口径](PROVIDER_SMOKE_TEST_REPORT.md) · [本轮 E2E 停止位置](FULL_SYNTHETIC_E2E_REPORT.md)
