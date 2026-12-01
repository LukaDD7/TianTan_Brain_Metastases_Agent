# V10.1 多专科 MDT 材料

| 文件 | 用途 |
| --- | --- |
| [实施契约](../../TTBM_V10_1_MULTI_SPECIALIST_CONTRACT.md) | 医院要求、独立阶段、专科职责、最小数据契约、失败与安全出口 |
| [功能迁移矩阵](MIGRATION_MATRIX.md) | V9 临床能力、V10.0 现状、各科在 V10.1 的保留方式及历史执行依据 |
| [证据与执行计划](EVIDENCE_AND_EXECUTION.md) | 工具迁移、共享证据、配置上限和预期代码路径 |
| [实施与验证记录](IMPLEMENTATION_RECEIPT.md) | 各阶段交付、实际 smoke、预算恢复及 V10.0 初步对照 |
| [三版本评测方案](EVALUATION.md) | V9/V10.0/V10.1 历史及受控对照、REQ-01/02、Reviewer 配对和盲评 |
| [V10.0 离线研究汇总](../v10/CLINICAL_CAPABILITY_OFFLINE_REVIEW.md) · [V10.0 受控实验](../v10/CLINICAL_CAPABILITY_PROTOCOL.md) | 已完成的离线核验和待运行的 E1–E3 实验 |
| [V10.0 本地材料索引](../v10/CLINICAL_CAPABILITY_MATERIALS.md) | 给授权医生和研究协调者的本地材料入口 |

## V10.1 独立入口

V10.1 通过 Boyue 分别执行六个临床专科、MDT 主席与 Evidence Auditor。各阶段共享只追加的证据注册表，主席请求前冻结 P/E。常规完整执行为九次逻辑调用。一次整体修订与重审最多增加两次逻辑调用。阶段结构重试和可选药学变更核对都占用同一全局配额，单病例最多 22 次模型请求、40 次工具操作，其中 HTTP 最多 16 次。

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m mdt_v10_multi \
  --file <授权病例文本> --out <授权本地目录> --external-tools pubmed label oncokb
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m pytest -q mdt_v10_multi/tests mdt_v10/tests
```

Boyue 使用 `BOYU_API_BASE` 和 `BOYU_API_KEY`。外部取证按上行显式启用，OncoKB 读取 `ONCOKB_API_KEY`。本地可使用 `--guideline-manifest` 指定授权指南目录。已知历史决策时点和证据截止可分别提供 `--clinical-as-of` 与 `--knowledge-cutoff`。默认使用仓库 V10.0 指南 manifest、Flash 与 low 推理配置。这里的测试使用合成病例和受控 HTTP 替身。

`report.md` 与 `report.json` 是默认报告。退出码 `0` 对应 `complete`，`2` 对应 `restricted` 或 `incomplete`，`1` 对应输入、写盘或其他工程失败。`drafts/` 保留主席稿、各自独立审核及授权研究稿。`execution.json`、`roles/` 和 `sources/` 保存请求、角色和来源记录。真实病例、报告与调用原文只保存在授权目录。
