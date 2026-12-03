# Flash / Pro Chair 2×2 受控组件实验

## 结论先行

**2×2 矩阵没有完成。** 实际执行 A1、A2、B1，共 3 个逻辑请求和 3 个物理 POST；B2、C1、C2、D1、D2 均为 NOT_RUN。精确 `deepseek-v4.1-pro` 未在 discovery 中列出，且 B1 后预算校准保护停止了 campaign。没有补采样、自动修复、传输重试或第三次完整 E2E。

因此：**Flash 稳定完成固定任务未被证明；Pro 能力 UNKNOWN；Pro 是否减少重复或结构缺失 UNKNOWN；不支持把 Pro 设为默认模型。**

## 固定条件

- 同一 `SYNTHETIC_MDT_CASE_001`、Run 2 的 P/E 和六科交接快照；Molecular Pathology 与 Neurosurgery 保持 failed，整个实验是 provisional Chair diagnostic。
- A/C 原样使用 Run 2 Chair 首答请求；B/D 使用同一上游快照和本轮修复后的 Prompt、动态 Schema、上下文。
- 同接口的 Flash/Pro 计划请求除 `model` 外逐字段相同；重复调用冻结同一体。
- 全部 `max_tokens=32768`、temperature 0、low reasoning、非流式；无 seed/top_p。
- 每个条件计划 2 次，最多 8 请求；无结构重试、定点修复、传输重试或自动完整工作流。
- A 是历史原接口，自身没有显式 `synthesis_mode` 字段；B 显式为 provisional。A 的 provisional 身份来自整个实验计划，不能倒写成历史请求已有该指令。

## 实际结果

| 条件 | 实际 POST | Function / JSON / Provider Schema | Runtime 候选验收 | 工程内容指标 | 整体状态 |
|---|---:|---|---|---|---|
| A1：旧接口 / Flash | 1 | 全部通过 | 拒绝：current_status 缺结构化 P/E | 0 actions；无重复循环 | 调用失败 |
| A2：旧接口 / Flash | 1 | 全部通过 | 同样拒绝 | 0 actions；24 字符重复率 **0.505658**，检测到循环 | 调用失败 |
| B1：新接口 / Flash | 1 | 全部通过 | 无隔离接纳；1 action、0 非法引用 | 无重复循环；`action="调"`、`rationale="左"`，触发语义退化警示 | **预算校准保护使调用失败** |
| B2 | 0 | NOT_RUN | NOT_RUN | NOT_RUN | B1 后保守停止 |
| C1/C2：旧接口 / Pro | 0 | NOT_RUN | NOT_RUN | NOT_RUN | 精确 ID 不可用；campaign 也已停止 |
| D1/D2：新接口 / Pro | 0 | NOT_RUN | NOT_RUN | NOT_RUN | 同上 |

A2 虽以 `tool_calls` 结束，但原始正文存在大段“结束/完毕/终止/以上”等循环。旧评价器错误地要求 `length` 才认循环，已在离线重分析中纠正。A2 还把 fixture 标识写成 `SYNTHETIC_TEST_CASE_001`，属于模型内容异常，不是 Runtime 改写。

B1 的 reasoning 中规划了多个行动和详细内容，但最终 wire arguments 只有 494 字符，单一 action 的两个关键文本各只有一个字。Runtime 的非空白校验不能证明临床语义充分；该现象被记录为 `degenerate_short_content` 工程警示，**没有新增任意字数阈值到生产临床 Validator**。B1 的候选结构接纳、整体运行失败和临床评价必须分开。

## Usage、时间与预算

| 调用 | 输入 | 输出 | reasoning | text | 秒 | finish |
|---|---:|---:|---:|---:|---:|---|
| A1 | 9,925 | 2,728 | 1,383 | 1,344 | 25.854 | tool_calls |
| A2 | 9,925 | 7,074 | 2,550 | 4,523 | 49.859 | tool_calls |
| B1 | 10,286 | 3,461 | 3,192 | 268 | 31.778 | tool_calls |
| 合计 | **30,136** | **13,263** | **7,125** | **6,135** | **107.491** | |

三次均 HTTP 200，usage 完整，模型 ID 匹配；confirmed usage 与 estimated upper bound 相同，uncertain 和活动预留均为 0。每次 `reasoning_tokens + text_tokens` 比 completion 少 1，Provider 未说明该 1 token 类别，故为 UNKNOWN。费用 UNKNOWN。

B1 的旧实验估计为 10,208 输入 tokens，Provider 实报 10,286，差 78。它没有超过配置硬输入上限，也不是 missing usage 或传输失败，而是触发 `provider usage exceeded the calibrated context estimate` 校准保护。按 fail-closed 规则停止后续是正确行为；没有为凑够两次而补发 B2。最终脚本把未来输入预留从 UTF-8 bytes + 512 调整为 + 2,048，并明确这不是 tokenizer 数学保证；该调整 **IMPLEMENTED BUT NOT FULLY VERIFIED（未在线复验）**。

## Chair 输入对照

旧/新输入的 P/E 和上游专科意见逐值相同；两个药学 targets、checks 和 medication reports 可无损恢复。可见 JSON 从 23,098 降至 22,083 UTF-8 bytes，重复字符串实例从 152 降至 140；24 个历史 reference-only episode 原样保留在实验适配快照中。

但 Provider 实报输入从 A 的 9,925 增至 B1 的 10,286。字节减少不能等同于 token 或认知负担降低，也不能据此宣称接口优化成功。

## Rubric 与验收层级

自动评价保存 schema pass rate、Runtime acceptance、action count、非法引用、重复 n-gram/句子、token 分布、finish 和耗时。`chair_component_pass` 现在要求两次真实执行均完成函数调用、Provider Schema 与 Runtime 验收，且无预算/调用错误、重复循环或语义退化警示。四个条件均为 **false**。

- L0：三次 Provider 通信 **VERIFIED**。
- L1：三次 Function Call / JSON / Provider Schema **VERIFIED**。
- L2：A1/A2 Runtime 拒绝；B1 候选 Runtime 接纳但整体预算失败。
- L3：B1 引用可绑定；语义有效性仍 **REQUIRES CLINICAL REVIEW**。
- L4–L6：**NOT_RUN**，本轮没有完整交接、Final Chair、独审或发布。
- `CHAIR_COMPONENT_PASS`：**false**。

## 归因边界

已证实的程序问题包括旧接口来源约束不一致、局部修复缺口和评分器假阳性/漏报；这些已离线修复。已观察到的模型问题包括 A2 重复退化、A1/A2 结构化来源缺失、B1 极短无意义行动文本。接口修复与模型退化的独立贡献、Provider 网关作用及 Pro 能力均不能由这三次样本确定。

## 可复现材料

- 冻结计划、请求体、Schema、原始 Provider envelope、usage、attempt 和预算：实验目录各条件及 `invocations/`。
- 修正后的 `summary.json`；`reanalysis/results.json` 保留逐请求重评价。
- 原错误汇总保存为 `reanalysis/summary_before_reanalysis.json`；原始 `results.json` 和 Provider 回执未改。
- 原实验只有聚合运行时源码指纹，当前脚本的逐文件 manifest 不能倒填为当时精确源码快照。这是可追溯性限制，讨论包以原始回执和最终提交分别标识。
