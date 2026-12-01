# V10.1 多专科 MDT 材料

| 文件 | 用途 |
| --- | --- |
| [实施契约](../../TTBM_V10_1_MULTI_SPECIALIST_CONTRACT.md) | 医院要求、独立阶段、专科职责、最小数据契约、失败与安全出口 |
| [功能迁移矩阵](MIGRATION_MATRIX.md) | V9 临床能力、V10.0 现状、各科在 V10.1 的保留方式及历史执行依据 |
| [证据与执行计划](EVIDENCE_AND_EXECUTION.md) | 工具迁移、共享证据、配置上限和预期代码路径 |
| [三版本评测方案](EVALUATION.md) | V9/V10.0/V10.1 历史及受控对照、REQ-01/02、Reviewer 配对和盲评 |
| [V10.0 离线研究汇总](../v10/CLINICAL_CAPABILITY_OFFLINE_REVIEW.md) · [V10.0 受控实验](../v10/CLINICAL_CAPABILITY_PROTOCOL.md) | 已完成的离线核验和待运行的 E1–E3 实验 |
| [V10.0 本地材料索引](../v10/CLINICAL_CAPABILITY_MATERIALS.md) | 给授权医生和研究协调者的本地材料入口 |

## V10.1 独立入口

运行使用 Boyue 和八个独立角色。共享证据注册表分阶段取证，主席发出请求前冻结 P/E。临床原文、角色产物和本地 Markdown 保存在授权目录。M2 已以合成用例验证角色证据视图、标签身份、候选交接和报告落盘。

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m mdt_v10_multi --help
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python -m pytest -q mdt_v10_multi/tests mdt_v10/tests
```
