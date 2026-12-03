# 完整合成 MDT 执行验收

**FULL_SYNTHETIC_E2E_BLOCKED。** 本轮没有发送真实 Boyue 请求。生产 CLI 的 `observe` 配置为每阶段 `max_tokens=32768`、非流式返回；本轮累计输出硬预算为 30000。第一次 Prepare 请求即无法在保留生产输出能力的同时预留其最坏输出。停止位置是 **`prepare.first_post` 之前**，不是 HTTP、模型或临床审核失败。接手续跑后的再次预检结论相同。[生产设置](../../mdt_v10_multi/__main__.py) · [输出额度](../../mdt_v10_multi/budget.py) · [机器回执](receipts/workflow_synthetic_20261203.json)

## 边界和配置

| 项目 | 实际值与状态 |
|---|---|
| 审计基线 / 直接父提交 | `76426788e88b57db0c6f2a72916a9807bf169b2f` / `8ebd11e9795b4e66b4bd885adb8982c928918f27`，VERIFIED |
| Provider / 模型 / reasoning | Boyue / `deepseek-v4.1-flash` / `low`，按实际 CLI 重建，配置检查通过；联网可用性 UNKNOWN |
| 请求限时 / 返回方式 | 480 秒 / `stream=false` |
| 生产输出额度 | Prepare、六科、Chair、Auditor、delta、revision、re-review 均为 32768 |
| 本轮硬预算 | 30 逻辑请求、40 物理 POST、120000 输入、30000 输出 tokens |
| 本轮真实调用 / 实报 usage | 0 逻辑、0 POST；usage=`null`，不能写成 Provider 实报 0 tokens |
| 外部临床网络 | 禁止；外部工具配置为空；离线进程同时禁止外部 DNS 和 socket |
| 临床有效性 / 医生验收 | NOT RUN / NOT RUN |

预检只读取当前配置、合成输入、虚构目录和请求构造器，未调用 `complete` 或 `transport.send`。没有降低角色额度、切换模型或复用历史回答。`observe` 的常规首发额度主要用于观察告警，不能把它当作本次更小的硬预算执行器。输入估算采用 UTF-8 字节加开销，是预留量；它与 Provider tokenizer 的实报数不可互换。

## 离线完整流程已验证的部分

**VERIFIED（离线 Runtime 集成）。** 两条执行都从 `run_mdt → Run.execute` 入站，经生产 `StructuredLLM`、`StageBoyue`、HTTP 请求封装、动态 Schema、解析、绑定、恢复、持久化和发布门槛。只在 HTTPX 传输边界返回人为编写的虚构函数答复。没有手工拼接最终报告、修改返回 JSON 或跳过必需科室。[运行与逐边验收程序](../../scripts/v10_1_workflow_audit.py) · [模拟网关](../../mdt_v10_multi/tests/workflow_gateway.py)

| 执行部分 | 真实执行的工程组件 | 合成 / 模拟的部分 |
|---|---|---|
| 输入和来源 | 原文分段、P 偏移、读取摘要和本地目录加载 | 全新虚构病例与语料 |
| 模型调用 | 生产 Prompt、Schema、强制函数名、预算、HTTP 封装、响应解析 | `workflow.invalid` 上的 HTTPX MockTransport；没有真实 LLM 推理 |
| 工具 | Prepare 选择任务分支后，真实本地搜索、参数、读取、缓存和取证路由 | 只访问虚构语料；PubMed、OncoKB、openFDA 没有联网 |
| 决策链 | 六科调度、RX 对账、Chair、delta、Revision、Auditor、重审和门禁 | 临床观点和审阅发现由固定夹具返回 |
| 成果 | JSON/Markdown、科研稿、选稿/审核/台账哈希、时间轨迹 | 医学支持程度和真实模型注意力不由该试验验证 |

合成病例 [patient.txt](../../mdt_v10_multi/tests/fixtures/workflow/patient.txt) 标记为 `SYNTHETIC_MDT_CASE_001`，SHA-256 为 `4d71c1a3762936731c2944c95fee028b6ebbc0a10f1ff540a96eeec5894d61d5`。八段原文含虚构肺部原发、原发标本 Q7、颅内未取材、既往照射缺靶区图、两处不同性质的影像变化、右手症状与手功能偏好、胸部和颅内不同随访、Cloudsail 的服用/暂停冲突及新增 Paperfold。2031 年日期专供时序软件测试，所有药名和证据均为道具。

| 分支 | 实际调用顺序 | 模拟逻辑请求 / POST | 本地工具 | 逐字段交接 | 默认结果 |
|---|---|---:|---:|---:|---|
| normal | Prepare → Imaging → Primary Oncology → Molecular Pathology → Neurosurgery → Radiation → Oncology Pharmacy → Chair → Auditor → Revision → Re-review | 11 / 11 | 10 | 81 | `complete`，本次修稿和重审配对 |
| delta | 同上，Chair 后插入 Pharmacy delta | 12 / 12 | 10 | 95 | `restricted`，科研稿留 A2，默认仅保留不需药学核对的 A1，隐藏综合时序 |

两条运行都使用生产 32768 输出设置。模拟 usage 分别为输入 47104 / 51199、输出 1170 / 1265；这些是网关按字节构造的测试值，**不是 Boyue 用量**。逐请求输入预留估算总和为 187926 / 204675，输出上限总和为 360448 / 393216；这些也不是实际消耗，不能据此声称在线必然消耗同样数量。

## 逐阶段可观察性和闭合条件

`trace.json` 的每个模型阶段包含 stage/role、logical request、attempt、gateway request、Prompt/Schema/完整 POST 指纹、输入投影/解析输出/规范产物哈希、输出上限、模拟 usage、finish_reason、验证和引用绑定状态、恢复类型、下游每个消费者的投影哈希。`events` 合并初始化、本地工具、逻辑请求、物理请求、产物写入和最终门禁并按时间排序。原始请求与参数另存 `request_*.json`、`provider_outputs.json` 和 `synthetic_wire_payloads.json`。两份 trace 的阶段表、逐边哈希和时间事件均收在 [公开合成回执](receipts/workflow_synthetic_20261203.json)；完整本机原件索引在其中 `local_artifacts`。

验收程序从消费者实收 POST 反解 S/RX/行动/F/target_id，逐字段比较生产者落盘对象，不以“哈希存在”或“JSON 合法”代替交接验证。篡改 prior 陈述、原稿行动依赖、原审问题、RX、E 元数据/可见集、病灶 S 或默认行动集合均会使验收失败。[验收反例](../../mdt_v10_multi/tests/test_workflow_trace.py)

| 要求 | 本轮状态 |
|---|---|
| 六科、药学、Chair、独审确实经实际 Orchestrator 执行 | VERIFIED（两条离线执行）；真实 Provider NOT RUN |
| 本次来源域、药物事件、唯一行动 ID、有效时序 | VERIFIED（固定夹具及故障反例） |
| 未改字段保留、F 关闭、修稿与重审指纹、报告选稿 | VERIFIED（离线） |
| 缺科/药学/Chair/独审/修订失败与跨运行隔离 | VERIFIED（离线注入），详见 [失败审计](WORKFLOW_FAILURE_AUDIT.md) |
| 输出截断、坏函数、坏 JSON、二次截断、失败补丁回退 | VERIFIED（离线注入）；真实截断恢复 NOT RUN |
| 默认发布门槛未绕过 | VERIFIED（已测路径）；`complete` 始终不等于临床批准 |
| 真实 Boyue 完整链路 | **NOT RUN；FULL_SYNTHETIC_E2E_BLOCKED** |

## 复现与下一步

依赖按 `mdt_v10_multi/requirements-dev.txt` 安装。离线排演命令：

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m scripts.v10_1_workflow_audit --out /tmp/ttbm-workflow-new
```

输出目录必须不存在。该程序自身只构造本地 HTTP 模拟，明确不包含真实 Provider 执行入口。本机验证另用禁止 DNS/socket 的 wrapper 运行，并保存其副本与命令。生产配置、真实 usage 和本轮硬预算协调后，还需实现/复核跨所有阶段及重试的本轮硬额度守卫，再执行真实合成 E2E。当前不能宣称已经满足正式病例复验所要求的完整工程准入条件。
