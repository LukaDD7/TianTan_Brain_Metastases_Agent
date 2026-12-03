# Chair 稳定性轮次：独立审查与关闭回执

## 范围与方法

本轮按 Interface、Chair Architecture、Orchestration & Safety、Model Experiment、Test Engineering 分工进行独立审查。审查者直接读取生产代码、实际发送的 Provider Schema、Run 2 原始回复和本轮三次合成组件回执，并构造最小反例；主 Agent 逐项复现、修复和补回归。最终关闭复核再次只读检查当前代码与反例，不以主 Agent 的报告代替审查。

本回执中的“关闭”均指离线工程问题关闭。它不是 Chair 真实 Provider 稳定性通过、完整 MDT E2E 通过或临床有效性通过。

## 主要发现、修复与验证

| 严重度 | 原始发现与最小反例 | 修复与回归 | 最终状态 |
|---|---|---|---|
| P1 | 授权 `not_applicable` 的提前 `continue` 绕过 partial/isolated 完整性检查 | 完整性检查先于 NA；增加授权 NA 携带 partial/isolated 的反例 | VERIFIED（离线），原审查者关闭 |
| P1 | E-only AssessmentItem 被提供为 current_status S adoption，形成 Schema 合法但 Runtime 必拒 | 状态采纳域只提供带 P 的 assessment；E-only 仍保留给 disposition | VERIFIED（离线） |
| P1 | reference-only TreatmentEpisode 的入口模型合法，但规范复验使整稿失败 | 以该 episode 为 whole-item 定点修复单位，保留有效 assessment 和非目标原答 | VERIFIED（离线） |
| P1 | 历史 timeline S adoption 的日期补丁合并成 `{source_ref}` 草稿 | 仅对实际需要 TIMING 修复的 adoption 选择性水合 | VERIFIED（离线） |
| P1 | 全局水合修复又使重复 S adoption 的合法补丁失败 | 改为选择性水合；新增实际提交补丁的回归 | VERIFIED（离线） |
| P1 | 直接 `Run.chair(final)` 缺少通过 readiness 时仍可能 dispatch；finalize 默认值 fail-open | dispatch 前拒绝；无 readiness 或无 Prepare 记录均 incomplete、无 decision | VERIFIED（离线），Provider 请求数为 0 |
| P2 | NOT_RUN 被计入执行；函数/Schema 失败仍可能通过；旧 wire 引用漏计；A2 因非 length 漏报循环 | 只统计 `physical_posts>0`；通过要求函数、Schema、Runtime、无错误/预算/重复/语义警示和两次有效执行；旧接口按 `action_key/action_refs` 评价；重复检测不依赖 finish reason | VERIFIED（离线重分析） |
| P2 | 非字符串 action key/ref 使评分器崩溃 | 先检查字符串类型，再参与集合和字典操作；非法值保留为拒绝指标 | VERIFIED（离线） |
| P2 | `specialist_dispositions[].target=[]` 在字典查找时触发 `TypeError: unhashable type: 'list'` | invalid target 和 specialist integration 两处都增加字符串防护；新增 `target=[]` 反例 | VERIFIED（离线），最终复核关闭 |
| P2 | pass 谓词测试把 semantic warning 与 budget failure 混在一个测试名中，缺 budget/error 隔离和完整正例 | 分别增加 semantic、budget、error、完整双次正例和单次执行不足测试 | VERIFIED（离线），最终复核关闭 |
| P2 | 两个 `repeat=1` 或两次干净执行加第三个失败执行仍可误标 VERIFIED | 要求恰好两个结果、两次实际执行、全部 controlled-valid，repeat 集合严格为 `{1,2}`；`not_run_calls` 不为负 | VERIFIED（离线），最终复核关闭 |

最终审查者对相邻畸形 action key/ref、decision gap 和 specialist target 做了 28 组变异复跑，未再发现评分器崩溃或“运行接纳但仍有非法引用”。最后确认重复 repeat 与额外失败执行均不再产生 VERIFIED 假阳性，正常双次正例仍通过。

## 实验重分析独立复核

独立复核从原始 `results.json` 和三份 `provider_outputs.json` 重算指标，并核对 response ID、attempt ID、usage、elapsed、finish reason、模型 ID 和 SHA-256：

- A：2 次有效 POST，Provider Schema 2/2，Runtime 0/2；A2 的 24 字符重复率为 0.505658。
- B：1 次有效 POST，Provider Schema 和候选 Runtime 通过；1 个调用级语义警示，明细为 `action="调"` 和 `rationale="左"` 两条；预算校准保护失败。
- C/D：0 POST，保持 NOT_RUN。
- 合计 3 POST，输入 30,136、输出 13,263、总 43,399 tokens。
- 四个条件的 `chair_component_pass` 均为 false；没有把离线重分析写成新执行。

重分析保留原错误汇总和原始 Provider 回执，不回填原实验的精确逐文件源码。最终重分析只刷新重分析时的源码 manifest，`provider_model_posts=0`。

## 最终测试与关闭结论

最终提交代码上执行：

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. workspace/.venvs/v10_1_regression/bin/python \
  -m pytest -q -p no:cacheprovider mdt_v10/tests mdt_v10_multi/tests
```

结果：**461 passed in 72.14s**。原始输出见 `chair_stability_full_regression_20261203.txt`。

最终独立关闭结论：**P0 = 0，P1 = 0，P2 = 0**（限本轮已审查的离线范围）。

## 未关闭的验证边界

- 新接口 Flash 只有 B1 一次真实调用，且存在文本退化和预算校准失败；B2 NOT_RUN。
- 精确 `deepseek-v4.1-pro` 未在 `/models` 中列出，Pro 两臂 NOT_RUN；不得以其他型号替代。
- 本轮没有第三次完整 MDT E2E、Final Chair、Evidence Auditor 或发布；新版本组合仍 IMPLEMENTED BUT NOT FULLY VERIFIED。
- 未来实验输入预留改为 UTF-8 bytes + 2,048，尚未在线复验，也不是 token 数学保证。
- 合成临床内容一致性及真实医生验收均为 REQUIRES CLINICAL REVIEW / NOT_RUN。
