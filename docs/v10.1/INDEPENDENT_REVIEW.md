# 独立审查记录

## 审查方式

四名既有独立 Reviewer 在各自上下文中直接读取冻结代码、原始 Provider 请求/响应和测试回执；未在线调用、未修改历史实验，也不是仅复述主 Agent 报告。主 Agent 逐项核实发现，修复后由原 Reviewer 复核关闭。

审查对象：

- 实验冻结提交 `9cf6cd08270a8c4b91757a58e0628a5d20e00008`；
- `workspace/traces/v10_1_chair_semantic_reliability_20261204/frozen_9cf6cd0/controlled_experiment/` 四个真实 invocation；
- 历史 B1 零网络复放及本轮零网络 `reanalysis/`；
- 实验后当前源码和 `post_review_full_regression.txt`。

## Reviewer A — Semantic Interface

直接比较 Provider envelope function arguments 与保存的 `wire_arguments`，确认历史 B1 的“调/左”为模型原始返回，且与本轮新 B1 response ID 不同。独立重算了四次必填缺失、退化、引用和重复指标，并核对 disposition 覆盖。

结论：四次整稿拒收均有原始依据，没有错误接纳；失败专科未被伪造，短来源采用未被误判为缺 statement。发现：

- **P1（已关闭）**：`decision_gaps.responsible_specialty` 未纳入内容检查，D1/D2 的“放/肿/影/神/分”曾可通过完整 Chair 校验并进入渲染。
- **指标限制**：Flash 的 repetition flag 部分由合法枚举值重复触发，不应全部解释成正文循环；`isolated_items=[]` 来自禁止恢复的单次拒收路径，不能证明局部隔离失效。

修复后，`mdt_v10_multi/content.py` 对该字段保留单字、占位符、残句和循环检查，同时允许合理的专科短名称。Reviewer 用 D1/D2 原始 wire、完整 ChairDraft→MDTDraft 路径、越权 repair、非目标保留和终端隔离复验，确认 **P1 已关闭，无新 P0/P1**。

## Reviewer B — Budget

独立重算：

- 4 逻辑请求、4 物理 POST、4 transport attempts、0 retry；
- input 41,500、output 60,735、reasoning 26,785、Provider total 102,235；
- text 仅 Flash 两次合计 7,950，Pro 两次为 UNKNOWN；
- confirmed=4/41,500/60,735，uncertain=0，active reservation=0；
- 四次实报 input 均低于点估计，所有 overrun/trip 字段为空。

每条 trace 均为 `reserved → dispatch_reserved → settled → usage_classified`，没有重复 settlement、重复释放或跨请求覆盖。模型 POST 统一走 governed transport；两次 `/models` GET 单独计数。

结论：**预算范围无未关闭 P0/P1/P2**。真实样本未覆盖正 estimate deviation、missing usage、outcome unknown、unsent release 或重试；这些只由离线故障注入支持。无 Provider 后台账单/抓包，成本 UNKNOWN。

## Reviewer C — Experiment / Regression

独立验证：

- 顺序、四次 POST、模型标签、response ID 和请求身份正确；
- B/D 除 model 外 body、Prompt、Schema、tool definition、上下文及生成参数完全相同；
- 无 seed/top_p、无 retry/recovery/resampling，freeze SHA 无漂移；
- 两臂 Schema/Runtime/content/specialist integration 都是 0/2，组件均不通过；
- 冻结回执 524 passed，实验后最终回执 529 passed。

发现的记录问题及关闭：

1. **P2（已关闭）**：discovery 的 `pro_available=false` 指旧常量 `deepseek-v4.1-pro`，易与实际 `deepseek-v4-pro` 混淆。实验后新增独立 `comparator_model_id/comparator_available`，exact-ID 防 fallback 不变。
2. **P2（已关闭）**：reanalysis 漏写 `acceptance_basis`。实验后统一由 `evaluate()` 写入该谱系字段。
3. **P2（已关闭）**：重复指标遗漏 `specialist_differences.roles` 过滤。补充该字段与“仅 roles 重复、正文不同”的反例后，Reviewer 重算该反例不触发循环，真实正文循环仍触发。

主要可靠性验收仍为 **0/4，未通过**；这是实验结论，不被上述记录修复掩盖。

## Reviewer D — Runtime Safety

直接检查 pipeline/safety/recovery/render 和四份 execution/component 结果：

- 四次均只有 rejected candidate，`draft_sha256=null`，没有有效 Chair `output.json`；
- 没有 Auditor 产物、最终 `report.json/md`、审核配对或发布通过状态；
- Provisional 仍需验证，Final 有独立 Readiness Gate；无 draft 时 Auditor 跳过，不能形成“零问题通过”；
- 失败/预算状态未被写成临床否定意见；公开 decision 的安全门仍要求 final-ready、有效审核及无 material/incomplete/isolated/delta failure；
- 四次保存的是完整 parsed Provider envelope 和原始 arguments 字符串，不应夸大为字节级原始 HTTP 报文。

结论：所审范围 **未发现 P0 安全绕过**。Chair 可靠性与完整 MDT/Auditor/发布链验收仍未通过；本轮只是 Provisional 组件实验，不批准临床发布。

## 最终回归与剩余阻断

- 冻结实验代码：524 passed in 55.95s。
- 实验后定点修复最终代码：**529 passed in 54.92s**，回执 `workspace/traces/v10_1_chair_semantic_reliability_20261204/post_review_full_regression.txt`。
- 定向复核：责任专科及重复指标测试 5 passed；Reviewer 另行独立运行最小反例通过。
- 没有未关闭的**已定位代码 P0/P1**；Chair 固定病例组件可靠性仍为未通过，完整 E2E、Final/Auditor/发布实测均 NOT RUN。
- 临床判断正确性：**REQUIRES CLINICAL REVIEW**。
