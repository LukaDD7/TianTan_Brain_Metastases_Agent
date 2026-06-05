# Tool / API Surface: primary_oncology_sa

Use registered V9 Python tools only. PubMed accepts a bounded list of query
variants; guideline lookup uses the clinical evidence ACI rather than shell.

## Allowed Tools

| Tool | Status | Signature | Return | Purpose |
|---|---|---|---|---|
| `oncokb_query_skill` | **MANDATORY** — must be called for every mutation identified in the patient record, without exception | `oncokb_query_skill(gene: str, alteration: str, tumor_type: str)` | `{"evidence_level": str, "therapeutic_implications": str, "oncokb_variant_id": str}` — e.g. `{"evidence_level": "Level 1", "therapeutic_implications": "Osimertinib sensitive", "oncokb_variant_id": "EGFR L858R"}` | Queries the OncoKB curated database for the therapeutic evidence level of a specific mutation. Required before any evidence level is cited in `oncology_citations` or used in a KDP vote. Do NOT skip for well-known mutations (EGFR L858R, ALK fusion, BRAF V600E, etc.) — evidence levels change as new trial data is published and LLM training data is stale |
| `cns_drug_db_skill` | **MANDATORY** — must be called for every candidate drug returned by Step 2 (oncokb_query_skill results), before any CNS penetrance value is stated | `cns_drug_db_skill(drug_name: str)` | `{"penetrance_rate": float, "bbb_classification": str, "data_source": str}` — e.g. `{"penetrance_rate": 0.25, "bbb_classification": "High", "data_source": "PMID 28885881"}` | Looks up blood–brain barrier penetration and CSF/plasma ratio for a systemic drug. Batch multiple drug queries in parallel calls to conserve tool budget. If tool returns "not found", annotate with `[需专家复核]` — do NOT invent a value |
| `pubmed_search_skill` | Evidence-gap / CNS PK / emerging therapy fallback | `pubmed_search_skill(queries: list[str], max_results_per_query: int)` | PubMed PMIDs, abstracts, original rank, deduped fanout hits | Use 1 query for focused search or 2-4 query variants for aliases/research codes/CNS wording. Never repeat equivalent queries. |
| `list_evidence_corpora` | Guideline discovery | `list_evidence_corpora()` | Visible local guideline/review corpora | Call before guideline search and select a concrete `corpus_id`. |
| `search_evidence` | Guideline search | `search_evidence(query: str, corpus_id: str, max_results: int)` | Passage windows with line provenance | Search one selected corpus. No intent-based blocking. |
| `fetch_evidence_passage` | Guideline context expansion | `fetch_evidence_passage(corpus_id: str, start_line: int, end_line: int)` | Physical line range, capped at 100 lines | Prefer this for final guideline citations when search hit context is narrow. |

## Tool Execution Order (Protocol Summary)

```
Step 2: oncokb_query_skill × N  [MANDATORY, one per mutation]
Step 3: cns_drug_db_skill × M   [MANDATORY, one per candidate drug from Step 2]
Step 4: list_evidence_corpora → search_evidence → fetch_evidence_passage
Step 4b: pubmed_search_skill    [if guideline/OncoKB/CNS DB evidence is insufficient]
Step 5: Latent synthesis        [Only AFTER Steps 2–4 complete]
```

Never invert this order. Never perform Step 5 synthesis before Steps 2–4 have returned.

## Forbidden Tools

The following tools are explicitly prohibited for this SA. Calling them
constitutes a skill-lane violation and will be blocked by the skill-directory
isolation in `core/sa_configs.py` (only `skills/_agent_sources/primary-oncology/`
is mounted for this SA).

| Tool | Reason |
|---|---|
| `pdf-inspector` | Not needed — local guideline text is accessed via `list_evidence_corpora` / `search_evidence` / `fetch_evidence_passage` |
| `perioperative_safety_skill` | Belongs to the neurosurgery-specialist lane; not part of systemic therapy assessment |
| `drug_interaction_skill` | Belongs to the neurosurgery/anesthesia lane; primary oncology does not evaluate perioperative drug interactions |
| `analyze_image` / any VLM skill | Imaging measurements are the exclusive domain of the imaging-specialist SA |
| Any skill in `skills/_agent_sources/neurosurgery/` | Cross-lane drift; prohibited per 航道限制 rule |
| Any skill in `skills/_agent_sources/radiation-oncology/` | Cross-lane drift; same reason |
| `echo`, `date`, `true`, `echo "{}"` | Empty/progress-signalling shell commands; prohibited per efficiency constraints |
