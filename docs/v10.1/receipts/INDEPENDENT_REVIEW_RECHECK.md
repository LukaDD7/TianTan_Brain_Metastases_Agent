# 独立 Reviewer 定点复核原文

复核结论：**P1-1、P1-3 的原始反例已关闭；P1-2、P2-1、P2-2 仍有明确残余，不能标为完全 VERIFIED。**

- **P1-1 — VERIFIED（核心反例），但验收脚本未同步**
  - 下游输入预留已使用各阶段实际 `input_limit()`：`mdt_v10_multi/budget.py:386-389`；条件恢复统一经过 governed capacity 检查：`mdt_v10_multi/budget.py:593-609`。
  - 原 50,000 input-cap 反例现在会在 preflight 被拒绝；离线重放得到 `input_tokens` 缺口 211,120，与 `docs/v10.1/receipts/real_synthetic_final_review_replay.json:50-55` 一致。新增覆盖见 `mdt_v10_multi/tests/test_budget_governor.py:265-283`。
  - 实际派发仍按估计输入预留，而非按最大上下文预留：`mdt_v10_multi/budget.py:728-771`；实际用量结算后再次检查容量：`mdt_v10_multi/budget.py:696-726`。本轮未发现预算绕过，属于失败关闭。
  - **集成阻断**：`scripts/v10_1_real_synthetic_e2e.py:32-40` 仍使用旧 cap。纯内存 preflight 显示：
    - 首次配置需 input 1,172,736 / total 1,664,256，超过 725,000 / 1,225,000，缺口分别为 447,736 / 439,256。
    - 第二次配置需 input 1,460,736 / total 2,148,864，超过 865,000 / 1,555,000，缺口分别为 595,736 / 593,864。
    - 两者都会在首个 Provider POST 前被 `mdt_v10_multi/pipeline.py:828-831` 拒绝。

- **P1-2 — IMPLEMENTED BUT NOT FULLY VERIFIED**
  - 仅含 `p_refs` 的 episode 已确定拒绝，合法治疗线可接纳：`mdt_v10_multi/models.py:178-191`；测试见 `mdt_v10_multi/tests/test_semantic_contract.py:98-105`。
  - 冻结历史答复重放仍拒绝：32 个 episode 中识别出 24 个 reference-only 条目；整个输出失败关闭，没有静默丢弃其他有效条目。
  - **残余绕过**：纯内存校验确认 `treatment_line="   "` 和 `administration_dates_as_reported=[""]` 都被接纳。当前 truthiness 检查尚未保证内容非空白，因此“必须有临床内容”的不变量只部分实现。

- **P1-3 — VERIFIED（原始安全反例），历史档案需显式迁移**
  - `entry_kind` 是首答必填枚举：`mdt_v10_multi/models.py:241-243`，并已进入 wire 映射：`mdt_v10_multi/fields.py:38-40`。缺失拒绝、两种显式分类及定点修复测试见 `mdt_v10_multi/tests/test_semantic_contract.py:108-131`。
  - 内存探针确认：缺失字段只生成对应 `entry_kind` 的 `edit_1`；越权修改 `limitations` 被拒绝；原始答复不变；有效 medication sibling、非目标 finding 和 limitation 均保留。
  - `information_gap` 不生成药物核对目标，但会进入药学限制：`mdt_v10_multi/pharmacy.py:73-90`；完整工作流测试还确认主席上下文保留该缺口：`mdt_v10_multi/tests/test_workflow_failures.py:310-328`。
  - 旧药学 output 缺少该字段时会失败关闭。通用历史加载器 `scripts/v10_1_replay_interface.py:61-70` 没有自动迁移；`scratch/replay_final_review_findings.py:35-40` 是显式构造的语义更正，不是透明兼容。若需重放旧档案，必须经过授权迁移和临床复核。
  - 程序不能证明模型的药品/缺口语义分类正确；错误分类仍依赖主席、独审和人工复核。

- **P2-1 — IMPLEMENTED BUT NOT FULLY VERIFIED**
  - 原 `cap=1536` 反例已修复：`can_reserve(("revise","re_review"))` 为 true，实际 `revise` 也能预留；新增顺序派发测试见 `mdt_v10_multi/tests/test_budget_governor.py:286-294`。
  - **新反例仍成立**：`cap=1024` 时 `can_reserve()` 返回 true，但实际 `revise` 派发抛出 `BudgetExhausted: {"output_tokens": 512}`。
  - 原因是预检把两个条件阶段合并后一次性消费恢复池，而实际 `revise` 还同时保留下游 `re_review` 和剩余恢复容量。该不一致会失败关闭，不会超预算放行，但预检与派发尚不等价。

- **P2-2 — IMPLEMENTED BUT NOT FULLY VERIFIED**
  - 逐文件 SHA-256 已实现：`mdt_v10_multi/pipeline.py:64-68,173-175`，governed `run_manifest.json` 会保存映射：`mdt_v10_multi/pipeline.py:821-826`。
  - 测试只验证相对路径和 64 字符哈希形状：`mdt_v10_multi/tests/test_budget_governor.py:164-167`。
  - 哈希可定位差异，**不能单独重建未提交源码内容**；仍需干净 commit 或授权源码归档。逐文件映射目前也只进入 governed manifest，legacy observe 的 `execution.json` 仍只有聚合 `source_sha256`：`mdt_v10_multi/pipeline.py:240-243`。

本轮未修改任何文件、未联网、未启动真实工作流，也未复跑会写临时目录的 pytest。执行了纯内存契约/预算探针，并以无输出参数运行离线 `scratch/replay_final_review_findings.py`；结果与现有 JSON 回执一致。该回执明确为 `online_requests: 0`，药学更正使用硬编码索引且标记 `REQUIRES CLINICAL REVIEW`，不能作为真实 Boyue 或临床有效性通过证据。
