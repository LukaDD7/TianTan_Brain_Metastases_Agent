# V10.1 Budget-aware Runtime

本文记录历史受控研究及可选管控模式。日常开发从 V10.1 CLI 直接运行。 [开发运行入口](README.md)

## 上一轮为什么在首个 POST 前停止

阻断来自 `scripts/v10_1_workflow_audit.py:23-57` 的离线审计脚本：外部 `LIMITS['output_tokens']=30000` 直接与生产 Prepare 的 32,768 比较，得到 `stop_before='prepare.first_post'`。这不是 Boyue 拒绝，也不是当时生产 `run_mdt` 已实施的全局预算守卫。

生产请求链为：

`Run.generate → CandidateRecovery / StructuredLLM.generate → GlobalBudget.before_request → StageBoyue.complete → transport.send → mdt_v10.http.request → HTTPS POST`

旧 `bounded` 在 `MultiConfig.bounded_defaults`、`check_time`、`input_limit`、`output_limit` 中实施项目历史限制：默认输出 12,000、上限 16,000，累计输出 128,000；这些不是已证实的 Boyue 服务限制。`observe` 主要记录超阈告警，保留 32,768 输出能力；旧审计脚本中的 30,000 又是另一套外部限制，不能混为一谈。

## 预算维度

当前实现分别记录：

- 单请求 `max_tokens`：governed 默认且本轮固定为 32,768。
- 全局输入预留：内存中的完整请求体 UTF-8 字节数加 512；历史 209 条可比请求中，该估计/实报之比 P50 3.739、P90 3.879、最大 4.014，属于保守会计估计而非 tokenizer。
- Provider 上下文准入：governed 的 `max_request_input_tokens=131,072`，另以 `UTF-8 字节数 / 4 + 1024` 作经验上下文估计；准入上限仍为 `min(max_request_input_tokens, context_window_tokens-output)`。实报超过上下文估计会停止后续 dispatch。历史独审实报输入已达 97,556，故不能沿用 48,000 作为所有生产的硬门。
- 运行累计输入、输出、总 tokens、逻辑请求和物理 POST。
- 共享恢复请求数：定点修复、完整重生成、传输重试和条件修订共用，不重复叠加互斥路径。
- 传输重试上限和每次独立 attempt 身份。
- wall-clock 与 downstream/finalization 时间余量。
- 价格：没有可信价格，始终 `UNKNOWN`，不估算虚构费用。

这些指标不可互相替代。输入估计不是 Provider 实报，逻辑请求数不等于物理 POST 数，输出上限也不是预期实际输出。

## Governed 配置与 Preflight

第一次固定合成运行使用：22 逻辑请求、30 物理 POST、725,000 输入、500,000 输出、1,225,000 总 tokens、3,600 秒和 6 个共享恢复请求。第一次实际结束后，第二次按第一次 estimated upper bound 扣除外层额度，配置为 22 逻辑请求、30 物理 POST、865,000 输入、690,000 输出、1,555,000 总 tokens、3,600 秒和 12 个共享恢复请求。第二次 Preflight 保守需求为 21 物理请求、860,000 输入、688,128 输出。两次包络均低于剩余外层授权；配置、源码指纹、输入 hash 和 Campaign allocation 写入 `run_manifest.json`。

首次模型请求前，`budget_preflight.json` 记录：

- 九个必需阶段和 `pharmacy_delta / revise / re_review` 条件阶段；
- 预期请求、输入、输出和耗时；
- 按各阶段实际上下文/输出能力计算的保守下游需求；
- 共享恢复池、全局限制、模型上下文与 32,768 输出配置；
- 不可行时的逐维 shortfall。

Preflight 不可行会在任何 Provider POST 前失败；不会自动删除专科、药学、主席或独审。

## Dispatch、Reservation 与 Settlement

每个逻辑请求先在 `GlobalBudget.before_request` 建立预留。每个物理 attempt 又在 `transport.send` 的写前持久化之后、实际 HTTP 写之前调用 `reserve_physical`：首次发送绑定原逻辑预留，重试创建独立预留。容量判断使用：

`已确认/不确定占用 + 活动请求 + 新请求 + 必需下游 + 剩余共享恢复池 ≤ 配置上限`

所有预留和结算由同一把运行级锁保护。响应后仅一次 `settle`：以 Provider usage 替换对应 attempt 的估计，未用输出预留随结算释放；传输失败重试不覆盖旧 attempt。重复逻辑结算直接报错。已释放行在结算入口排除；已确认未进入 `REQUEST_WRITING` 且 `outcome_unknown=false` 的 attempt 在结算时释放，其余已写、已发送或状态不明请求不释放。

第二次真实 Prepare 暴露了一个原实现缺陷：恢复请求在检查时被同时计入 `additional` 和完整的剩余恢复池，导致已有 8,578 输出后，下一次修复被误报缺少 6,706 输出额度。最终代码以 `consume_recovery=True` 从池中扣除本次预留，避免重复计算；逻辑恢复与物理重试都走这一边界。修复前后最小反例见 `receipts/recovery_reservation_before.json` 和 `recovery_reservation_after.json`。该修复只经过离线回归，**没有第三次真实工作流验证**。

最终 Reviewer 又确认旧 `LIMITS` 仍被用于必需下游输入预留，与 governed 实际 `input_limit()` 不一致。当前 `_downstream_need()` 与 Preflight 均改用同一上下文准入口径；50,000 输入 cap 的反例现在于首个 POST 前报告 shortfall，充足容量下已结算上游不再挤占大输入必需下游。governed 新默认包络相应调整为 1,500,000 输入和 1,700,000 总 tokens；这是当前代码的调度上限，不是本轮新增授权，也不改变上方两次历史运行实际配置。

定点复核还发现真实验收入口仍保留上述历史 cap。当前 `scripts/v10_1_real_synthetic_e2e.py::acceptance_config` 是未来调用的唯一配置来源，`main()` 与回归测试共同使用它：首次为 6 个恢复请求、1,200,000 输入、500,000 输出、1,700,000 总 tokens；受控第二次为 11 个恢复请求、1,420,000 输入、690,000 输出、2,100,000 总 tokens。两者均保留 131,072 请求输入和 32,768 输出能力，纯内存 Preflight 分别需要 1,172,736 / 1,412,736 输入，均 feasible。第二次仍须先扣除第一次最终上界并由 Campaign 拒绝超额；按已冻结第一次回执只剩 935 输入余量，未来更高的第一次消耗会使第二次失败关闭。此处是**配置级 VERIFIED**，没有改写给定历史 manifest，也没有启动第三次工作流。

Budget Trace 与 Execution Trace 共用 `logical_request_id / attempt_id`，逐事件保存角色、阶段、请求类型、请求前后上界、下游预留、输出上限、Provider usage、不确定性、结算和拒绝原因。模型 Schema 和 Prompt 不增加任何预算字段。

## Missing usage 与 outcome unknown

- 正常完整 usage：进入 confirmed，实际值替代预留。
- usage 缺失：confirmed 中不虚构数值；uncertain 和 estimated upper bound 保留该请求的输入估计及完整 `max_tokens`。
- ConnectError/TLS 等只有在传输阶段证明未进入请求写入、且 `outcome_unknown=false` 时才释放；ReadTimeout、RemoteProtocolError、响应丢失或进程中断保留 `outcome_unknown` 与保守占用。第二次冻结回执仍按旧逻辑把一次写前 TLS 失败保守列为 uncertain；最终代码修正该口径，但没有回改历史回执。
- 重试是新的物理请求、新的 attempt 和新的预留，可能重复执行/计费，标为 `duplicate_possible`。
- `execution.json` 同时提供 confirmed、uncertain、active reservations 和 estimated upper bound；成本为 `UNKNOWN`。

因此“全局硬预算”指 **本地 dispatch  Gate 和保守预留上界**。若 Provider 不遵守 `max_tokens` 或远端实际使用不可确认，无法证明远端计费的绝对数学上限；实现会记录 overrun、停止后续 dispatch，而不是宣称绝对远端保证。

## 条件路径与下游保障

必需下游逐阶段预留。药学增量、主席修订和重审从共享恢复池获得资源；最终 `can_reserve()` 对实际计划中的条件阶段只消耗一次恢复池，不再同时计入完整 downstream 与 recovery。条件未触发时池自然保留给必要恢复，不存在一个条件分支专属预留需要额外释放。每阶段原有最多两次逻辑生成限制仍保留，传输重试另计物理预算。

独审不可用、预算失败或审核/稿件指纹不匹配时，最终报告保持 `review_status='unavailable'` 或受限状态，不生成“无 findings”的临床否定意见，也不能默认发布。

## 请求与回复审计材料

每个 StageBoyue 逻辑请求在实际发送前写入 `roles/<stage>/provider_requests.json`，包含完整合成 POST body、逻辑身份和 SHA-256；认证头从不进入该对象。`provider_outputs.json` 保留 Provider envelope、原始函数参数、finish reason 和 usage。`request_*.json`、候选/修复记录、引用绑定、下游视图、Budget Trace 和执行台账共同支持逐请求回放。最终代码还在新 governed `run_manifest.json` 保存逐文件相对路径与 SHA-256；两次旧运行没有该清单，历史精确源码仍不可由聚合指纹反推。

## 兼容边界

`observe` 保留历史观察行为；`bounded` 保留旧输出和累计约束；`governed` 是本轮真实运行模式。V10.0 代码路径未被新 Campaign 类替代。`run_mdt` 与直接 `Run` 构造都校验 Provider：真实 V10.1 Boyue 流量必须经过 StageBoyue/transport；基础 BoyueProvider 或任意自定义网络 Provider 不能作为绕过入口。测试替身必须同时显式 `provider='fake'` 和 `test_only=True`。

`CampaignBudget` 的通用对象仍是进程内分配器，不提供跨进程持久锁。本轮脚本没有冒充持久 Campaign：第二次启动前读取第一次最终 estimated upper bound，并将其从本轮授权中扣除；两次均由明确命令分别启动。因此本轮两次受控运行有证据闭合，但通用多进程/崩溃后续分配仍是 **IMPLEMENTED BUT NOT FULLY VERIFIED** 的边界，不应据此自动启动更多运行。
