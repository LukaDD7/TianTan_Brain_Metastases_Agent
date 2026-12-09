# Track C 中文 PI 审阅索引

**REQUIRES CLINICAL REVIEW** · 医生独立验收待完成

- 对照结果、临床纠错实例及剩余问题。 [PI 审阅报告](PI_REVIEW_REPORT_CN.md)
- 专科诊断的冻结输入、原子问题及临床对象处理方式。 [诊断运行脚本](run_probes.py)
- 独立审核的专业任务与一次补查、修订、重审入口。 [Auditor System Prompt](../../../mdt_clean_core/auditor_prompt.md) · [运行与回放](../../../mdt_clean_core/review.py)

## 授权本地目录

下表相对于项目根目录的 `workspace/traces/`。在授权工作区打开报告和原始回执。真实病例及其审核材料留在本地。

| 目录 | 阅读入口 |
| --- | --- |
| `mdt_clean_core_track_b.GAfiDozp/` | `INDEX.md` 为 B 历史原包入口。开发例的授权 P/E 为 `enriched-development/manifest.json`，审核用原稿为 `mdt-development-2/report.md` |
| `mdt_clean_core_track_b1_roles_22/` | C1 所用冻结输入及 B.1 DeepSeek Pro 对照原答 |
| `mdt_clean_core_track_b1_chair_prepared/` | 两例历史 P/E/S 与主席配对的冻结输入 |
| `mdt_clean_core_track_c_chair/` | `development-chair/` 与 `holdout-chair/`，各含 baseline、candidate、System Prompt、冻结输入和比较回执 |
| `mdt_clean_core_track_c_probes/`、`mdt_clean_core_track_c_probes_retry/` | `results.jsonl`、每项角色的实际请求、Provider 回执、送达来源及正文 |
| `mdt_clean_core_track_c_model_discovery.json`、`mdt_clean_core_track_c_model_smoke.jsonl` | Provider 模型可用性和实发探测 |
| `mdt_clean_core_track_c_e2e_development/` | `report.md`、`system.json` 和七个角色的请求与回执 |
| `mdt_clean_core_track_c_e2e_H2/`、`mdt_clean_core_track_c_e2e_H2_repeat/` | 授权病例首轮与全轮复验。两份 `report.md` 和本地 `mdt_clean_core_track_c_H2_review.local.md` |
| `mdt_clean_core_track_c_review_development/` | Kimi Pro 审核尝试及传输失败 |
| `mdt_clean_core_track_c_review_deepseek/`、`mdt_clean_core_track_c_review_drug/` | `review.md`、`review.json`、初审、专科补查、修订主席正文、修订报告及同稿复审 |
| `mdt_clean_core_track_c_review_action/`、`mdt_clean_core_track_c_review_action_repeat/` | 按单项行动重核的两次传输失败，保留实际送达状态 |
| `mdt_clean_core_track_c_public_evidence/` | PubMed 实际返回的 ASTRO 摘要及题录回执 |

角色目录的 `trace.jsonl` 含实际请求、Provider 原始响应、传输异常与工具回执。`analysis.md` 是可按行审阅的交付正文。`environment.json` 和 `result.json` 分别记录 R0 来源读取和引用绑定结果。部分交付保留已收到的正文、缺节与原因。

## 回放与审核

从仓库根目录运行。以下两条为离线回放，使用原始授权清单及保存的回执。

```sh
export PYTHONPATH=.
trace=workspace/traces
archive="$trace/mdt_clean_core_track_b.GAfiDozp"
manifest="$archive/enriched-development/manifest.json"
python -m mdt_clean_core.mdt "$manifest" \
  --replay "$trace/mdt_clean_core_track_c_e2e_development"
python -m mdt_clean_core.review "$manifest" "$archive/mdt-development-2" \
  --replay "$trace/mdt_clean_core_track_c_review_deepseek"
python docs/clean-core/c/run_probes.py "$trace" "$archive" \
  "$trace/mdt_clean_core_track_c_probes" --verify
```

实发入口为 `python -m mdt_clean_core.review --help`。原稿需有相配的 `system.json`、各角色回执和授权清单。Auditor 默认为 DeepSeek Pro、Thinking enabled、证据目录配 R0 搜索及原文读取。按已授权材料选择目录读取或预先交付正文。需要修订时显式指定 `--revision-model`，可按审核问题用 `--verify-role` 指定补查专科。当前一次完整修订以正常交付的发现正文为起点。操作者可以先单独运行审核，再决定是否开启修订实验。

同稿回执分别记录拟审报告摘要和实际形成可用复审正文的报告摘要。模型未交付可用正文时保留请求与失败状态，原始报告仍可查。完整复审的发现写入本地索引。医院报告仍包含六科原答与主席正文，修订如改变其中的观点，应在主席正文说明采纳或分歧。
