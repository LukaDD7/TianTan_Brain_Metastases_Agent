# Wire Schema and recovery

**VERIFIED** · 在 `RequestContract` 的输出字段分类中标记作者负责的临床自然语言。模型 JSON Schema 去掉该类字符串的通用 `minLength=1` 和 `pattern=\\S`，保留 Pydantic 本地约束、内容验收、身份、枚举、必填结构、数组边界、来源值域、剂量和精确引文的约束。保留历史 Chair 对照接口。验收仍区分合法短词、占位、单字符与重复循环。

| 路径 | 实际 POST 接口测试覆盖 |
|---|---|
| Prepare | 病历观察；P 绑定、工具查询约束 |
| Imaging、Primary Oncology、Molecular Pathology | 影像表现、实际用药叙述、分子观察 |
| Neurosurgery、Radiation | 判断正文、行动理由 |
| Oncology Pharmacy、Pharmacy Delta | 核对正文及核对目标 |
| Chair | 整体判断及请求内行动与判断引用 |
| Evidence Auditor、Re-review | 发现描述、要求修改及稿件绑定 |
| Structured Recovery | 原请求快照、动态 FieldCorrections、范围外改动拒收 |
| Semantic Recovery | Chair 局部语义问题和交叉依赖 |
| Targeted Revision | 定点替代、撤回原因、未受影响字段保留 |

**VERIFIED** · 上轮历史回执的修复 Schema 带旧约束。本轮在动态构造的修复参数中验证了新呈现。结构化修复复用原请求和原字段类型，字段受限，补丁合并后再验收。修复提示对数组中的纯字符串问题可以准确标记待修位置。修订中的有行动时理由保持空值约定，撤回全部行动需要新的明确临床理由。

**INFERRED** · 将叙述的模型呈现与本地约束分离是从 Chair 对照得到的工程迁移。不同角色的输出机制和复现频率仍需独立样本。

## 真实放疗字段修复

**VERIFIED** · 回执 `20261204T164429_ad7bc75e9dd5` 使用 `deepseek-v4.1-flash`，一次物理请求，零重发。发送 Schema 指纹为 `326bed797e1baec7b119a11b4e65bb3ac17f26fb927e28d378817864316260bd`，实际请求指纹为 `491374a877c365f55143920138bd76d5351dbb888249c59dd8077ca676571ca3`，原始响应指纹为 `8983a9bb5f8b71678c59729a0034da946222f1e78d9918dea0e0cdb335bd80d0`。动态 Schema 只开放 `patient_findings/0/statement` 和 `specialty_details/prior_irradiation/0/statement`，移除这两处模型侧非空字符约束。原始内容失败，补丁合并后完整验收通过。用量为输入 6,345、完成 402，完成中 Provider 记推理 171、文本 230。修复结果单独计数，临床内容 `REQUIRES CLINICAL REVIEW`。

**VERIFIED** · 首次从原始合成病例启动实际运行暴露 Prepare 用药名称、Imaging 病灶位置与操作名称的单字符退化。这三类临床标签已加入模型侧字符串呈现，对应本地模型、短词控制和语义拒收仍生效。肿瘤内科两份真实答复均在治疗 episode 缺少必需来源。提示已明确 episode 及内嵌疗效观察各自绑定 P 参照。冻结原有上下文，用当前 Wire Schema 和提示执行一次真实复验，仍有一个 episode 缺 P，完成原因是 `tool_calls`，额度未用完。来源资格仍拒收。提示明确化不足以解决本例漏绑，普通叙述呈现对该问题的独立影响为 `UNKNOWN`。

**VERIFIED** · 同稿 Auditor 从截断后的一次独立再生成取得可用审核。一次真实定点 Revision 请求进入正式修订接口，在 8,192 个完成 tokens 处截断。Provider 实报 4,492 个推理 tokens 和 3,699 个文本 tokens，工具参数未构成完整 JSON。定点修订的可采纳率为 0/1，Re-review 为 `NOT RUN`。注册及复验身份的离线反例保持通过。该临床草稿继续由同稿初审约束。
