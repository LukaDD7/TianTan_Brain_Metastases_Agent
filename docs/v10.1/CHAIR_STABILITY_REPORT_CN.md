# V10.1 Chair 稳定性、Readiness 与模型对照：中文综合报告

## 执行摘要

基线为 `13dce92c441a9bd8a21a9b37248077bbaad2c543`。本轮完成 Chair Model-facing/Provider/Runtime 契约审计、局部恢复、输入重组、确定性 Readiness Gate、真实 Boyue 组件实验和多角色独立审查。**没有启动第三次完整 MDT E2E，没有删除角色或绕过独审，没有降低 32,768 输出上限。**

最终不能宣告 `CHAIR_COMPONENT_PASS`：旧接口 Flash 两次均未被 Runtime 接纳；新接口 Flash 只有一次真实调用，候选结构被接纳但行动文本退化，整体调用又触发预算校准保护；精确 `deepseek-v4.1-pro` 未在 `/models` 中列出，Pro 两臂均 NOT_RUN。工程闭环和临床有效性均未由此证明。

## 根本问题与证据

1. **历史 Chair 截断主要是生成退化，不是字段自然写满。** Run 1/2 首答都达到 32,768 且停在首个长重复 `current_status.statement`。Run 2 的 24 字符 shingle 重复率为 0.954627。模型、Prompt、Schema、上下文和网关各自贡献仍为 UNKNOWN，不能把相关性写成单一因果。
2. **历史第二次恢复不是 HTTP 失败。** Run 2 第二答有完整 Function Call，但 actions 为空且无有效 no-action reason；Runtime 拒收正确。HTTP 200、JSON 可解析、Schema 合规和临床/Runtime 接纳是不同层级。
3. **接口存在“Schema 合法但 Runtime 必拒”。** 旧 current_status 来源约束、E-only 专科意见采纳域、reference-only TreatmentEpisode 修复路径均有可执行反例。
4. **局部错误影响范围过大。** 一个空 episode 原来可越过 wire Pydantic 入口、直到规范复验才使整份肿瘤科稿失败；历史 timeline adoption 的日期补丁也曾合并回错误对象形态。
5. **Readiness 曾有组合绕过。** 授权 NA 的提前 continue 跳过 partial/isolated 检查；直接 Final Chair 和 finalize 的内部默认值也需要失败关闭。
6. **实验评价器本身会误报。** NOT_RUN 被计为执行、函数/Schema 失败仍可能通过、旧 action 引用漏计、A2 因 `tool_calls` 而非 `length` 被漏掉重复循环。上述问题均已修复并重分析，不回改 Provider 原件。

## 关键架构变更

### Chair 契约

- `current_status` 至少一项；新综合状态必须有 P。S adoption 只提供本次可见、类型匹配且带 P 的状态条目；E-only 意见仍可供 disposition，程序不补造患者来源。
- `actions` 与 `no_action_reason` 显式必填；合法空数组、null、缺失和空白被区分。Runtime 执行行动/无行动理由互斥与决策内容检查。
- sequence 每步至少一个 action ref；行动语义键由模型给出，正式 ID、引用绑定和对象装配由 Runtime 完成。
- current_status/timeline adoption 由 Runtime 从同一来源快照恢复规范对象，再完整复验。模型不重复抄写上游全文或内部路径。
- 无效 action refs、重复 adoption、缺失决策内容可定点修复。reference-only episode 以该条目为最小修复单位，有效 assessment 和其他原答保留。
- 只有需要日期修复的 timeline adoption 才在修复视图中水合，避免重复 adoption 补丁与完整字段混存。

语义收益是减少重复生成和非法引用；工程代价是请求内动态枚举、adoption 绑定和定点合并必须保持同一快照。没有新增 LLM、预算 Agent 或中间临床角色。

### Chair 输入

输入统一为患者 P/E、专科交接、药学交接、`missing_opinions` 和 `synthesis_mode`。可精确恢复的药学 checks 与 medication reports 用引用替代重复正文，修订仍保留完整 checks。

Run 2 快照中，可见 JSON 23,098 → 22,083 UTF-8 bytes，重复字符串实例 152 → 140；P/E、专科意见和药学对象完整性通过对照。但真实输入 tokens 9,925 → 10,286，未降低。该压缩幅度有限，不能据此宣称认知负担下降。

### Readiness 与发布

Final 需要六科合格完整交接或明确授权 NA，药学实际目标逐一有 check。partial、isolated、missing、duplicate、inconsistent 和未授权 NA 均阻断 Final。Provisional 保留缺席和不确定性，默认 `decision=null`；Final-only 在门禁失败时不调用 Chair/Auditor。

直接 Final 调用缺少通过 readiness 会在 dispatch 前拒绝；finalize 缺少 readiness 或 Prepare 记录同样失败关闭。Auditor 未完成不形成零问题审核，最终稿仍需同 run、同 draft、同次成功审核配对。

详见 [Readiness Matrix](CHAIR_READINESS_MATRIX.md)。

## 真实 Provider 对照结论

| 问题 | 结论 |
|---|---|
| Flash 能否完成旧接口固定任务？ | 两次 Function/Schema 通过，但 Runtime 均因结构化 P/E 缺失拒绝；A2 另有重复循环。**未完成。** |
| 新接口 Flash 能否完成？ | B1 候选结构/引用被接纳，但 `action="调"`、`rationale="左"`，语义退化；整体因预算校准保护失败，B2 NOT_RUN。**稳定性未证明。** |
| Pro 能否完成、是否减少重复？ | 精确 ID 未列出，0 POST。**NOT_RUN / UNKNOWN。** |
| 接口修复是否有效？ | 具体 Schema/Validator/局部恢复缺陷 **VERIFIED（离线）**；B1 仅提供一次候选 Runtime 接纳，不能证明真实稳定性或因果效应。 |
| 是否支持 Pro 成为默认？ | **不支持；证据不足。** |

实际共 3 逻辑请求、3 POST；输入 30,136、输出 13,263 tokens，其中 reasoning 7,125、text 6,135；模型请求累计 107.491 秒。三次 HTTP 200、usage 完整、模型自报 ID 匹配，无重试、无自动恢复、无 uncertain usage。价格与成本 UNKNOWN。

B1 输入估计 10,208，实报 10,286，差 78，触发校准保护。保守停止而非补采样是本轮的有意决定。未来实验输入预留改为 UTF-8 bytes + 2,048；该实验脚本调整未在线复验，也不是 Provider token 上限的数学保证。

完整请求、Schema、回复、usage、重复指标和修正汇总见 [Chair Model Comparison](CHAIR_MODEL_COMPARISON.md) 与 [Model Compatibility](MODEL_COMPATIBILITY.md)。

## 本轮修复的真实代码问题

- **VERIFIED（离线）**：Chair 显式决策字段、P 来源、S adoption、行动/时序绑定、动态 wire Schema 对齐。
- **VERIFIED（离线）**：E-only 采纳误供、episode 整稿失败、历史日期补丁、重复 adoption 修复回归。
- **VERIFIED（离线）**：授权 NA 的 partial/isolated 绕过、直接 Final/finalize 默认 fail-open。
- **VERIFIED（离线重分析）**：NOT_RUN 计数、函数/Schema 通过假阳性、旧引用指标、null/错类型评价崩溃、A2 重复漏报。
- **IMPLEMENTED BUT NOT FULLY VERIFIED**：上述生产契约与 Readiness 的最新组合尚未跑真实完整工作流；未来实验输入预留调整也未在线复验。
- **NOT_RUN**：Pro 两臂、B2、完整六科到独审的新版本 E2E、真实病例。

独立审查者直接查看代码、构造反例并复跑；原始发现、主 Agent 修复和关闭意见保存在 `receipts/INDEPENDENT_REVIEW_CHAIR_STABILITY.md`。最终关闭复核为 **P0/P1/P2 = 0（限已审查离线范围）**；最终全量 V10.0/V10.1 回归为 **461 passed in 72.14s**，回执见 `receipts/chair_stability_full_regression_20261203.txt`。测试通过不能替代真实 Provider 或临床验证。

## 尚未解决与下一轮准入

1. Flash 的新接口尚缺两次干净、语义完整的真实调用；B1 证明“非空白”不等于有意义，但不应由程序擅自设置临床字数门槛。
2. Pro 精确 ID、价格和模型能力 UNKNOWN；不得用 `deepseek-v4-pro` 冒充。
3. 新版本 Chair、药学增量、Auditor、修订/重审和发布链没有真实全流程复验。
4. 原组件实验只保存聚合源码指纹，不能恢复精确逐文件版本；最终提交与原始回执分别追踪，不伪造历史快照。
5. 合成内容一致性和所有临床判断均 **REQUIRES CLINICAL REVIEW**；真实医生验收 NOT_RUN。

下一轮应先在新授权下完成修正后接口的受控组件复验；只有固定输入至少两次真实调用均通过工程验收，才标记 `CHAIR_COMPONENT_PASS`。随后才可建议同一合成 fixture 的完整 E2E。真实病例正式复验目前 **NOT RUN，工程准入条件未满足**。

## 交付状态

- Chair Contract Audit：**VERIFIED（离线）**。
- Readiness Gate：**VERIFIED（离线）；真实组合 NOT_RUN**。
- Flash/Pro 2×2：**部分执行；Pro NOT_RUN；整体未通过**。
- 完整 MDT E2E：**NOT_RUN（本轮有意禁止）**。
- 临床有效性：**REQUIRES CLINICAL REVIEW**。
- Git commit、讨论包路径与 SHA-256 以最终回复和交付目录 manifest 为准。
