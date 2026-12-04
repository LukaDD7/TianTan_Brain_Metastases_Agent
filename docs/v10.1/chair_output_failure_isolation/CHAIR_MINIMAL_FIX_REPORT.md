# Chair 最小修复与生产确认

**VERIFIED** · 受控实验中，强制工具提交的原始 Schema 两次共出现 21 个单字符，叙述字段放宽组两次共提交 165 个叙述值且无单字符。JSON Object 在同一输出上限下有两次截断。生产保留强制 Function Calling，修改叙述字段的发送约束和说明。[受控对照](CHAIR_OUTPUT_MODE_ABLATION.md)

| 生产边界 | 修改和验证 |
| --- | --- |
| 发送 Schema | 从语义 Chair 叙述字段的 Wire Schema 隐去 `minLength=1` 和 `pattern=\S`，保留语义说明、行动与判断键、枚举、对象形状及额外属性限制。Pydantic 仍校验非空白，规范稿采用原校验。 |
| 语义及来源 | 依字段识别单字符、明显截断、占位符、字段名与重复循环。药名片段检查从本请求实际用药目标的 P 引用读取原文。完整短词 `活检`、`SRS`、`MRI`、`5-FU` 通过。采用上游退化名称时，问题定位到该行动的采纳键。 |
| 行动及专科关联 | Prompt 明确时序和分歧须成对表达。模型保留 `judgment_key`、`action_key` 和 `depends_on`。局部隔离仍按依赖闭包撤下相关行动。 |
| `no_action_reason` | 有行动可省略，空行动须提供实质理由。独立检查确认空行动又缺理由时仍拒收。 |
| Chair 与 Pharmacy | Chair 保留治疗意图、必要的操作名称和新拟成分名。药学收到拟议名称后核对实际用药、途径、制剂和安全。精确采纳独立行动时继承其原有药物信息与来源。仅依赖途径特定药品标签的新提议会保持 `unreviewed`，直到取得可绑定的途径和来源。 |
| 继承时间线 | 规范稿的继承来源损坏时记录具体路径并拒收，保留原始上游观察。该字段超出 Chair 修复范围。 |

[发送 Schema](../../../mdt_v10_multi/chair_schema.py) · [语义校验](../../../mdt_v10_multi/semantic.py) · [生产恢复](../../../mdt_v10_multi/recovery.py) · [独立复核](INDEPENDENT_REVIEW.md)

## 生产首答

**VERIFIED** · 使用冻结 B 临床上下文并逐字比对用户消息。经生产 `Run.chair` 发送一次 `deepseek-v4.1-flash`，temperature 0、low reasoning effort、最多 8,192 输出 tokens。返回 HTTP 200、`tool_calls`，工具 JSON 及 Wire Schema 通过。模型输出含 10 条行动、4 条处置和 5 条未决问题，83 个叙述值中单字符为 **0**。有行动时模型省略了 `no_action_reason`。生产语义检查返回 PASS，关联校验已通过并进入规范稿装配和校验。

| 项目 | 确认回执 |
| --- | --- |
| 输入 / 输出 / 推理 / 文本 tokens | 8,146 / 6,250 / 1,589 / 4,660 |
| 请求至本地验收结束 | 85.29 秒 |
| 规范稿接纳 | 0/1。继承的放疗观察 `S049/P0005` 在 `timeline/7/statement` 含重复循环，规范稿被拒。 |
| Readiness Gate | 缺少分子病理和神经外科合格意见。正式报告为 `incomplete`，发布决策受限。 |
| Pro 确认 | **NOT RUN**。Flash 结算后，Pro 的字节法最坏预留使累计额度达到 169,080，超过 160,000 的本轮消耗目标。 |

**VERIFIED** · 真实确认后，独立复核发现采纳上游行动时还可漏过 `procedure` 和 `name` 两个原样字段名。本地增加该检查和两个反例。用最终源码重新生成请求与原请求完全一致，离线复验同一条原始响应仍得到相同语义结论和 `timeline/7/statement` 拒收。原始 POST、响应、源码与请求指纹、预算及最终源码重放均留在本地 `confirmation/`。

**IMPLEMENTED BUT NOT FULLY VERIFIED** · 名称片段检查能拦截本轮明确退化情形。名称共享词干并涉及不同盐型或制剂时可能误拒完整名称。不同盐型、制剂的匹配仍需独立来源和药学确认。药学现有回执不能单独给新提议回填规范途径，依赖该途径的标签核对仍受限。**REQUIRES CLINICAL REVIEW** · 真实响应中的临床判断、药物选择及条件须另行审阅。**UNKNOWN** · `minLength` 和 `pattern` 各自如何影响 Provider 内部生成，以及跨病例复现率。
