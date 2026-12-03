# V10.1 Provider 合成验证与验收记录

2026-12-03。真实 Boyue 网关收到并返回 **8/8 个 HTTP 200**。其中 **6/8** 完成指定函数调用并提供可解析的 JSON 对象，**5/8** 通过实测当时的组件 Runtime 校验，**4/8** 命中预先指定的引用绑定条件。两个长度截断和一个缺来源的专科答复都未获组件接纳。全部测试使用虚构材料。

| 验收层次 | 状态 | 分母及证据 |
|---|---|---|
| Offline Fault Injection | **VERIFIED** | 52 项传输与调度测试、10 项探针驱动测试全部通过。强制拦截真实 DNS 和互联网 socket，错误由 HTTPX MockTransport、异常流或写前落盘故障产生。 |
| Local Schema Validation | **VERIFIED** | 新增 29 项字段清单、动态 Schema、跨请求及下游交接测试全部通过。实际拦截 12 阶段的 Provider 请求检查其参数与提示。 |
| Real Provider Smoke Test | **IMPLEMENTED BUT NOT FULLY VERIFIED** | 8 个真实 POST，重发 0。8 套参数获网关接收；功能接纳和绑定见逐项表。末次代码复核后在线重验 **NOT RUN**，额度已用完。 |
| Full Clinical Workflow | **NOT RUN** | 本轮真实病例 0、在线临床工具请求 0、医生验收 0。离线模拟调度单列于故障注入。 |

## 真实网关实测

入口使用项目配置的 StageBoyue、StructuredLLM 和当前请求的 RequestContract/FieldCorrections。固定标识 `SYNTHETIC_TEST_ONLY`、Synthetic Patient A、丁香色印刷圆点、虚构病理色卡、虚构药物纸片 Lumenmint、虚构专科意见、虚构色卡证据和来源构成本地夹具。各探针独立构造初始状态，输入不来自其他探针的模型输出。修复探针在本机预置一个错误 RX，然后仅为指定补丁发出一次真实请求。修订和重审使用明确构造的虚构原稿、意见与 finding。未执行任何外部临床取证。

网关主机为 `apicz.boyuerichdata.com`，模型为 `deepseek-v4.1-flash`，推理档为 low。使用 HTTPS、HTTP/1.1、强制工具名，以及正好 512 tokens 的单次输出上限。每个探针有完整 HTTP 响应、网关 x-request-id、completion ID、逐次耗时与 usage。实际发送 8 次，逻辑调用 8 次，传输重试 0 次。[合成入口](../../scripts/v10_1_synthetic_provider_smoke.py) · [原始脱敏回执](receipts/transport_synthetic_20261203.json)

| 组件 | HTTP / Schema 接收 | 指定函数完成 | JSON 对象 | 当时 Runtime 校验 | 指定绑定 | finish_reason | 输入 / 输出 / 推理 tokens | 逻辑耗时 ms | 重试 |
|---|---|---|---|---|---|---|---:|---:|---:|
| Imaging 基础首答 | 200 / 是 | 是 | 是 | 否 | 否 | tool_calls | 2,567 / 209 / 97 | 2,659.97 | 0 |
| Oncology Pharmacy 动态 RX | 200 / 是 | 否 | 否 | 否 | 否 | length | 2,969 / 512 / 512 | 4,737.72 | 0 |
| Chair Action / Sequence | 200 / 是 | 否 | 否 | 否 | 否 | length | 2,920 / 512 / 512 | 7,358.89 | 0 |
| Revision target_id / action_key | 200 / 是 | 是 | 是 | 是 | 是 | tool_calls | 4,929 / 272 / 48 | 3,645.75 | 0 |
| Evidence Auditor | 200 / 是 | 是 | 是 | 是 | 是 | tool_calls | 1,251 / 231 / 71 | 2,253.63 | 0 |
| 药学单字段修复 | 200 / 是 | 是 | 是 | 是 | 是 | tool_calls | 745 / 69 / 6 | 1,455.86 | 0 |
| Prepare 工具判别联合 | 200 / 是 | 是 | 是 | 是 | 否 | tool_calls | 2,911 / 386 / 281 | 3,426.61 | 0 |
| Re-review 原 finding | 200 / 是 | 是 | 是 | 是 | 是 | tool_calls | 1,619 / 161 / 80 | 1,705.86 | 0 |

输入合计 **19,911**，输出 **2,352**，输入加输出 **22,263**。网关另外报告 reasoning_tokens **1,607** 和 text_tokens **739**，子项按原值保留。8 项逻辑耗时之和 **27,244.29 ms**。服务商未给出可核实的金额，实际费用 **UNKNOWN**。

| 观察结果 | 能支持的结论 |
|---|---|
| 专科已调用函数但未接纳 | 本地校验回执指出一条 assessment 缺少所需的 P 或 E。函数调用成功与患者、证据来源绑定须分开计数。 |
| 药学、主席在 512 截断 | 两个响应都记录了 length，均未取得可解析的参数对象，参数字符数为 0。不能据此判断更大输出预算时的结果。相同预算下是否稳定截断也未知。 |
| 修订、独审、修复、重审命中绑定 | 原修订定位原行动索引 0、F001 和 read_lilac → A1。独审 finding 绑定 actions/0 与 P0001。局部修复替换一个 RX、保留非目标评估和患者引用并完整复验。重审将 F001 绑定原 finding 索引 0。 |
| 判别联合通过接纳、未命中指定绑定 | 当时的联合条件同时核对 guideline、虚构 corpus 与 P0001。旧记录没有单独落盘该次原始 arguments，不能追溯是哪一项未命中。 |
| 8 个 Schema 均获 200 | 证明网关接收这 8 个具体请求。每个 keyword 在网关是否严格执行为 **UNKNOWN**；本地 JSON Schema、Pydantic 和跨对象校验继续执行。 |

实测时的 Runtime 源码指纹为 `68423a819e8eb30c32228b45d2911c3ac30a23399ff84da9379241f9b0ed3964`，最终本地验收指纹为 `f8c195bbea2eef83fc180a385f6b571514f73146584a36975d44e4713a5fa64c`。指纹按现有 Runtime 源码、提示和指南清单计算。原始回执 SHA-256 为 `1364849f8c5e3e0ce528784979bb92c5725fe7f24a39bd77525368a0cec9e14b`。

线上运行早于最后的独立复核。当时的组件断言未逐项执行生产药学适用性、主席修订与独审附加校验，也未比较整个原 sequence。真实绑定成功的 4 项沿用当时的定义。最终探针复用生产校验，直接核对模型提交及原 sequence，并在科研目录保存每个探针的请求、返回参数与接纳记录。这些加强项只经离线反例复验。原 8 次的公开回执和本地 execution 无法补出当时未保存的原始参数，因此没有追记为更严格口径的线上成功。

## Local Schema Validation

41 个规范类型有明确输出字段映射，45 个类型有交接字段映射。顶层权限按 12 个阶段声明。P、E、S、RX、F 和修订原目标来自同一份可见来源快照；正式行动 ID、运行身份与持久路径由适配器绑定。校验覆盖字段删除/改名、新增未绑定必填字段、内部可选字段、命名类型别名、嵌套容器、序列化别名以及首答与补丁的映射。内部字段既不能扩大下游证据集合，也不能以本地默认值触发模型修订。[字段清单](../../mdt_v10_multi/fields.py) · [请求契约](../../mdt_v10_multi/contract.py) · [漂移测试](../../mdt_v10_multi/tests/test_schema_drift.py)

| 角色/阶段 | 本地生产参数、可见提示与来源检查 | 在线范围 |
|---|---|---|
| Prepare | 按 provider 选择适用参数，oneOf/discriminator、角色 Literal、P、corpus、空集合 | 判别联合 1 次 |
| Imaging | applicability、影像专属嵌套对象、可空日期、P/E | 首答 1 次 |
| Primary Oncology | 原发肿瘤专属字段、治疗与用药条目、P/E | **NOT RUN** |
| Molecular Pathology | 分子结果嵌套字段、P/E | **NOT RUN** |
| Neurosurgery | 术式、条件、来源及上游意见的可见证据范围 | **NOT RUN** |
| Radiation | 既往照射、计划、带来源的参数 | **NOT RUN** |
| Oncology Pharmacy | RX 目标、实际用药、检查及空域，正向绑定仅限实际提交 | 药学首答 1 次 |
| Pharmacy delta | 必填 checks 数组、单 RX 域、空域与补丁域 | 真实 FieldCorrections 1 次，常规 delta 首答 **NOT RUN** |
| Chair | 行动与时序链接、临时 action_key、专科 S、规范及默认字段映射 | 首答 1 次 |
| Revise | 可空 target_id、原行动/key、带 F 的局部编辑、跨对象依赖与合并 | 修订 1 次 |
| Evidence Auditor | 稿件/专科目标、独审 finding、P/E、可确认行动 | 初审 1 次 |
| Re-review | 本次审阅目标及 F 到原 finding 的映射，稿件和审阅配对 | 重审 1 次 |

Draft 2020-12 检查了实际工具参数，包括 enum、单一 Literal/const、Optional/Nullable 的 anyOf、discriminated union、嵌套对象、数组、required 和 additionalProperties。空引用域允许空列表；需要一个真实引用的标量没有合法取值。测试还用相同显示名 RX001 构造两份不同快照，跨快照补丁拒收，正确补丁仅改允许字段。具体生产 payload 与纯本地校验可以逐项对照，四个未发送真实首答的专科不外推线上结果。

## Offline Fault Injection

使用对外 socket 拦截器和虚构 HTTPX 网关。网关保留生产 adapter、stream、异常包装和状态落盘。部分 trace 或写前故障通过定点注入控制。下游取证次数以本地调用探针核对。[传输与调度测试](../../mdt_v10_multi/tests/test_transport.py) · [合成驱动测试](../../mdt_v10_multi/tests/test_synthetic_provider_smoke.py)

| 用户场景 | 关键断言 |
|---|---|
| 1. ConnectError 后成功 | 两个 POST 同体同身份；一次接纳；计入两次调用。 |
| 2. ConnectTimeout 后成功 | connect_timeout、有界退避、独立尝试号。 |
| 3. ReadTimeout 后成功 | 前次 outcome_unknown，后次 duplicate_possible，最终有一份答案。 |
| 4. RemoteProtocolError 后成功 | 保留 cause 类型，响应处理未知，未靠历史候选补齐。 |
| 5. 429 + Retry-After | 按服务器时间与抖动退避中的较大者等待；日期若超过期限直接结束。 |
| 6. HTTP 500 后成功 | 发送两次，第一次远端结果未知，第二次接纳；502/503/504/408 同测。 |
| 7. HTTP 401 | 一次发送，零候选、无 usage，以失败结束。403、422、重定向、501 另测。 |
| 8. TLS 证书错误 | 保留 cause 和 errno，一次发送。永久 DNS、代理与权限错误也直接终止。 |
| 9. 连续连接失败 | 独立预算为 0/1 时分别只发 1/2 次。默认单请求最多发 3 次。全局调用、输入、输出或时间预留可更早停止。 |
| 10. 写完请求后读中断 | 模拟已收 200 头与半个响应体，完整响应及 usage 均为假，最终 OUTCOME_UNKNOWN。 |
| 11. finish_reason=length | 收到的答复进入结构重生成。物理重发和新逻辑请求分别计数。 |
| 12. 非法 JSON | 取得回执但无法定位可修字段，走完整结构重生成。 |
| 13. 可定位的 Schema 错误 | 仅请求相关字段补丁，重新完整校验，保留原评估正文。 |
| 14. 传输恢复后接纳 | 传输有两个尝试，候选和完整 Provider 回执各一个。 |
| 15. 下游工具 | 在专科、主席、独审的派发点注入故障，逐项核对取证任务的顺序与次数。 |
| 16. 结构恢复次数 | 单纯传输恢复的 field_repair/regenerate 均为 0；复合故障独立计数。 |
| 17. 身份与指纹 | 请求体、工具名、逻辑 ID 和指纹一致，各发送的 attempt_id 不同。 |
| 18. 旧候选与并发隔离 | 共享初始适配器的两个 Run 收到不同答案或一成一败。无回复者没有前次候选、参数或跨运行错误正文。 |
| 19. 审核失败 | 已有主席稿进入科研路径，审阅 findings 为 null；默认发表无综合决策。主席失败时无独审 POST。 |
| 20. 尝试可追溯 | 执行台账与内存尝试逐项一致，区分网关/完成 ID、写前未发、退避中断、响应不完整与回执缺字段。 |

## 回归运行与验收口径

| 禁网运行 | 通过 / 总数 | 结果 |
|---|---:|---|
| 开工前精确基线 `8ebd11e` | 227 / 227 | **VERIFIED**，21.30 秒。 |
| 最终工作树，仅原 227 项 | 227 / 227 | **VERIFIED**，25.58 秒。V10.0 为 82 项，V10.1 为 145 项。 |
| 最终工作树，两套件全量 | 318 / 318 | **VERIFIED**，40.47 秒。0 failed、0 skipped。V10.0 为 82 项，V10.1 为 236 项。 |
| 其中新增 | 91 / 91 | **VERIFIED**，52 项传输、29 项漂移、10 项探针；均已计入 318。 |

测试使用项目科研 Python 3.11.15 和本机缓存的 jsonschema 4.25.0。pytest 入口为 `python -m pytest -q mdt_v10/tests mdt_v10_multi/tests`。本次执行额外通过 Python audit hook 禁止 DNS、IPv4/IPv6 connect/sendto。独立复核者在同样的禁网边界复验新增用例并挑战下游安全出口。[故障归因、重试政策与独立审查记录](TRANSPORT_RELIABILITY_REPORT.md)

**UNKNOWN** 的事项包括三次历史故障的断开方、网关后的处理及计费、供应商幂等语义，以及真实服务在故障后恢复的成功率。四个未在线触达的专科、最终代码的严格准入及完整临床工作流仍需独立取证。医生 REQ-01、REQ-02 的临床判断和验收继续由授权医生完成。[既有临床验收口径](../v9/requirements/20261102_clinical_actionability.md)
