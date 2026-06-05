---
name: oncokb-query
description: "OncoKB molecular evidence lookup. Use for explicit mutations, fusions, and copy-number alterations. The Python tool owns endpoint selection and normalization; the SA owns clinical extraction and interpretation."
allowed_tools: ["oncokb_query_skill"]
---

# OncoKB Query

Use `oncokb_query_skill` for every explicit non-negative molecular finding when
you need OncoKB oncogenicity, sensitivity/resistance level, or drug options.
Never infer OncoKB levels from memory.

## Progressive Disclosure

If the input format is uncertain, if a query returns `status=success` but no
levels/options, or if the case is post-TKI progression/resistance, read:

`reference/oncokb_api_query_reference.md`

Also available:

- `reference/oncokb_api_info_official_2026-05-14.md` — local copy of the official OncoKB API Info page.
- `reference/oncokb_tool_request_implementation.md` — exact V9 wrapper endpoint mapping and flexible repair parameters.
- `scripts/query_oncokb.py` — older CLI example showing official request shapes; V9 runtime uses the registered Python tool instead.

These references summarize official OncoKB API concepts, endpoint families,
tumor type expectations, clinician-style query examples, and the local wrapper
implementation.

## Normal Call Pattern

Call the Python tool through the LangChain tool interface:

`oncokb_query_skill(gene=<gene>, alteration=<patient-report wording>, tumor_type=<clinical diagnosis>)`

Do not build URLs or JSON payloads yourself. The tool infers:

- protein-change mutation endpoint;
- HGVSg endpoint;
- genomic-change endpoint;
- fusion/structural-variant endpoint;
- copy-number endpoint;
- common report-format normalization and curated alias retries.

Use `alteration_type` only when the report clearly states a category that may be
ambiguous to the parser, for example `alteration_type="cna"` for explicit
copy-number deletion/amplification.

## Flexible Query Repair

If the first call returns no auditable level/options, inspect `attempted_queries`
and call again with clearer official parameters. Do not infer an OncoKB level
from memory.

Allowed simple overrides:

- `endpoint_hint`: `protein_change`, `hgvsg`, `genomic_change`, `fusion`, or `cna`.
- `alteration_candidates`: semicolon- or pipe-separated candidate OncoKB alteration strings.
- `tumor_type_candidates`: semicolon- or pipe-separated OncoTree names/codes to try after the primary tumor type.
- `reference_genome`: `GRCh37` or `GRCh38` when genomic coordinates are used.

Example:

`oncokb_query_skill(gene="EGFR", alteration="exon 19 deletion", tumor_type="Lung Adenocarcinoma", endpoint_hint="protein_change", alteration_candidates="E746_A750del;L747_A750delinsP", tumor_type_candidates="Non-Small Cell Lung Cancer")`

## Input Rules

- `gene`: HUGO gene symbol, e.g. `EGFR`, `KRAS`, `BRAF`, `ERBB2`.
- `alteration`: copy the clinically relevant molecular result as written in the
  pathology/NGS report, e.g. `T790M`, `exon 19 deletion`, `p.Gly12Cys`,
  `CD74-ROS1 fusion`, `MET amplification`.
- `tumor_type`: clinical tumor diagnosis or OncoTree-style type, not an
  internal guideline corpus id.
- IHC-only receptor/protein-expression findings are not OncoKB molecular
  alterations. Do not query ER/PR positivity, MMR protein staining, MSS, or
  HER2 IHC-only results as OncoKB variants. If HER2 is clinically important,
  use disease guidelines/pathology criteria and query OncoKB only when
  FISH/ISH/NGS supports `ERBB2 amplification`, `ERBB2 mutation`, or another
  explicit molecular alteration.

Preferred tumor_type examples:

- `Lung Adenocarcinoma`
- `Non-Small Cell Lung Cancer`
- `Colorectal Cancer`
- `Melanoma`
- `Glioma`
- `Breast Cancer`

Avoid local contexts:

- `nsclc_oncogene`
- `cns_general`
- `colorectal` when `Colorectal Cancer` is available

## Interpretation Rules

Positive treatment evidence must come from actual returned fields:

- `highest_sensitive_level`
- `highest_resistance_level`
- `therapy_options`
- `matched_alteration`
- `oncogenic`
- `mutation_effect`

If `status=success` but `therapy_options` and levels are empty, state that the
tool did not return auditable treatment options/levels for that query. Do not
present that empty result as proof of an OncoKB-supported treatment or as proof
that no treatment exists.

Always cite the actual matched query when normalization or alias fallback was
used. Check `attempted_queries`, `matched_alteration`, `normalization_applied`,
and `alias_applied`.

## Examples

- `oncokb_query_skill(gene="EGFR", alteration="exon 19 deletion", tumor_type="Lung Adenocarcinoma")`
- `oncokb_query_skill(gene="EGFR", alteration="T790M", tumor_type="Non-Small Cell Lung Cancer")`
- `oncokb_query_skill(gene="KRAS", alteration="G12V", tumor_type="Colorectal Cancer")`
- `oncokb_query_skill(gene="BRAF", alteration="BRAF: p.(V600E)", tumor_type="Melanoma")`
- `oncokb_query_skill(gene="ROS1", alteration="CD74-ROS1 fusion", tumor_type="Lung Adenocarcinoma")`
- `oncokb_query_skill(gene="ERBB2", alteration="amplification", tumor_type="Breast Cancer", alteration_type="cna")`
- `oncokb_query_skill(gene="CDKN2A", alteration="deletion", tumor_type="Glioma", alteration_type="cna")`

## CitedClaim Provenance

For every OncoKB-derived claim, preserve replayable provenance:

- `citation`: a human-readable OncoKB source label, for example `OncoKB EGFR exon19del Level 1` or `OncoKB EGFR T790M Level R1`.
- `tool_name`: `oncokb_query_skill`.
- `tool_args`: exactly the call arguments used in this session, including `alteration_type` when not `auto`.
- `source_core_summary`: copy the returned fields that support the claim, such as `highest_sensitive_level`, `highest_resistance_level`, `therapy_options`, `oncogenic`, `mutation_effect`, `matched_alteration`, and relevant `attempted_queries`.
- `verification_method`: `oncokb_api`.

Never cite an OncoKB level from memory. If the API key is missing, the API fails,
or the result has no auditable level/options, write the limitation and recommend
appropriate molecular retesting or expert review rather than inventing a level.
