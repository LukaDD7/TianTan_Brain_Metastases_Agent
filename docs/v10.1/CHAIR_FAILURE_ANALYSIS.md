# Chair 四次真实调用失败分析矩阵

## 1. 原始证据与方法

分析对象为 `controlled_experiment/invocations/` 下四次真实调用的 `provider_outputs.json`。每次均直接读取 Provider 原始 function arguments，离线解析 JSON，并用该次 `provider_requests.json` 中实际发送的 Function Schema 重算校验。没有使用汇总表替代原始输出，也没有修改历史回执。

| 调用 | 模型 | invocation |
|---|---|---|
| B1 | `deepseek-v4.1-flash` | `20261203T201954_8364f6b53a1e` |
| D1 | `deepseek-v4-pro` | `20261203T202039_29019e6fffcb` |
| D2 | `deepseek-v4-pro` | `20261203T202339_0166d5cfda1a` |
| B2 | `deepseek-v4.1-flash` | `20261203T202916_1b4b39de347b` |

共同结果：函数名正确、arguments 为可解析 JSON object、`finish_reason=tool_calls`，但原始 arguments 全部未通过实际 Schema，Runtime 均未接纳。故 finish reason 不能解释为 Schema 成功，也不能在缺乏证据时解释为输出截断。

## 2. 原始输出量化

| 指标 | B1 | D1 | D2 | B2 |
|---|---:|---:|---:|---:|
| 原始 arguments 字符数 | 8,850 | 9,049 | 56,021 | 6,482 |
| reasoning 字符数 | 19,819 | 31,748 | 25,030 | 17,925 |
| 离线 Schema 错误数 | 53 | 5 | 13 | 38 |
| sequence 错误 | 8 | 2 | 8 | 12 |
| differences 错误 | 6 | 0 | 2 | 2 |
| dispositions 错误 | 39 | 3 | 3 | 24 |
| 明显 action 正文 | 7 个完整 | 6 个单字退化 | 4 个单字退化 | 5 个完整 |
| 其他显著现象 | 尾部仅剩引用 | 行动和理由单字化 | 22 个 current_status；某 risks 3,358 项；重复循环 | 尾部仅剩引用 |

合计描述性 usage：Flash 两次 input 20,766、output 20,537、reasoning 12,585、耗时 82.471 秒；Pro 两次 input 20,734、output 40,198、reasoning 14,200、耗时 516.564 秒。成本 UNKNOWN。样本仅够描述本实验，不足以形成稳定模型排名。

## 3. 逐调用调用链与失败字段

### B1 — Flash

**VERIFIED 原始输出：** 7 个 action 的 action/rationale 正文完整，decision gaps 和 uncertainties 也有实际内容；4 个 sequence 仅留 P/E 引用，3 个 differences 仅留 P，13 个 dispositions 仅留 P。

**Schema 重算：** 53 个错误：sequence 8、differences 6、dispositions 39。缺失的是 required statement、roles、target、disposition、action_refs 等，不是引用格式小误差。

**Reasoning 对照：** reasoning 中明确规划了完整 sequence statement/action_refs 以及 disposition target/disposition/statement，但最终 arguments 没有生成这些字段。

**归因：**

- JSON parse：通过，不是原因。
- Pydantic/Runtime 裁剪：不可能解释，因为原始 wire arguments 已缺字段。
- 接口：**INFERRED 强相关**。错误集中在高结构密度、跨字段引用的尾部对象。
- 模型/Provider 工具生成：**VERIFIED 原始 arguments 未完成任务**；二者内部贡献 UNKNOWN。
- 临床综合完全失败：**不成立**，行动正文完整。

### D1 — Pro

**VERIFIED 原始输出：** 6 个 action 全退化为单字，例如 action 为“由/调/获/安”，rationale 为“两/缺/当”；1 个 sequence 仅 P，1 个 disposition 仅 P。

**Schema 重算：** 5 个错误：sequence 2、dispositions 3。单字 action/rationale 本身满足非空字符串 Schema，因此 Schema 错误数低不代表内容可用。

**Reasoning 对照：** reasoning 中规划了完整行动，但最终 arguments 的行动正文不是完整规划内容。

**归因：**

- 接口缺字段：存在于 sequence/disposition。
- 独立正文退化：**VERIFIED**，不能由删除 P/E 字段推定会消失。
- Runtime 内容充分性：应拒绝单字，但拒绝不是单字的来源。
- Provider/模型内部原因：UNKNOWN。

### D2 — Pro

**VERIFIED 原始输出：** 4 个 action 单字；22 个 current_status；4 个 sequence 仅 P；1 个 difference 仅 E；1 个 disposition 仅 P；某 action 的 `risks` 有 3,358 项并伴严重重复。

**Schema 重算：** 13 个错误：sequence 8、differences 2、dispositions 3。单字行动和超长 risks 可在字符串/数组层面结构合法，却在内容与工程任务层面失败。

**归因：**

- 引用/跨字段失败与正文退化同时存在。
- 重复循环有直接原始证据，不依赖历史 rubric 的 `conditional` n-gram flag。
- 输出更多不等于信息更多；Token efficiency 明显差，但不作普遍 Pro 能力结论。

### B2 — Flash

**VERIFIED 原始输出：** 5 个 action 正文完整；6 个 sequence 仅 P/E；1 个 difference 仅 P；8 个 dispositions 仅 P。

**Schema 重算：** 38 个错误：sequence 12、differences 2、dispositions 24。

**Reasoning 对照：** 与 B1 相同，reasoning 规划了完整字段，最终 arguments 留下引用而丢失主要语义字段。

**归因：** 与 B1 一致的接口/结构化生成失效模式；同时说明 Flash 不是“不会生成行动正文”。

## 4. 失败机制矩阵

| 失败字段/现象 | B1 | D1 | D2 | B2 | 接口责任 | Runtime 责任 | 模型/Provider 原始生成责任 | 新接口能否预期解决 |
|---|---|---|---|---|---|---|---|---|
| action/rationale 单字 | 否 | 是 | 是 | 否 | 内容充分性边界原不足；不是 action 字段要求过长的必然结果 | 应检测并隔离，不能修复为程序自创正文 | **VERIFIED** | UNKNOWN；需独立正文退化测试 |
| sequence 缺 statement/action_refs | 是 | 是 | 是 | 是 | **强相关：重复 statement/P/E + action graph 耦合** | 必须拒绝不完整依赖对象 | **VERIFIED** | 可消除冗余要求，但 action refs 仍需模型生成 |
| differences 缺 statement/roles | 是 | 否 | 是 | 是 | 分歧对象要求重复来源与正文 | 不得自动制造分歧 | **VERIFIED** | 减少字段可降低耦合，是否生成为 UNKNOWN |
| dispositions 缺 statement/target/disposition | 是 | 是 | 是 | 是 | **强相关：逐专科台账 + S/P/E 绑定耦合** | 覆盖校验必要，但不能补写立场 | **VERIFIED** | target 继承来源可减少负担；实际处置仍必要 |
| risks 大规模重复 | 否 | 否 | 是 | 否 | 缺少工程循环防护 | 应隔离该 action，保留其他候选 | **VERIFIED** | 不能只靠 Schema 精简解决 |
| 长 current_status 重复 | 未作为主要异常 | 否 | 是 | 否 | 状态重建职责过宽 | 可去重/检测，但不应自动决定临床状态 | **VERIFIED** | S adoption 和去重输入可能降低机会，效果 NOT RUN |
| reasoning 有规划但 arguments 缺字段 | 是 | 是 | 是 | 是 | Schema/工具输出通道需单独验收 | Recovery 无法恢复不可见语义 | **VERIFIED** | 新工具契约需真实 Provider 验证 |
| Runtime 将完整字段变成引用 | 否 | 否 | 否 | 否 | 无 | **排除为本次原因** | 不适用 | 不适用 |
| `finish_reason=tool_calls` 表示成功 | 否 | 否 | 否 | 否 | 成功标准必须另算 | Runtime 正确 fail-closed | 不适用 | 评价指标需固定 |

## 5. 评价器与统计限制

- **VERIFIED：** 历史 rubric 将合法枚举 `conditional` 的重复计为正文循环，B1/B2 repetition flag 存在假阳性，不应纳入模型循环结论。
- **VERIFIED：** D2 有独立、直接的 3,358 项 risks 和大规模重复证据。
- **UNKNOWN：** B1/B2 的字段缺失究竟由模型解码、网关工具调用序列化还是 constrained decoding 策略造成，本地响应无法进一步拆分。
- **样本限制：** 同一合成病例、同一新接口、每模型两次。0/4 能否定“该接口已证明稳定”，不能证明“所有模型都不行”，也不能作统计显著性声明。
- **历史 A1/A2：** 属旧接口，不与本四次混合计算成功率。

## 6. 对重构的直接约束

1. 把 B1/B2 用作“减少跨字段引用和尾部台账”的反例，不要把它们描述为所有正文为空。
2. 把 D1/D2 用作“内容充分性和重复防护必须独立存在”的反例，不要声称删 P/E 就能修复。
3. 评价顺序固定为 Provider success → function JSON → actual Schema → Runtime binding → content adequacy → specialist integration → provenance/temporal consistency → publication safety。
4. 每一层独立计量；前一层成功不自动给后一层加分。
5. 定点修复只能要求模型补缺失临床字段，不能让 Runtime 根据 reasoning 或相似文本补写 arguments。
6. 原始 Provider 响应必须完整保留，即使候选被拒；修复失败不得静默接受退化原文。
