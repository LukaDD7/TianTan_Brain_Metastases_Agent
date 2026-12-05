# V10.1 多专科 MDT 材料

| 文件 | 用途 |
| --- | --- |
| [V10.1 临床可靠性迭代](CLINICAL_RELIABILITY_CN.md) | 证据与药学修复、真实病例结果、同稿闭环及科研稿索引 |
| [V10.1 开发运行与真实复验](DEVELOPMENT_LOOP_CN.md) | 接口诊断、合成交接、修复和验收状态 |
| [实施契约](../../TTBM_V10_1_MULTI_SPECIALIST_CONTRACT.md) | 医院要求、独立阶段、专科职责、最小数据契约、失败与安全出口 |
| [功能迁移矩阵](MIGRATION_MATRIX.md) | V9 临床能力、V10.0 现状、各科在 V10.1 的保留方式及历史执行依据 |
| [证据与执行计划](EVIDENCE_AND_EXECUTION.md) | 工具迁移、共享证据、配置上限和预期代码路径 |
| [实施与验证记录](IMPLEMENTATION_RECEIPT.md) | 各阶段交付、实际 smoke、预算恢复及 V10.0 初步对照 |
| [历史资源画像](HISTORICAL_RUNTIME_PROFILE.md) · [预算架构](BUDGET_ARCHITECTURE.md) | 历史逐请求统计、预算调用链、governed 预留与结算 |
| [本轮中文综合报告](DELIVERY_REPORT_CN.md) · [真实合成 E2E](REAL_PROVIDER_E2E_REPORT.md) · [接口发现](RUNTIME_INTERFACE_FINDINGS.md) | 两次 Boyue 合成运行的实际消耗、17 项结论、未完成闭环、定点修复与临床限制 |
| [临床决策完整性复验](CLINICAL_DECISION_INTEGRITY.md) | 主席行动、定点修订、药学范围、专科纠错、真实组件诊断与正式复验 |
| [三版本评测方案](EVALUATION.md) | V9/V10.0/V10.1 历史及受控对照、REQ-01/02、Reviewer 配对和盲评 |
| [V10.0 离线研究汇总](../v10/CLINICAL_CAPABILITY_OFFLINE_REVIEW.md) · [V10.0 受控实验](../v10/CLINICAL_CAPABILITY_PROTOCOL.md) | 已完成的离线核验和待运行的 E1–E3 实验 |
| [V10.0 本地材料索引](../v10/CLINICAL_CAPABILITY_MATERIALS.md) | 给授权医生和研究协调者的本地材料入口 |

## V10.1 独立入口

V10.1 通过 Boyue 独立执行 Prepare、六个临床专科、MDT 主席与 Evidence Auditor。各阶段共享只追加的证据注册表，主席请求前冻结 P/E。每个阶段最多一次诊断性结构重试，药学变更核对、报告整体修订和重审各最多一轮。

开发入口默认观察模式。直接运行和重试以本次请求期限、实际传输错误和 Provider 限制为准。累计用量和过去执行中的未知结果只供观察。显式选用 `--budget-mode bounded` 或 `governed` 可复现历史研究流程。

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m mdt_v10_multi \
  -f "$case_path" --out workspace/traces/dev
```

将 `case_path` 设为授权合成病例原文路径。Boyue 使用 `BOYU_API_BASE` 和 `BOYU_API_KEY`。默认模型为 `deepseek-v4.1-flash`，可通过 `--model deepseek-v4-pro` 切换。观察模式初次请求采用 Provider 的输出设置。收到 `length` 时，有限重生成可显式请求更高的输出上限。可用 `--max-output-tokens` 固定上限，用 `--request-timeout-seconds` 指定单请求时限。需要外部取证时显式提供 `--external-tools pubmed label oncokb`，OncoKB 使用 `ONCOKB_API_KEY`。本地可提供 `--guideline-manifest`、`--clinical-as-of` 和 `--knowledge-cutoff`。

在同一条命令后添加以下选项即可定点运行。

| 选项 | 执行方式 |
| --- | --- |
| `--stage neurosurgery` | 单独调用神外，以本次原始 P 和本地取证为依据。 |
| `--stage neurosurgery --reuse "$run_dir"` | 复用同一病例的前序记录，重新调用神外。把 `run_dir` 指向包含 `execution.json` 的运行目录。 |
| `--from-stage radiation --reuse "$run_dir"` | 从放疗开始完成后续阶段，标记为 `continued`。 |
| `--stage primary_oncology --replay "$run_dir"` | 将保存的原始首答交给当前校验器，记录 Schema 是否相同。离线回放产生零次 Provider 调用。 |
| `--stage evidence_auditor --reuse "$run_dir"` | 对已有运行的已接纳稿件发起独立审核。 |
| `--stage revise --reuse "$run_dir"` | 对已有运行中配对的初稿和初审进行修订调试。 |

阶段的 `roles/<stage>/request_1.json` 保存提示、可见上下文和 Wire Schema，`provider_requests.json` 保存实际请求体，`provider_outputs.json` 保存原始响应。接纳、诊断及隔离见 `record.json`、`candidates.json` 和 `recovery.json`。运行来源与哈希见 `execution.json`。

`report.md` 与 `report.json` 是默认报告。退出码 `0` 对应 `complete`，`2` 对应 `restricted` 或 `incomplete`，`1` 对应输入、写盘或其他工程失败。前台运行可按 Ctrl+C 取消，退出码 `130`，已落盘材料和执行台账保留。`drafts/research_review.md` 汇集已取得的专科意见、Chair 行动、来源、未决事项和独立审阅。报告标记 `REQUIRES CLINICAL REVIEW`。病例、报告与调用原文只保存在授权目录。

安装 `mdt_v10_multi/requirements-dev.txt` 中的依赖后可运行本地回归。测试使用合成数据与 HTTP 替身。

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m pytest -q mdt_v10_multi/tests mdt_v10/tests
```
