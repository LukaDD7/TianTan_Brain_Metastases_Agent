---
name: oncokb-query
description: "Deterministic OncoKB database lookup returning oncogenicity, evidence level (1–4/R1–R2), approved drugs, and resistance profiles. MUST be called for every identified biomarker — never infer evidence level from training data."
---

Query OncoKB for every explicit molecular finding (mutation, fusion, CNA) in the patient record.
Do not infer evidence levels, drug approvals, or resistance profiles from training data.

Call pattern:

`oncokb_query_skill(gene=<HUGO>, alteration=<patient-report wording>, tumor_type=<clinical diagnosis>)`

Good tumor_type values:

- `Lung Adenocarcinoma`
- `Non-Small Cell Lung Cancer`
- `Colorectal Cancer`
- `Melanoma`
- `Breast Cancer`

Bad tumor_type values:

- `nsclc_oncogene`
- `cns_general`
- local guideline corpus ids

If the result is `status=success` but has no `therapy_options`,
`highest_sensitive_level`, or `highest_resistance_level`, do not call it a
positive OncoKB treatment result. Inspect `attempted_queries` and report the
limitation.

For post-TKI progression, resistance interpretation, endpoint family, or
alteration naming questions, read:

`/skills/oncokb_query_skill/reference/oncokb_api_query_reference.md`

Full protocol: `/skills/oncokb_query_skill/SKILL.md`
