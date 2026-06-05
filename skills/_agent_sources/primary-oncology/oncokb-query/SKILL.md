---
name: oncokb-query
description: "OncoKB molecular evidence lookup returning oncogenicity, therapy/resistance levels when present, drug options when present, and typed empty-result reasons. Use for explicit mutations, fusions, and copy-number alterations; never infer levels from memory."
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

Read the result in two layers:

- `api_status` tells you whether the live OncoKB API was called and returned a
  parseable payload: `success`, `not_called`, or `error`.
- `annotation_status` / `result_class` tells you what OncoKB actually returned:
  - `therapeutic_annotation`: levels or therapy options are present and may
    support treatment-level OncoKB claims.
  - `biological_annotation_only`: oncogenicity/effect is present, but no drug
    level/options; cite only biology, not therapy.
  - `no_oncokb_annotation`: API returned no non-unknown annotation; this is a
    query limitation, not proof that no treatment exists.

Do not treat `status=success` alone as a positive clinical hit. If there are no
`therapy_options`, `highest_sensitive_level`, or `highest_resistance_level`,
inspect `attempted_queries` and report the limitation.

Never query IHC-only or receptor-status findings as OncoKB alterations: ER/PR
positivity, MMR protein staining, MSS, or HER2 IHC 1+/2+/3+. Query ERBB2 only
when FISH/ISH/NGS explicitly reports amplification, mutation, gain, deletion,
or another molecular alteration.

For post-TKI progression, resistance interpretation, endpoint family, or
alteration naming questions, read:

`/skills/oncokb_query_skill/reference/oncokb_api_query_reference.md`

Full protocol: `/skills/oncokb_query_skill/SKILL.md`
