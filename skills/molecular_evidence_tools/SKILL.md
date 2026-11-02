---
name: molecular_evidence_tools
description: "Deterministic API wrappers for molecular oncology evidence. Use for OncoKB variant-drug evidence, DailyMed/openFDA drug label safety disclosures, ClinicalTrials.gov recruiting trials, and PubMed literature lookup. These tools define the deterministic execution layer behind molecular pathology and medical oncology SA reasoning."
---

# Molecular Evidence Tools

Use these tools when a specialist agent needs live, auditable molecular oncology evidence.

## Progressive Disclosure Reference

If an OncoKB query returns empty levels/options, if the tumor type or alteration
format is uncertain, or if the case involves post-TKI resistance, read:

`references/oncokb_api_query_reference.md`

Equivalent copy for the standalone OncoKB skill:
`../oncokb_query_skill/reference/oncokb_api_query_reference.md`

That reference summarizes the official OncoKB API input contract and the
clinician workflow for translating a pathology report into OncoKB query
arguments.

If PubMed evidence is needed, query names are ambiguous, a drug has research
codes, or search results appear too broad/too narrow, read:

`../pubmed_search_skill/SKILL.md`
`../pubmed_search_skill/references/query_examples.md`
`../pubmed_search_skill/references/response_interpretation.md`

## Boundary

- LLM may extract biomarkers, select which candidate drugs require lookup, and synthesize handoff language.
- Tools must provide evidence levels, label safety text, recruiting trial metadata, and PMIDs.
- Do not use filesystem reads for guideline or label evidence.
- Do not use these tools to decide surgery or radiation.

## Tool Order

1. `oncokb_query_skill` for each explicit mutation/fusion/CNA.
2. `drug_label_lookup_skill` for every drug surfaced by OncoKB or considered as a molecularly matched option.
3. `cns_drug_db_skill` when medical oncology needs CNS penetration data for a candidate systemic drug.
4. `pubmed_fetch_pmids_skill(pmids=[...])` to replay PMID pointers returned by local curated databases before treating local values as positive evidence.
5. `clinical_trials_search_skill` for investigational options when standard options exist or are insufficient.
6. `normalize_drug_name_skill` before PubMed/label/CNS lookups for Chinese, brand, research-code, or ambiguous drug names.
7. `pubmed_search_skill(queries=[...], max_results_per_query=...)` for evidence gaps, new trial signals, PK/CNS data, safety context, or failed structured lookups.

## Output Discipline

Return all evidence as JSON. If an API key is missing or a public API has no hit, return a typed error/stop and proceed with uncertainty rather than retrying rephrased queries.

## Biomarker Query Boundary

- Query OncoKB only for explicit non-negative mutations, fusions, copy-number alterations, or clinically positive IHC/FISH/PCR biomarkers.
- HER2/ERBB2 IHC is not a free-text positive trigger:
  - IHC `3+` is positive and may be queried as ERBB2 amplification-like evidence, for example `oncokb_query_skill(gene="ERBB2", alteration="HER-2(3+)", tumor_type="Breast Cancer")`.
  - IHC `0`, `1+`, `-`, `negative`, `阴性`, or `低表达` is not HER2/ERBB2 positive. Do not query OncoKB as an actionable ERBB2 alteration from that result alone.
  - IHC `2+` is equivocal. Query ERBB2 only if the same report states ISH/FISH amplification/positive; otherwise mark confirmatory testing needed.
- Positive-control staining phrases such as `阳性对照(+++)` are assay controls, not patient tumor biomarkers.

## Deterministic Normalization

### Minimal Agent Contract

Agents should normally call:

`oncokb_query_skill(gene=<gene>, alteration=<patient-record wording>, tumor_type=<primary tumor>)`

Do not build URLs, JSON strings, query dicts, encoded parameters, or alternate OncoKB spellings. The Python tool owns those steps.

- `tumor_type` must be the clinical diagnosis or OncoTree-style tumor type, not a local guideline corpus id. Prefer `Lung Adenocarcinoma`, `Non-Small Cell Lung Cancer`, `Colorectal Cancer`, `Melanoma`, `Glioma`, or `Breast Cancer` over internal contexts such as `nsclc_oncogene`, `cns_general`, or `colorectal`.
- When both broad cancer type and histology are known, use the more specific clinical diagnosis. Example: lung adenocarcinoma with EGFR mutation -> `Lung Adenocarcinoma`, not only `NSCLC`.
- OncoKB's mutation endpoint expects standard protein-change strings in `alteration`, for example `V600E`, `L858R`, or `N486_P490del`; do not send natural-language phrases as the final asserted matched alteration.
- `oncokb_query_skill` owns common biomarker normalization and endpoint routing. Agents pass the biomarker as written in the patient record; optional `alteration_type` is only a hint for truly ambiguous copy-number words such as bare `deletion`.
- If the first result has no auditable level/options, inspect `attempted_queries`
  and make one clearer repair call using simple overrides such as
  `endpoint_hint="protein_change"`,
  `alteration_candidates="E746_A750del;L747_A750delinsP"`, or
  `tumor_type_candidates="Non-Small Cell Lung Cancer"`. See
  `../oncokb_query_skill/reference/oncokb_tool_request_implementation.md`.
- Protein-change reports such as `BRAF: p.(V600E)` are normalized to `V600E` before calling `/annotate/mutations/byProteinChange`.
- HGVSg strings such as `7:g.55242465G>A` are routed to `/annotate/mutations/byHGVSg`; genomic-location strings formatted as `chromosome,start,end,referenceAllele,variantAllele` are routed to `/annotate/mutations/byGenomicChange`.
- Fusions are routed to `/annotate/structuralVariants`; copy-number gain/loss/amplification/deletion calls are routed to `/annotate/copyNumberAlterations`.
- EGFR exon 19 deletion clinical aliases (`Del19`, `exon 19 deletion`, `外显子19缺失`) and other validated entries in the local alias table are retried deterministically as OncoKB protein-change forms such as `E746_A750del`.
- The JSON response records `attempted_queries`, `matched_alteration`, `normalization_applied`, and `alias_applied` so citation replay can distinguish simple formatting cleanup from true alias fallback.
- The local deterministic synonym table lives at `skills/molecular_evidence_tools/data/oncokb_variant_aliases.json`. It maps common clinical report strings to OncoKB-compatible protein changes. Agents should read/copy the examples here, not invent aliases.
- OncoKB-compatible protein changes follow HGVS protein-style notation without the `p.` prefix and commonly use one-letter amino-acid codes, for example `V600E`, `G12C`, `R132H`, `E746_A750del`, or `L747_A750delinsP`. Three-letter HGVS protein forms such as `p.Gly12Cys` are converted by Python.
- Broad classes without a specific amino-acid change, such as `BRAF V600 mutation` or `EGFR exon 20 insertion`, are not force-mapped to one variant unless the alias table contains a validated class query. The tool should return uncertainty rather than guess.
- If the tool returns `status=success` but `therapy_options`, `highest_sensitive_level`, and `highest_resistance_level` are empty, do not convert that into an OncoKB-supported treatment claim. Inspect `attempted_queries` and consider whether tumor_type or alteration category was imprecise; otherwise report the limitation and recommend current molecular retesting if clinically relevant.

### Examples Agents May Copy

- `oncokb_query_skill(gene="BRAF", alteration="BRAF: p.(V600E)", tumor_type="Melanoma")`
- `oncokb_query_skill(gene="EGFR", alteration="exon 19 deletion", tumor_type="Lung Adenocarcinoma")`
- `oncokb_query_skill(gene="KRAS", alteration="p.Gly12Cys", tumor_type="Non-Small Cell Lung Cancer")`
- `oncokb_query_skill(gene="IDH1", alteration="IDH1 R132H突变阳性", tumor_type="Glioma")`
- `oncokb_query_skill(gene="ROS1", alteration="CD74-ROS1 fusion", tumor_type="Lung Adenocarcinoma")`
- `oncokb_query_skill(gene="ERBB2", alteration="HER-2(3+)", tumor_type="Breast Cancer")`
- Do not call OncoKB for `HER2(1+)` or `HER2 low expression` unless another result explicitly reports ERBB2 amplification/mutation.
- `oncokb_query_skill(gene="CDKN2A", alteration="deletion", tumor_type="Glioma", alteration_type="cna")` only when the report clearly means copy-number deletion.

### Drug Name Normalization Examples

- `normalize_drug_name_skill(drug_name="依沃西单抗")` returns canonical `ivonescimab` and aliases `AK112` / `SMT112`.
- `依沃西单抗` must not be searched as `ivosidenib`, `TIBSOVO`, or `艾伏尼布`.
- Use the returned `aliases_tried` for bounded PubMed fanout when drug-specific evidence may be indexed under a research code.

### PubMed Search Examples

- Exact PMID replay for local evidence pointers:
  `pubmed_fetch_pmids_skill(pmids=["30059262", "29151359"])`.
- Single query: `pubmed_search_skill(queries=["ivonescimab colorectal cancer"], max_results_per_query=5)`.
- Bounded fanout:
  `pubmed_search_skill(queries=["ivonescimab colorectal cancer", "AK112 colorectal cancer", "ivonescimab brain metastases"], max_results_per_query=5)`.
- The tool preserves PubMed's original `pmid_ranked_list` and adds deterministic local fields (`deterministic_relevance_score`, `match_reasons`) for transparent triage.
- Search keeps a compact `abstract_snippet`; `abstract_snippet_truncated=true` means later results may be absent. Use `pubmed_fetch_pmids_skill` on selected PMIDs and read `articles[].abstract` and `abstract_sections` for the complete PubMed abstract, including labeled results/conclusions and inline text. This is not full article text. `abstract_available=false` with empty text means the record supplied no abstract, not a negative clinical result.
