---
name: oncokb-query
description: OncoKB molecular evidence lookup. Use only for explicit molecular results such as mutations, fusions, amplifications, deletions, or resistance alterations.
---

# OncoKB Query

Query only explicit biomarkers. If no molecular result is present, report
testing need and uncertainty rather than searching repeatedly.

Call pattern:

`oncokb_query_skill(gene=<HUGO>, alteration=<patient-report wording>, tumor_type=<clinical diagnosis>)`

Use clinical tumor type names, not internal corpus ids. Prefer:

- `Lung Adenocarcinoma`
- `Non-Small Cell Lung Cancer`
- `Colorectal Cancer`
- `Melanoma`
- `Glioma`
- `Breast Cancer`

Only use `alteration_type` when the report clearly states a category that the
parser may otherwise misread, for example:

- `alteration_type="cna"` for explicit amplification/deletion/loss/gain.
- `alteration_type="fusion"` for explicit fusion/rearrangement/translocation.

If the tool returns an empty positive-evidence surface, do not convert it into
an OncoKB-supported drug claim. Preserve the result as a limitation and suggest
current molecular retesting when clinically relevant.

Official/API reference for blocked queries:

`/skills/oncokb_query_skill/reference/oncokb_api_query_reference.md`

For command details, read `/skills/oncokb_query_skill/SKILL.md`.
