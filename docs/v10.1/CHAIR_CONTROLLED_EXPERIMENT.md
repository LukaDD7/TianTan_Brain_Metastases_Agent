# Chair B/C 真实 Provider 受控实验

实验 ID 为 `5b2d14fb1a73450381a2abedf5c3d819`。使用合成病例 `SYNTHETIC_MDT_CASE_001` 及历史 Run 2 的原始病历、证据和上游专科交接。分子病理和神经外科维持缺席，八次 Chair 调用的模式均为 `provisional`。

## 冻结与唯一变量

**VERIFIED** Boyue 的 `GET /v1/models` 返回两项精确 ID `deepseek-v4.1-flash` 和 `deepseek-v4-pro`。两种 ID 都在本轮完整 completion 的模型字段回显。B 和 C 的 Provider 发送体共享系统 Prompt、工具 Schema、强制函数名 `ChairSynthesis`、`temperature=0`、`reasoning_effort=low`、`stream=false`、`max_tokens=8192`、Binding 和 Validator。同一模型 B/C 仅用户上下文不同，每个单元的两个发送体逐字段相同。Strict 作为变量为 **NOT RUN**。 [历史 Strict 回执](PROVIDER_STRICT_CAPABILITY_REPORT.md)

| 摘要对象 | SHA-256 |
| --- | --- |
| 系统 Prompt | `982970015147b93894a1da2a574d9dc84a0fbc70cf87e1feb1d0799d8439dec9` |
| 发送 Schema | `6de71d11b7181bce65de510f256fc6230e45d05836a38597e2126399474d4a8d` |
| B 用户上下文 | `d8180387598105b0f1980bebf1bcea3bce8716ae584ddd29c598fc693d0069a3` |
| C 用户上下文 | `8b4ecc13bb30da5d5a4517a45c0219b5563177f8f1447e5a0d4f42e1d24bb9f8` |
| 上游输入快照 | `02014dd112aa1b5eeb1fc49f01ad5e8e263a6c991af982e606edcf85f9844982` |

冻结时 HEAD 为 `5483ac494bfd162063ba81569d1f7c1d5063b0a4`。实际发送使用当时的工作树变更，逐文件指纹及 45 个冻结文件是精确版本凭证。冻结 manifest 同时列出 10 个实验产物和 77 个历史 Run 2 输入文件。讨论包保留冻结文件、全部指纹和后续离线修复后的本地提交。

## 执行顺序

| 顺序 | 槽位 | 独立逻辑请求 ID | HTTP |
| ---: | --- | --- | ---: |
| 1 | `flash-b1` | `e5474754a4498e894b564f00758d0742` | 200 |
| 2 | `comparator-c1` | `695813b9d8cbdffc4a2517fd59e72c55` | 200 |
| 3 | `flash-c1` | `7288494caddb3a6c3e5400bb7ce68a95` | 200 |
| 4 | `comparator-b1` | `12e78eafce7113a15bfe467c22ec5a61` | 200 |
| 5 | `comparator-b2` | `0e3bff0f0caf0645b1b8b13f8da317bb` | 200 |
| 6 | `flash-c2` | `6981d284a55728b2185f3165b22bbb65` | 200 |
| 7 | `comparator-c2` | `080748e3227dc10f98be229ce55cc1db` | 200 |
| 8 | `flash-b2` | `2695dc6622fbf104242ccb00ecbd8332` | 408 |

第二轮反向交错，每个槽位的逻辑请求 ID、物理尝试 ID、发送体 SHA-256 和结算存于 `campaign/experiment_plan.json` 及 `campaign/invocations/<slot>/`。历史 A 仅作为背景对照。当前八个槽位各有一次传输尝试，结构修复、重新生成和语义修订均为 **NOT RUN**。 [调度与预算](CHAIR_BUDGET_SCHEDULER_FIX.md)

## 投影差异与样本结果

B 为未经 R3 压缩的交接。C 去重并移除无临床内容的引用 episode 和收束语。两组使用同一份规范来源快照执行 Binding。R3 保留检查和逐项核对均保留八个病历条目、四个独立专科判断、时间和日期精度、关键阴性所见与限制、实际治疗和拟议行动、两组有决策意义的专科判断及两科缺席状态。

| 指标 | B | C |
| --- | ---: | ---: |
| 紧凑上下文 JSON 字符 | 14,307 | 12,553 |
| Flash 实报输入 tokens | 8,218，1 份实报 | 7,669，两次相同 |
| Comparator 实报输入 tokens | 8,202，两次相同 | 7,653，两次相同 |
| 具备完整 Chair 验收的槽位 | 0/4 | 0/4 |

七份响应结束原因均为 `tool_calls`，均未触及 8,192 输出上限，原始工具参数已有文本退化。Flash-B2 的用量和 Provider 后端结果为 **UNKNOWN**。R3 对输入长度和实报 token 的影响为 **VERIFIED**，对临床综合的独立增益为 **UNKNOWN**。样本只覆盖一个合成病例，每个单元预定两次。 [验收矩阵](CHAIR_OUTPUT_ACCEPTANCE_MATRIX.md) · [独立审查](INDEPENDENT_REVIEW.md)
