# V10.1 MDT 工作流闭环结果

以 `11e3934a014c4c087dc686963378afe8488de6ff` 为开发基线。真实实验仅使用 `SYNTHETIC_MDT_CASE_001` 和已冻结的同一合成病例回执。Provider 发现接口确认了 `deepseek-v4.1-flash`，在线生成统一使用该模型。本轮禁止自动传输重发，临床检索使用随仓库提供的合成证据材料。

| 里程碑 | 状态 | 可复核结果 |
|---|---|---|
| M1 上游交接 | VERIFIED | 复现 S049/P0005 的继承拒收。来源科验收发现两条退化，离线隔离保留其他有效条目。放疗科一次真实定点修复被接纳，随后通过合格交接验证。 |
| M2 Chair Canonical | VERIFIED | 固定候选 R2 装配通过，保留 10 项行动和 4 项处置。另有真实合格交接生成的 8 项行动、4 项处置及 5 项未决问题，有限再生成后完成 Provisional 规范装配。 |
| M3 Pharmacy | VERIFIED | 合格交接完成初始核对以及真实增量核对。8 个行动中 5 项带条件、1 项已核对、2 项仍未核对。条件、资料缺失及风险均送入 Auditor。 |
| M4 Evidence Auditor | IMPLEMENTED BUT NOT FULLY VERIFIED | 独立 Reviewer 在实际 Provider 执行并成功配对原稿，产出 6 项重大、1 项轻微问题。真实定点修订请求用尽生成上限，Re-review 未派发，修订闭环未完成。 |
| M5 完整 E2E | VERIFIED 到达终态；闭环未完成 | 从原始合成资料发出 Prepare、六个专科及 Chair 请求，Auditor 请求送出后失去响应，报告按 `incomplete/provisional` 收束。独立的分段审核取得真实结果，仍有历史资料缺口和重大问题，`decision=null`。 |
| M6 临床复核 | REQUIRES CLINICAL REVIEW | 候选稿、药学条件、来源适用性、修复后的时间关系及临床取舍需医生独立评价。 |

原始模型应答、可消费交接和 Chair 投影分别保存。绑定使用同一批可见来源身份和已验收规范对象。Canonical 装配不能从原始意见重新继承已隔离的 finding。模型接口解除已分类叙述和少数临床标签上的通用字符下限，结构、枚举、来源与本地语义验收仍执行。局部定点修复若在派发前因预算被拒，重新验收首答并仅保留安全可分离的独立项。中心内容、来源和依赖缺损继续阻断接纳。

真实同稿审核配对的候选 SHA-256 为 `78ab23eaa56b0a0b35f2f62abe36b4dbf2c7cbc2c1092f6e808ae4e54ca2231a`。审阅指出整体判断及新行动缺来源锚点、综合段漏计药学参与、两项拟议操作缺必要药学前提，以及 13 条时间线均缺结构化日期与部分重复。药学条件的适用性及部分审核判断仍需临床复核。Revision 原始回执的 `finish_reason=length`，8,192 个完成 tokens，其中实报 4,492 个推理 tokens、3,699 个文本 tokens。工具参数截断在未闭合的 JSON 字符串内。稿件未被改写，选中的仍是上述原稿和同稿 Auditor 审阅。

在单独合格审核之后，仍可在离线环境核对修订字段作用域、新稿配对和门控反例。当时保守剩余 188,438 tokens。九个必需阶段采用已观测 18,855 审核上下文和 8,192 输出上限，零恢复的 preflight 已需 243,423 tokens。缩到可预留的 12,700 上下文会挡住已观测的审核请求，也没有恢复预留。另用一个请求复验肿瘤内科的必需来源，明确 episode 和内嵌观察绑定的提示仍未解决漏绑。下一次应在预留重审容量的独立实验中，一次只处理经过归类的同一修订范围，将 Revision 输出容量与 E2E 其他阶段分开验证，保留实际配对及审核标准。完整 E2E 的另一项具体前置任务是使肿瘤内科在该用例中稳定提交带来源的治疗 episode。

本轮结算 27 次物理 POST，零传输重发。Provider 实报 349,993 tokens，另为一次结果未知的 Auditor 请求保留 69,355 tokens。保守结算 419,348 tokens，剩余 180,652 tokens 和 13 次 POST。

全量回归 V10.1 为 664 项，V10.0 为 82 项。V10.1 的 4 条已知 Pydantic 序列化警告均来自 Chair 故障注入测试。R1/R2 已在最终规则下离线再次运行。

## 交付索引

- [上游隔离、绑定与 R0–R2](SPECIALIST_HANDOFF_AND_BINDING_FIX.md)
- [实际接口与定点修复](WIRE_SCHEMA_AND_RECOVERY_VALIDATION.md)
- [真实组件与 E2E 逐次回执](REAL_COMPONENT_AND_E2E_RESULTS.md)
- [独立复核](INDEPENDENT_REVIEW.md)

讨论包包含带真实审阅的合成研究稿、初始 E2E 研究稿、原始调用材料、结算和预留、离线回执、回归日志、完整 diff、Git Commit 和 SHA-256 文件清单。本地发布状态以各自运行的 `report.json` 为准。
