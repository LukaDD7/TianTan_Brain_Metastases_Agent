# Track B.1 中文 PI 审阅索引

**REQUIRES CLINICAL REVIEW** · 正式 Evidence Auditor 审核待完成

- 历史失败、原答位置及正确行为。 [失败案例登记](FAILURE_CASE_REGISTRY.md)
- 实发 Prompt 与 P/E/S 契约，以及各轮改动动机。 [Prompt 与交接审计](PROMPT_AUDIT.md)
- 十项测试判分标准和机器可读定义。 [语义回归集](SEMANTIC_REGRESSION_SUITE.md) · [用例定义](cases.json)
- 回放与判分台账。每条记录包括阶段、对照臂、Prompt 指纹、Provider 及引用结果。状态 `not_reviewed` 表示该条尚无人工源文对照结论。 [机器台账](semantic_results.jsonl)
- 按工程、语义、引用和留出例报告的验收状态。 [PI 审阅报告](PI_REVIEW_REPORT_CN.md)

## 完整 System Prompt

[影像](../../../mdt_clean_core/imaging_prompt.md) · [原发肿瘤内科](../../../mdt_clean_core/primary_oncology_prompt.md) · [分子病理](../../../mdt_clean_core/molecular_pathology_prompt.md) · [神外](../../../mdt_clean_core/neurosurgery_prompt.md) · [放疗](../../../mdt_clean_core/radiation_prompt.md) · [肿瘤药学](../../../mdt_clean_core/oncology_pharmacy_prompt.md) · [主席](../../../mdt_clean_core/chair_prompt.md)

```sh
git diff f39c9b0c1b73ffc7a77a137c0fb526200f3ae711 -- 'mdt_clean_core/*_prompt.md'
```

## 查询私有原件

授权本地环境的 `workspace/traces/mdt_clean_core_track_b.GAfiDozp/INDEX.md` 链接 R2、Track B 的真实请求与原答、历史模型与 Prompt 对照、预载对照、九组 P/E/S 对照和主席定点复测。原件保留原目录和完整文件。

台账的 `artifact_directory` 相对于本地 `workspace/traces/`。角色目录的 `baseline_system.md`、`candidate_system.md`、`frozen_user.json`、`comparison.json` 保存成对输入。其下每个对照臂的 `trace.jsonl` 保存实发和 Provider 回执，`environment.json` 保存送达来源与读取记录，`result.json` 保存语义正文和绑定结果，`analysis.md` 是用于定位行号的交付正文。每个判断可沿台账的 `analysis_lines` 和 `original_anchors` 返查。 [回放脚本](run_semantic_pairs.py)

当前 Prompt 对应八组专科对照。第 19 批包含留出影像和开发分子病理，第 22 批包含开发内科、两例神外、两例药学和留出放疗。八对均有完整的 Provider 回执及正文，并已与当前 Prompt 逐字核对。

专科核心门禁仍有实质错误。主席输入已存入本地 `workspace/traces/mdt_clean_core_track_b1_chair_prepared/`，尚未发送。两例完整七角色会诊仍待前置验收通过。
