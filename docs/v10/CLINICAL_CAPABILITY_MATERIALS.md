# V10 临床能力研究材料索引

2026 年 11 月 30 日 · 冻结基准 `cf0c5bee6d5fe31cee78a4aac6656c82018a6d05`

本地根目录为 `workspace/traces/v10_capability_20261130/`。该目录由 Git 忽略，原始运行文件仍在原授权位置。公开仓库文档仅保留研究设计、去标识摘要与路径索引。

| 本地相对路径 | 用途 |
| --- | --- |
| `physicians/index.html` | 医生独立评阅入口。比较甲为四组历史对照。比较乙为六组已保存稿件对照。专项为四例逐条空白验收表，含一例无报告登记。每组可查病例资料和稿件，使用统一安全声明，评阅表可导出本地文本。 |
| `coordinator/index.private.html` | 研究协调入口，含原始产物和证据链接。 |
| `coordinator/requirements.private.html` | 四例共 52 行需求核验、原文依据、研究判定及外部出处。 |
| `coordinator/reviewer.private.html` | 实际配对稿对照、反馈准确性、修订变化与待裁定条目。 |
| `coordinator/sources.private.md` | PubMed 与已存来源的外部核验证据、E3 可迁移边界及医生参与点。 |
| `coordinator/unblind.private.json` | 包内随机顺序至原运行的映射。封存评阅表后解盲。 |
| `coordinator/anchor_verification.private.json` | 验收和 Reviewer 引文校验明细与分母。 |
| `coordinator/experiment_slots.private.json` | 24 个计划组的 P/E、Prepare、Schema、提示校验值与请求预估。未执行槽位全部保留。 |
| `coordinator/timeline_formats.private.json` | E2 两种等信息表达，时间索引值和来源见同目录 TSV。 |
| `coordinator/e3_candidates/index.private.md` | E3 候选证据列表和清单，含公开原文定位、hash、同期缺口和待医生选择。 |
| `coordinator/verification.private.json` | 链接、遮蔽、输入绑定及离线请求验证回执。 |

盲评发放范围为 `physicians/` 整个目录。病例代号在不同包里独立生成。病例及稿件顺序随机化。封存前只看匿名材料，不提供协调侧分析。评阅组织人员按真实病例归组并尽量错开重复材料，避免把同病例、两份历史稿或不同稿件计作独立样本。HTML 用本地浏览器打开即可。

如需从同样的授权存量文件重新生成材料，先保留现有解盲映射及医生导出的记录。在仓库根运行：

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python \
  workspace/traces/v10_capability_20261130/coordinator/stage_experiment_inputs.py
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python \
  workspace/traces/v10_capability_20261130/coordinator/build_private.py
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python \
  workspace/traces/v10_capability_20261130/coordinator/verify_private.py
```

脚本只读取已保存的输入和来源，生成本地 HTML、计划数据及验证回执。桌面和移动宽度已验证表单导出。偏离时间索引值或 E3 候选来源时须更新本地锁定清单再执行实验。正式医生评价结果另行记录。
