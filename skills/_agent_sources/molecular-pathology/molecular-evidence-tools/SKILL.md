---
name: molecular-evidence-tools
description: SOP for deterministic molecular evidence tool order: OncoKB, drug label, ClinicalTrials.gov, then PubMed fallback.
---

# Molecular Evidence Tools SOP

Tool order:

1. `oncokb_query_skill` once per explicit non-negative biomarker.
2. `drug_label_lookup_skill` once per candidate drug.
3. `clinical_trials_search_skill` for investigational options.
4. `pubmed_search_skill` only for unresolved evidence gaps or latest literature.

Never use filesystem reads for these evidence classes.

OncoKB progressive disclosure:

- If tumor type, alteration format, endpoint family, or post-TKI resistance
  interpretation is uncertain, read
  `/skills/oncokb_query_skill/reference/oncokb_api_query_reference.md`.
- Pass clinical tumor types, not local corpus ids. For example, use `Lung
  Adenocarcinoma` or `Non-Small Cell Lung Cancer`, not `nsclc_oncogene`.
- If `oncokb_query_skill` returns `status=success` but no
  `therapy_options`/level fields, inspect `attempted_queries` and do not turn
  the empty result into a positive OncoKB-supported treatment claim.
