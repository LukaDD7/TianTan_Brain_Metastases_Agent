# V10.1 多专科 MDT 材料

| 文件 | 用途 |
| --- | --- |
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

研发默认 `--budget-mode observe`。病例累计 Token、请求次数、取证次数和耗时保存在台账，越过原阈值时告警并继续。模型按串行请求运行，每次受网络请求期限和网关实际边界约束。UTF‑8 字节诊断值与 Provider 返回的 Token 分别记录，`--context-window-tokens` 在观察模式用于实际用量的告警参考。可用 `--budget-mode bounded` 恢复累计预算和阶段配额；`governed` 在物理 POST 前执行全局预留、必需下游和共享恢复池检查，并保存 `budget_preflight.json` 与 `budget_trace.json`。默认观察/governed 模式向 Flash 请求最多 32,768 个输出 Token，单请求期限 480 秒，可分别用 `--max-output-tokens` 和 `--request-timeout-seconds` 设置。

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m mdt_v10_multi \
  --file <授权病例文本> --out <授权本地目录> --external-tools pubmed label oncokb
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m pytest -q mdt_v10_multi/tests mdt_v10/tests
```

Boyue 使用 `BOYU_API_BASE` 和 `BOYU_API_KEY`。外部取证按上行显式启用，OncoKB 读取 `ONCOKB_API_KEY`。本地可使用 `--guideline-manifest` 指定授权指南目录。已知历史决策时点和证据截止可分别提供 `--clinical-as-of` 与 `--knowledge-cutoff`。默认使用仓库 V10.0 指南 manifest、Flash 与 low 推理配置。这里的测试使用合成病例和受控 HTTP 替身。

`report.md` 与 `report.json` 是默认报告。退出码 `0` 对应 `complete`，`2` 对应 `restricted` 或 `incomplete`，`1` 对应输入、写盘或其他工程失败。前台运行可按 Ctrl+C 取消，退出码 `130`，已落盘材料和执行台账保留。`drafts/` 保留主席稿、各自独立审核及授权研究稿。`execution.json`、`roles/` 和 `sources/` 保存请求、角色和来源记录。真实病例、报告与调用原文只保存在授权目录。
