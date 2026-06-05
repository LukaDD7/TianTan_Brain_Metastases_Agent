# Tool / API Surface: molecular_pathology_sa

Use registered V9 Python tools only. PubMed accepts a bounded list of query
variants for alias-aware fanout.

## LLM-Facing Tools

| Tool | Status | Signature | Purpose |
|---|---|---|---|
| `oncokb_query_skill` | **MANDATORY** per biomarker | `oncokb_query_skill(gene, alteration, tumor_type, alteration_type="auto") -> JSON` | Query OncoKB for evidence level, oncogenicity, sensitivity/resistance levels, and all matched drug/regimen options. Endpoint routing and naming normalization are deterministic. |
| `drug_label_lookup_skill` | **MANDATORY** per candidate drug | `drug_label_lookup_skill(drug_name) -> JSON` | Retrieve DailyMed/openFDA label safety information, adverse reactions, warnings, and monitoring needs. |
| `clinical_trials_search_skill` | **REFERENCE** for actionable biomarkers | `clinical_trials_search_skill(condition, biomarker=None, drug=None, recruiting_only=True, max_results=5) -> JSON` | Retrieve recruiting/not-yet-recruiting investigational options from ClinicalTrials.gov. |
| `pubmed_search_skill` | Evidence-gap / recent literature fallback | `pubmed_search_skill(queries: list[str], max_results_per_query=5) -> JSON` | Retrieve PMIDs for evidence gaps, recent literature, aliases/research codes, or failed structured lookups. |

## Call Ordering Rule

```
Step 2: oncokb_query_skill × biomarkers
Step 3: drug_label_lookup_skill × candidate drugs
Step 4: clinical_trials_search_skill × actionable biomarkers
Step 4b: pubmed_search_skill × unresolved evidence gaps only
Final:  MolecularOutput schema tool
```

## Tool Usage Rules

1. OncoKB is mandatory for every non-negative explicit biomarker.
2. Normal call form is `oncokb_query_skill(gene, alteration, tumor_type)`. Use the patient-record wording for `alteration`.
3. Do not construct URL/query JSON or hand-normalize OncoKB names. The deterministic tool routes to the official OncoKB endpoint:
   - protein mutation: `/annotate/mutations/byProteinChange`
   - HGVSg: `/annotate/mutations/byHGVSg`
   - genomic location `chromosome,start,end,referenceAllele,variantAllele`: `/annotate/mutations/byGenomicChange`
   - fusion: `/annotate/structuralVariants`
   - copy-number gain/loss/amplification/deletion: `/annotate/copyNumberAlterations`
4. Pass optional `alteration_type` only for ambiguity the tool cannot infer safely, mainly bare `deletion` when the report clearly means CNA.
5. Do not manually retry guessed OncoKB spellings. Use `attempted_queries`, `matched_alteration`, and `alias_applied` from the tool result.
6. Do not collapse matched drugs into one option; preserve multiple OncoKB-supported drugs/regimens in `therapy_options`.
7. Drug label lookup is mandatory for every listed candidate drug.
8. Trial options are investigational and must stay separate from standard therapy options.
9. PubMed is fallback only; cite only returned PMIDs.
10. No retry loops: if a tool returns `no_hits`, `missing_api_key`, or `api_failure`, record uncertainty and proceed.

## Copyable OncoKB Calls

```
oncokb_query_skill(gene="BRAF", alteration="BRAF: p.(V600E)", tumor_type="Melanoma")
oncokb_query_skill(gene="EGFR", alteration="exon 19 deletion", tumor_type="Lung Adenocarcinoma")
oncokb_query_skill(gene="EGFR", alteration="T790M", tumor_type="Non-Small Cell Lung Cancer")
oncokb_query_skill(gene="ROS1", alteration="CD74-ROS1 fusion", tumor_type="Lung Adenocarcinoma")
oncokb_query_skill(gene="ERBB2", alteration="gain", tumor_type="Breast Cancer")
oncokb_query_skill(gene="CDKN2A", alteration="deletion", tumor_type="Glioma", alteration_type="cna")
```

## Forbidden Tool Patterns

- `read_file`, `grep`, `glob`, shell commands, or filesystem-backed guideline reading.
- `NCCN_CNS.md` lookup; CNS local therapy guidance belongs to radiation/neurosurgery.
- `pdf-inspector` or `analyze_image`.
- Stating evidence levels, drug toxicities, monitoring labs, NCT IDs, or PMIDs without a current-session tool result.
- Printing JSON via `execute`/`echo`; use the structured output tool only.
