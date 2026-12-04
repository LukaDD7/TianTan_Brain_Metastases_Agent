# Chair 输出机制对照

**VERIFIED** · 强制工具调用配合放宽后的叙述 Schema，两次都提交了完整工具参数，165 个叙述值中没有单字符。JSON Object 的四次响应都包含完整的叙述段，两次达到输出上限，另两次虽提交了可解析的 JSON，仍因结构或语义问题被拒。八份样本首答均未通过 Runtime 接纳。

## 设计与预检

**VERIFIED** · 以授权合成病例 `SYNTHETIC_MDT_CASE_001` 和历史 B 条件为固定输入，禁用 R3 投影。四组使用 Boyue 的 `deepseek-v4.1-flash`、temperature 0、reasoning_effort low、max_tokens 8192 和非流式输出。每个新样本只发送一次，分别保留请求、传输尝试、原始响应、Provider 用量与本地校验。

| 条件 | 提交方式 | 字符约束 |
| --- | --- | --- |
| A | 强制 ChairSynthesis 工具调用 | 原始 |
| B | 强制 ChairSynthesis 工具调用 | 叙述字段放宽 |
| C | JSON Object 正文 | 原始 |
| D | JSON Object 正文 | 叙述字段放宽 |

A1 使用历史 `flash-b1`。前置检查重新构造了历史 B 的生产请求，逐项核对系统提示、上下文、工具 Schema、精确模型 ID、POST 与原始响应回执。C/D 保留完全相同的前两条消息，在第三条消息附上完整 Schema 与正文 JSON 的提交指令。两种机制因此也改变了 Schema 和提交指令的携带位置，无法用这个设计区分提示位置、工具解码和解码参数各自的作用。

冻结的第一轮是 B1、C1、D1，最坏预留 122,856 tokens。第二轮是 A2、D2、C2、B2，最坏预留 163,652 tokens。预算按完整 POST 的紧凑 UTF-8 字节数、2,048 输入余量与输出上限计算，实际统计只采信 Provider 回执。独立能力探针按 2,643 tokens 保守预留计入全局预算，实报用量未知。首轮和探针合计占用 47,896 tokens 后，原 250,000 tokens 全局预留额度无法同时容纳第二轮和 50,000 tokens 保留额度。第二轮准入前以独立回执将总额度调整到 265,000，准入后保留 53,452 tokens。计划中的样本与 POST 由相同指纹约束，实报用量目标上限仍为 160,000。七次新主请求实报 55,186 输入和 47,578 输出 tokens，合计 102,764。

## JSON Object 能力

**VERIFIED** · Boyue 请求文档列出 `response_format`。独立探针经历一次连接错误，未取得 HTTP 响应。随后经本地可用网络路由，在相同 HTTPS 主机上完成 TLS 校验并通过模型目录确认精确模型 ID。C/D 使用 `response_format={"type":"json_object"}`，四次均收到 HTTP 200 和正文输出，其中两次提交了完整 JSON 对象。**UNKNOWN** · 端点内部对 JSON Object 解码的约束机制未公开。[Boyue ChatCompletionRequest 文档](https://s.apifox.cn/apidoc/docs-site/5433396/225642726d0)

## 每次响应

| 样本 | 结束原因 | JSON / Wire Schema | 判断引用检查 | Semantic Validator | Runtime 接纳 | 输入 / 完成 / 推理 / 文本 tokens | 延迟（秒） |
| --- | --- | --- | --- | --- | --- | --- | --- |
| A1 | tool_calls | 通过 / 通过 | 通过 | REJECT | 拒绝 | 8,218 / 1,908 / 1,698 / 209 | 308.8 |
| A2 | tool_calls | 通过 / 通过 | 通过 | REJECT | 拒绝 | 8,218 / 2,359 / 1,937 / 421 | 26.7 |
| B1 | tool_calls | 通过 / 通过 | 通过 | PASS | 拒绝 | 8,022 / 5,385 / 1,026 / 4,358 | 49.2 |
| B2 | tool_calls | 通过 / 通过 | 通过 | PASS | 拒绝 | 8,022 / 7,763 / 2,540 / 5,222 | 78.7 |
| C1 | length | 失败 / NOT RUN | NOT RUN | NOT RUN | 未取得候选 | 7,801 / 8,192 / 4,172 / 4,019 | 63.3 |
| C2 | stop | 通过 / 失败 | 通过 | PASS | 拒绝 | 7,801 / 8,164 / 4,223 / 3,940 | 69.2 |
| D1 | length | 失败 / NOT RUN | NOT RUN | NOT RUN | 未取得候选 | 7,661 / 8,192 / 4,770 / 3,421 | 66.5 |
| D2 | stop | 通过 / 通过 | 通过 | REJECT | 拒绝 | 7,661 / 7,523 / 4,498 / 3,024 | 76.7 |

**VERIFIED** · C2 把顶层必需的 `no_action_reason` 写进了 `overall_assessment`，触发了顶层缺字段和嵌套额外字段检查。D2 的一条未决问题描述为不完整片段，且四条专科处置关联了判断但缺少 `difference`。C1 和 D1 仅对截断前完整出现的字段作离线统计，分别观察到 92 和 86 个叙述值，均没有单字符。两份截断响应仍无法进入绑定与 Runtime 接纳。

**INFERRED** · 在固定 8,192 输出上限下，B 是更直接的生产修复候选。C/D 的完整正文或完整前缀说明相同模型与临床任务可以形成充分的句子。工具调用与叙述约束的组合能稳定复现本次观察到的退化。每个条件只有两个样本，Provider 内部实现和跨病例稳定性仍待验证。**REQUIRES CLINICAL REVIEW** · 任何语言完整性指标都无法代替临床正确性与来源适用性的审阅。

## 复现材料

原始数据保存在授权本地工作区 `workspace/traces/v10_1_chair_output_ablation_teNZfF/`。其中 `campaign/plan.json` 固定完整 POST，`plan_fingerprint.json` 验证计划完整性，每个样本目录保存独立请求和回执，`wave_2_budget_amendment.json` 记录预算调整。旁边的 `campaign_summary.json` 保存逐样本字段统计，`probe_offline_checks.log` 记录离线对照和故障注入。[诊断脚本](../../../scripts/v10_1_chair_output_ablation.py)
