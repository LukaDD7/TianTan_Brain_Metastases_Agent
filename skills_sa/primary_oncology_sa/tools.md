# Tool / API Surface: primary_oncology_sa

All tool arguments must be scalar (str, int, float, bool) — no dict or list
arguments are permitted at the LLM-facing call boundary.

## Allowed Tools

| Tool | Status | Signature | Return | Purpose |
|---|---|---|---|---|
| `oncokb_query_skill` | **MANDATORY** — must be called for every mutation identified in the patient record, without exception | `oncokb_query_skill(gene: str, alteration: str, tumor_type: str)` | `{"evidence_level": str, "therapeutic_implications": str, "oncokb_variant_id": str}` — e.g. `{"evidence_level": "Level 1", "therapeutic_implications": "Osimertinib sensitive", "oncokb_variant_id": "EGFR L858R"}` | Queries the OncoKB curated database for the therapeutic evidence level of a specific mutation. Required before any evidence level is cited in `oncology_citations` or used in a KDP vote. Do NOT skip for well-known mutations (EGFR L858R, ALK fusion, BRAF V600E, etc.) — evidence levels change as new trial data is published and LLM training data is stale |
| `cns_drug_db_skill` | **MANDATORY** — must be called for every candidate drug returned by Step 2 (oncokb_query_skill results), before any CNS penetrance value is stated | `cns_drug_db_skill(drug_name: str)` | `{"penetrance_rate": float, "bbb_classification": str, "data_source": str}` — e.g. `{"penetrance_rate": 0.25, "bbb_classification": "High", "data_source": "PMID 28885881"}` | Looks up blood–brain barrier penetration and CSF/plasma ratio for a systemic drug. Batch multiple drug queries in parallel calls to conserve tool budget. If tool returns "not found", annotate with `[需专家复核]` — do NOT invent a value |
| `pubmed_search_skill` | **FALLBACK only** — invoke only after NCCN grep (Step 4) returns no specific recommendation for the case | `pubmed_search_skill(query: str, max_results: int)` | `{"pmids": List[str], "abstracts": List[str], "query_used": str}` | Fallback literature search against PubMed. Follow the v8.3 cascade: precise Boolean query first; simplified query if 0 results; mark `verified: false` and continue if both return 0 results. Never retry an identical query |

## Deterministic Non-Skill Calls (allowed, not counted as SA tools)

| Command | Status | Purpose |
|---|---|---|
| `grep -i "<tumor_type>\|<synonym>" workspace/sandbox/NCCN_CNS.md \| grep -i "systemic\|therapy\|preferred\|regimen" \| head -20` | **MANDATORY** (Step 4) — one targeted grep per invocation | NCCN guideline lookup. One precise grep combining tumor type keyword with systemic therapy keyword. Do NOT run multiple broad grep calls. Section marker: `brain-mets-a` for Systemic Therapy for Brain Metastases |

## Tool Execution Order (Protocol Summary)

```
Step 2: oncokb_query_skill × N  [MANDATORY, one per mutation]
Step 3: cns_drug_db_skill × M   [MANDATORY, one per candidate drug from Step 2]
Step 4: grep NCCN_CNS.md        [MANDATORY, one targeted grep]
Step 4b: pubmed_search_skill    [FALLBACK only, if NCCN insufficient]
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
| `pdf-inspector` | Not needed — NCCN is pre-parsed to `workspace/sandbox/NCCN_CNS.md` and accessed via `grep` |
| `perioperative_safety_skill` | Belongs to the neurosurgery-specialist lane; not part of systemic therapy assessment |
| `drug_interaction_skill` | Belongs to the neurosurgery/anesthesia lane; primary oncology does not evaluate perioperative drug interactions |
| `analyze_image` / any VLM skill | Imaging measurements are the exclusive domain of the imaging-specialist SA |
| Any skill in `skills/_agent_sources/neurosurgery/` | Cross-lane drift; prohibited per 航道限制 rule |
| Any skill in `skills/_agent_sources/radiation-oncology/` | Cross-lane drift; same reason |
| `echo`, `date`, `true`, `echo "{}"` | Empty/progress-signalling shell commands; prohibited per efficiency constraints |
