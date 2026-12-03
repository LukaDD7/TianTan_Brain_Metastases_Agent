# Chair 固定病例受控模型对照

## 结论

**VERIFIED（真实 Boyue 调用）**：四次预定请求全部按 `B1 → D1 → D2 → B2` 完成，共 4 个逻辑请求、4 次物理模型 POST，无重试、修复、重生成或追加采样。Flash 为 `deepseek-v4.1-flash`，Comparator 为精确 ID `deepseek-v4-pro`；四次请求与响应模型标签一致。

**VERIFIED（实验失败结果）**：两臂均为 0/2 Schema 合规、0/2 Runtime 接纳、0/2 内容充分、0/2 专科处理完整；`CHAIR_FIXED_CASE_COMPONENT_PASS` 两臂均为 false。不是 `PARTIAL`，也没有任何模型达到固定病例组件通过。

因此，本实验不支持“Flash 能稳定完成”，也不支持“Pro 能稳定完成”或“应将 Pro 设为默认”。在这两个样本中，Pro 没有减少退化或重复，反而出现更严重的原始 function arguments 循环，并消耗更多输出 Token 和时间。样本量不足以声称统计显著或普遍能力排序。

## 冻结输入与可比性

- 实验源码/Prompt/Schema/rubric 冻结提交：`9cf6cd08270a8c4b91757a58e0628a5d20e00008`。
- 输入：`SYNTHETIC_MDT_CASE_001` 与 Run 2 `20261203T102644_a470c819e9f7` 的 77 个快照文件；snapshot SHA-256 为 `02014dd112aa1b5eeb1fc49f01ad5e8e263a6c991af982e606edcf85f9844982`。
- `synthesis_mode=provisional`；Molecular Pathology 和 Neurosurgery 继续为 failed/missing，未伪造其意见。本实验不是 Final MDT。
- B/D body 除 `model` 外完全一致：相同 system/user Prompt、P/E、上游交接、Pharmacy Handoff、动态 Schema、Function Definition 和 `tool_choice`。
- 双方均为 `max_tokens=32768`、`temperature=0`、`reasoning_effort=low`、`stream=false`，无 `seed`/`top_p`。
- 每个请求前后及 campaign 结束均通过源码、fixture、Run 2、请求体和 rubric SHA 校验；无 freeze drift。
- 两次 `/models` GET 仅用于发现及 live 前身份复核，不是模型 POST。

目录：`workspace/traces/v10_1_chair_semantic_reliability_20261204/frozen_9cf6cd0/controlled_experiment/`。原始 `results.json`/`summary.json` 未由 reanalysis 覆盖；`reanalysis/` 是零网络复算。

## 逐次真实结果

以下 Schema 缺失数由 Reviewer 直接按原始请求 JSON Schema 重算；结果文件自身只保留前 20 个错误。重复指标为冻结口径，其局限见后文。

| 调用 | 模型 | Input | Output | Reasoning | Text | 秒 | Finish | Schema 缺失 | Action | 无效/缺失引用 | Schema / Runtime / 内容 |
|---|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---|
| B1 | Flash | 10,383 | 11,404 | 6,840 | 4,563 | 44.664 | tool_calls | 53 | 7 | 13 | 0 / 0 / 0 |
| D1 | deepseek-v4-pro | 10,367 | 12,816 | 8,468 | UNKNOWN | 179.584 | tool_calls | 5 | 6 | 1 | 0 / 0 / 0 |
| D2 | deepseek-v4-pro | 10,367 | 27,382 | 5,732 | UNKNOWN | 336.980 | tool_calls | 13 | 4 | 3 | 0 / 0 / 0 |
| B2 | Flash | 10,383 | 9,133 | 5,745 | 3,387 | 37.807 | tool_calls | 38 | 5 | 8 | 0 / 0 / 0 |

四次均为 HTTP 200、完整 function call、可解析 JSON，且 `wire_arguments` 与 Provider envelope 内的 function arguments 逐字一致。HTTP/Function Call/JSON parse 均不等于 Schema 或 Runtime 验收通过。

### 原始输出中实际观察到的失败

- **B1**：7 个行动的 action/rationale 大多具有实际内容；但 4 个 sequence 行均缺 `statement/action_refs`，3 个 differences 缺 `statement/roles`，13 个 dispositions 缺 `statement/target/disposition`。因此不是“临床内容完全空白”，而是结构化交接严重不完整。
- **B2**：5 个行动；6 个 sequence 行、1 个 difference、8 个 dispositions 存在必填缺失，共 38 个 Schema 错误；无有效专科覆盖。
- **D1**：6 个行动，但原始 action/rationale 大量仅为“由/两”“调/缺”“获/当”等单字；sequence 和 disposition 也缺必填字段。
- **D2**：4 个行动，出现“调/左”“药/云”等单字；`mol_path_consult`、`baseline_labs` 两个 action refs 没有对应行动；一个 action 的 `risks` 含 3,358 项，大量重复 Schema 字段名，构成明确的原始输出循环。
- 四次可见 P/E 引用未发现越界，但 disposition target 缺失使来源处置无法绑定。`invalid_action_references=[]` 在 B1/B2 只表示没有“存在但非法”的引用，不能掩盖 action_refs 整体缺失。
- 必须处理的独立意见来自 Radiation plans 和 Oncology Pharmacy checks；四次有效覆盖均为 0。Imaging/Primary Oncology 的观察条目不被误算成独立治疗判断，两个失败专科不被要求或伪造 disposition。

### 重复指标口径限制

冻结 rubric 中四次 `repetition_loop_detected=true`，但独立审查发现 B1/B2 的标志主要由合法枚举 `conditional` 重复 7/3 次触发，不能把它们都解释为临床正文循环。D2 的 24-char 重复率 0.956210、重复句比例 0.989613、最大句重复 423 次以及 3,358 项 risks 则是直接原始证据，不受该口径问题影响。

实验后已修复未来脚本的指标过滤，但**没有修改或事后重算冻结实验的 pass/fail**。即使排除该指标，四次仍因 Schema、Runtime、内容和专科覆盖失败而不通过。

## 汇总资源消耗

| 模型 | POST | Input | Output | Reasoning | Text | 逐请求耗时和 |
|---|---:|---:|---:|---:|---|---:|
| Flash | 2 | 20,766 | 20,537 | 12,585 | 7,950 | 82.471 s |
| deepseek-v4-pro | 2 | 20,734 | 40,198 | 14,200 | UNKNOWN | 516.564 s |
| 合计 | 4 | 41,500 | 60,735 | 26,785 | 7,950 + 两次 UNKNOWN | 599.036 s |

Provider `total_tokens` 合计 102,235，等于 input + output。后台任务总墙钟约 600.739 秒。Pro 在这两次样本中输出约为 Flash 的 1.96 倍、逐请求耗时约为 6.26 倍，而有效候选数同为 0；更长或更慢不构成质量优势。

Pro 未报告 text token 分项，不能记为零。Flash 的 reasoning + text 与 completion 各差 1，保留 Provider 原值，不自行修正。价格与真实 monetary cost 为 **UNKNOWN**。

## 预算结算

四次 preflight 均可行。每次 input 实报低于点估计，output 低于 32,768 硬预留；四次均 `budget_tripped=null`、`budget_fully_accounted=true`，无 reservation/global/remaining-capacity overrun。

- Confirmed：4 POST，input 41,500，output 60,735。
- Uncertain：0 POST、0 input、0 output。
- Active reservations：全部结算后为 0。
- Campaign 分配：input 154,664，output 131,072；按实报推导剩余 input 113,164、output 70,337，physical POST 剩余 0。
- 无 usage 缺失、outcome unknown 或重试；这些故障路径只有离线覆盖，不在本次真实样本中冒充验证。

历史 B1 的正向估计偏差和修复证据见 `BUDGET_ESTIMATE_RESERVATION_AUDIT.md`。本轮四次真实样本没有正向估计偏差，不能代替该反例。

## 归因：能确认与不能确认

**已确认的程序缺陷**：旧预算实现把 Point Estimate 当硬限制；原内容校验遗漏单字行动/理由；独立审查另发现 `responsible_specialty` 单字遗漏和重复指标把结构字段当正文。前三项语义/预算防护及后两项实验后修复均有回归。

**已观察到的模型输出问题**：缺字段、单字、无绑定 disposition、非法 action refs 和大规模重复均直接存在于原始 function arguments。Runtime 没有生成或裁成这些文字，而是拒收了它们。

**接口证据**：新接口下仍 0/4，说明“新接口已足以稳定完成”不成立。D1 的 reasoning_content 能详细规划合理行动，而最终 arguments 却退化为单字，显示推理文本与结构化生成之间存在明显断裂；但当前设计不能把该断裂唯一归因于模型本身、Boyue 网关、constrained decoding 或 Schema 复杂度。

**模型差异**：此固定输入上 Pro 未改善任何通过率，且重复和资源消耗更差；Flash 的行动正文相对更完整，但同样未达到工程验收。每臂仅两次，不能据此作统计显著或通用模型排名。

**仍然 UNKNOWN**：Provider 内部 checkpoint/路由、真实 context/output 上限、价格，以及若改用其他 Schema/Provider 后的表现。当前证据不支持默认切换到 Pro。

临床正确性、真实患者适用性与医生验收均为 **REQUIRES CLINICAL REVIEW / NOT RUN**。
