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

Read the output in two layers:

- `api_status` tells you whether the live OncoKB API was called and returned a
  parseable payload: `success`, `not_called`, or `error`.
- `annotation_status` / `result_class` tells you what OncoKB actually returned
  for the biomarker:
  - `therapeutic_annotation`: levels or therapy options are present and may
    support treatment-level OncoKB claims.
  - `biological_annotation_only`: oncogenicity/effect is present, but no drug
    level/options; cite only biology, not therapy.
  - `no_oncokb_annotation`: API returned no non-unknown annotation; this is a
    query limitation, not proof that no treatment exists.

Do not treat `status=success` alone as a positive clinical hit.

Never query IHC-only or receptor-status findings as OncoKB alterations: ER/PR
positivity, MMR protein staining, MSS, or HER2 IHC 1+/2+/3+. Query ERBB2 only
when FISH/ISH/NGS explicitly reports amplification, mutation, gain, deletion,
or another molecular alteration.

Official/API reference for blocked queries:

`/skills/oncokb_query_skill/reference/oncokb_api_query_reference.md`

For command details, read `/skills/oncokb_query_skill/SKILL.md`.
