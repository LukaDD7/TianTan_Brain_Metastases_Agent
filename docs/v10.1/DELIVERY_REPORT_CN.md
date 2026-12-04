# V10.1 Chair Cognitive Redesign 最终交付报告

## 1. 交付结论

本轮已完成 Chair 职责重设计、Ready-to-reason Handoff、Model-facing Schema、Runtime Binding、Semantic Validator、Recovery 接线、离线 R0–R4、实验控制与独立审查。

**VERIFIED：** 最终离线回归为 Chair 实验定向 25 项、V10.1 全量 542 项、V10.0 全量 82 项通过，`git diff --check` 通过。独立 Reviewer 最终确认无 P0/P1/P2 未关闭项。

**真实验收结论：** Chair Component **FAIL / INCOMPLETE**。真实实验只有旧接口 A 的 Flash/Pro 各一次：Flash 原始重复循环并被 Runtime 拒绝，Pro HTTP 400 且无候选；B/C/D 均 **NOT RUN**，完整合成 MDT E2E **NOT RUN**。

**不能得出的结论：** 新接口优于旧接口、投影改善模型、Strict enforcement 已生效、Flash/Pro 稳定性排名、完整 MDT 工程通过、临床有效或医生批准。上述问题均为 UNKNOWN / NOT RUN / REQUIRES CLINICAL REVIEW。

## 2. Git 与冻结边界

- 分支：`v10.1-chair-cognitive-redesign`。
- 任务基线：`ccb339a60c3ba6fb37f36ca7d12b2a15f2d76b57`。
- 真实实验冻结：`2e83b680f9c53ac61f84250c1f9bbdc1ccca6ccf`。
- 冻结后补丁仅处理停止原因归类、对应测试和最终审计/报告；最终本地 commit 与 SHA-256 见讨论包 manifest。
- 真实请求发生后没有新增 Provider 调用；历史原始回执未修改；未 Push。

## 3. 真实用量与停止

| 指标 | 最终值 |
|---|---:|
| 物理 POST（本地记录上限） | 4 / 18 |
| confirmed Provider usage | 18,001 / 250,000 tokens |
| Strict POST / usage | 2 / 1,154 |
| Chair POST / confirmed usage | 2 / 16,847 |
| usage 缺失 | A_pro_1 |
| 含 A_pro 预留的保守口径 | 88,808 |
| 实际总 usage / 费用 | UNKNOWN / UNKNOWN |
| 自动重试 / 修复 / 补发 | 0 / 0 / 0 |

A/Pro HTTP 400 是直接停止事件。历史 NOT_RUN reason 的 response-ID 文案错误已保留并披露；未来运行的分类已修复并离线测试。A/Pro 缺失 usage 不得按零结算。

## 4. 交付文件

### 设计与离线验证

1. `CHAIR_REDESIGN_REPORT_CN.md`
2. `CHAIR_FAILURE_ATTRIBUTION_UPDATED.md`
3. `CHAIR_INPUT_PROJECTION_REPORT.md`
4. `CHAIR_MODEL_FACING_SCHEMA.md`
5. `CHAIR_RUNTIME_BINDING_REPORT.md`
6. `CHAIR_SEMANTIC_VALIDATOR_REPORT.md`

### 真实实验与验收

7. `PROVIDER_STRICT_CAPABILITY_REPORT.md`
8. `REAL_PROVIDER_CONTROLLED_EXPERIMENT.md`
9. `CHAIR_COMPONENT_ACCEPTANCE_REPORT.md`
10. `FULL_MDT_E2E_REPORT.md`（NOT RUN）
11. `INDEPENDENT_REVIEW.md`
12. `DELIVERY_REPORT_CN.md`
13. `CHAIR_FINAL_ACCEPTANCE.json`（机器可读状态）

以上均位于 `docs/v10.1/`。早期 `CHAIR_FAILURE_ANALYSIS.md` 与 `CHAIR_INTERFACE_ROOT_CAUSE_AUDIT.md` 保留作历史根因记录。

### 代码、Prompt 与测试

核心实现位于 `mdt_v10_multi/chair_schema.py`、`chair_assembly.py`、`projection.py`、`semantic.py`、`recovery.py`、`contract.py`、`fields.py`、`pipeline.py`、`interface.py` 与 `prompts/orchestrator.md`。旧对照 Prompt 为 `prompts/orchestrator_legacy.md`。

实验脚本：

- `scripts/v10_1_chair_offline_r0_r4.py`
- `scripts/v10_1_chair_strict_probe.py`
- `scripts/v10_1_chair_controlled_experiment.py`

对应测试在 `mdt_v10_multi/tests/`，完整 diff 和最终测试日志纳入讨论包。

## 5. 原始证据与讨论包

真实证据根目录：

`workspace/traces/v10_1_chair_cognitive_redesign/real_provider_2e83b68/`

讨论包包含最终代码 diff、相关源码、Prompt/Schema/Handoff、报告、冻结 manifest、原始请求与响应、Runtime/evaluation/budget trace、测试日志和逐文件 SHA-256。ZIP 自身的 SHA-256 与最终 HEAD 记录在外置 delivery manifest 中，避免自引用哈希。

不包含 `.env`、凭证、Authorization/Bearer/API key 或真实患者资料；所有新实验均为合成输入。历史真实患者资料未用于本轮新调用。

## 6. 后续门槛

若研究者后续批准新实验，应重新授权预算并至少完成同一新接口条件下每模型两次独立真实调用，再判断 Component 是否通过。Strict D 只有在 enforcement 获得可区分证据后才能启用。Chair Component 未通过前不得自动进入完整 E2E。

即使未来工程层全部通过，仍必须保留六专科、Pharmacy、Evidence Auditor、修订/re-review、Readiness、Provisional/Final 边界和医生临床验收；不得把结构合法或离线测试通过等同于临床正确。
