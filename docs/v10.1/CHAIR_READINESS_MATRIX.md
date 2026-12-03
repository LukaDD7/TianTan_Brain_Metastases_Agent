# V10.1 Chair Readiness Gate 设计与测试

## 决策边界

Final MDT Synthesis 是 Runtime 的确定性编排决定，不由 Chair 自行宣布。`assess_chair_readiness()` 以本次运行的六科记录、实际药学目标和 checks 为输入；`Run.execute()` 只有在 `final_ready=true` 时选择 Final。`allow_provisional_synthesis=false` 可配置为 Final-only，此时门禁失败不会调用 Chair 或 Auditor。

临床必需角色保持不变：Imaging、Primary Oncology、Molecular Pathology、Neurosurgery、Radiation、Oncology Pharmacy；Prepare 和 Evidence Auditor 也保留。非药学专科的 `not_applicable` 只有在本次 `authorized_not_applicable_roles` 显式授权时才可能通过；药学只有在没有实际目标时才可自行 NA。哪些专科临床上允许 NA 仍是 **REQUIRES CLINICAL REVIEW** 的配置事项，不是工程默认值。

## 状态矩阵

| 上游状态 | Final Ready | 可用路径 | 公开决策 |
|---|---|---|---|
| 六科 completed、完整且无隔离；药学目标逐一有 check | 是 | Final Chair → Auditor → 条件修订/重审 | 仍需独审匹配和全部发布安全检查 |
| 一个或多个必需专科 missing / failed / not_attempted | 否 | Provisional；Final-only 则跳过 Chair | `decision=null` |
| 同科重复记录或记录与意见状态不一致 | 否 | 同上 | 不发布 |
| completed 但 `candidate_integrity=partial` 或有 isolated items | 否 | 同上 | 不发布 |
| 授权 NA 且交接完整 | 可作为 Final 的例外 | Final | NA 不是阴性临床意见；仍需独审 |
| 授权 NA 但 partial / isolated | 否 | Provisional 或跳过 | 不发布 |
| 药学 NA 且无实际目标 | 是 | Final | 保留无目标范围说明 |
| 药学 NA 但存在实际目标 | 否 | Provisional 或跳过 | 不发布 |
| 药学 completed 但任一目标缺 check | 否 | Provisional 或跳过 | 不发布 |

Provisional 输入明确包含 `synthesis_mode=provisional` 和 `missing_opinions`。它只形成科研/工程中间整理，不形成完整 MDT 决策或临床批准；缺席专科不被解释成“无异常”。没有有效 Chair 稿时 Auditor 记录 not_attempted，不以空 findings 冒充独审。

## 失败关闭与稿件配对

- 直接调用 `Run.chair(..., synthesis_mode='final')` 也必须提供通过的 readiness；缺失或不通过会在 Provider dispatch 前拒绝。
- `finalize()` 缺少 readiness 时默认 `final_ready=false`；缺少 Prepare 记录同样按 incomplete，而不是默认健康。
- Auditor 失败或预算失败产生 `review_status=unavailable` / 相应未完成状态，`findings` 不会被变成合法空审核。
- 发布要求选中稿、同 run 审核、draft hash、审核 stage 和完成调用索引一致。修订重审失败回退到与初审匹配的原稿，不能把旧审核配给新稿。

## 验证证据

合成测试覆盖六科完整、单/多专科失败、重复、缺失、不一致、partial、isolated、授权/未授权 NA、药学无目标/有目标/核对缺失，以及 Final-only 和 Provisional 分流。独立 Orchestration & Safety Auditor 发现“授权 NA 提前 continue 绕过 partial/isolated”的 P1；新增组合反例先失败后通过，原审查者已关闭该发现，并注入验证 Final-only 下 Chair/Auditor 均未调用。

最终全量回归回执见 `receipts/chair_stability_full_regression_20261203.txt`。以上证明离线门禁与发布路径，**不等于本轮已完成真实完整 MDT E2E**。
