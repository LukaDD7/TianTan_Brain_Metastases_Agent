# V10.1 Chair 输出故障交付

**VERIFIED** · 冻结历史的七份成功传输响应共出现 250 个单字符叙述，均在 Provider 原始参数中。235 个命中 `NonEmpty` 的 Wire 约束，15 个来自普通列表。历史语义校验直接拦截 237 个，漏掉 6 个操作名称和 7 个成分名。

**INFERRED** · 在同一合成病例和 Flash 设置下，单字符退化与强制工具路径和叙述约束的组合有关。原约束工具组两次共 21 个单字符，放宽后 165 个叙述值中为零。JSON Object 各组的完整字段也没有单字符，两次达到输出上限。**UNKNOWN** · 哪个关键字触发退化，效应发生在网关还是上游解码，以及不同病例或模型能否复现。

| 验收 | 结果 |
| --- | --- |
| 2×2 首答 | A 至 D 各两份，包含一份指纹一致的历史样本和七次独立新请求。八份整稿接纳为 0。B 两份已通过语义检查，后续关联字段配对失败。 |
| 最小生产修复 | 保留强制工具提交，收紧字段语义和来源检查，允许有行动时省略 `no_action_reason`，明确 Chair 治疗意图与药学身份核对的边界。 |
| 修复版真实 Flash 首答 | 83 个叙述值无单字符，语义通过，规范稿接纳 0/1。继承的放疗观察 `S049/P0005` 含重复循环，输出为 `incomplete`，无发布决策。 |
| 单次字段修复 | 冻结版生产修复单独计数，恢复接纳 0/1。原完整备选和依赖图保留，越界改写为 0。 |
| 回归与对抗复核 | V10.1 共 624 项、V10.0 共 82 项通过。独立定点复核最终版本 117 项通过。V10.1 历史适配测试报告 4 项 Pydantic 序列化警告。 |
| 请求预算 | 七次主对照、一次字段修复和一次生产确认实报合计 125,454 tokens。JSON 能力探针用量未知，计 2,643 预留。第二波准入保留 53,452 tokens。Pro 确认按最坏预留超出目标，标记 **NOT RUN**。 |
| 临床验证 | **REQUIRES CLINICAL REVIEW**。公开的工程指标覆盖文字与运行边界，正式稿仍需完整专科交接、来源核对和同稿独审。 |

所有在线请求仅使用授权合成病例。每个槽位独立发送并保留原始请求、响应与结算。交付留在本地 Git 和脱敏讨论包。讨论包包含文件校验清单、250 行字段对照、原始合成回执和测试记录，复算用冻结基线为 `7a12549d37fd93ca362abda3897588ed4f36c927`。

| 交付文档 | 内容 |
| --- | --- |
| [CHAIR_OUTPUT_FAILURE_ROOT_CAUSE.md](CHAIR_OUTPUT_FAILURE_ROOT_CAUSE.md) | 历史源码、逐字段关联与根因边界 |
| [CHAIR_OUTPUT_MODE_ABLATION.md](CHAIR_OUTPUT_MODE_ABLATION.md) | Function Calling 和 JSON Object 结果及预算 |
| [CHAIR_NONEMPTY_SCHEMA_ABLATION.md](CHAIR_NONEMPTY_SCHEMA_ABLATION.md) | 叙述字段对照和各组计数 |
| [CHAIR_MINIMAL_FIX_REPORT.md](CHAIR_MINIMAL_FIX_REPORT.md) | 生产修改、真实确认及剩余限制 |
| [CHAIR_RECOVERY_VALIDATION.md](CHAIR_RECOVERY_VALIDATION.md) | 首答、一次字段修复、合并稿与安全出口 |
| [INDEPENDENT_REVIEW.md](INDEPENDENT_REVIEW.md) | 独立反例、边界验证与未闭合问题 |

进一步定位 Provider 机制的最小对照分别只移除 `pattern` 或 `minLength`，保持强制工具路径与输入一致。另用无受损继承观察的合成交接测整稿接纳，单独记录临床审阅。采用新拟药名的标签核对仍需确认给药途径和来源绑定。
