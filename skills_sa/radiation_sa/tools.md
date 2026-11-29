# Tool / API Surface: radiation_sa

Use registered V9 Python tools only. Guideline lookup uses clinical evidence
ACI; PubMed accepts a bounded list of query variants.

## LLM-Facing Tools

| Tool | Status | Signature | Purpose |
|---|---|---|---|
| `list_evidence_corpora` | Guideline discovery | `list_evidence_corpora()` | List available local CNS guidelines/reviews. |
| `search_evidence` | Dose/modality lookup | `search_evidence(query: str, corpus_id: str, max_results: int)` | Search one selected corpus for modality/dose/fractionation evidence. |
| `fetch_evidence_passage` | Physical context expansion | `fetch_evidence_passage(corpus_id: str, start_line: int, end_line: int)` | Fetch supporting line range, capped at 100 lines. |
| `pubmed_search_skill` | Fallback/supplement | `pubmed_search_skill(queries: list[str], max_results_per_query: int) -> JSON` | Use when guideline evidence is insufficient or a trial-level supplement is needed. Cite only returned PMIDs. |
| `RadiationOutput` schema | **MANDATORY** | `with_structured_output(RadiationOutput)` | Validates radiation_modality, dose_fractionation, recommended_regimens and KDP fields. |

## Call Ordering Rule

```
Step 3: list_evidence_corpora → choose corpus_id
Step 4: search_evidence → fetch_evidence_passage for dose/modality context
Step 5: pubmed_search_skill  (fallback/supplement if guideline evidence is insufficient)
Step 6: RadiationOutput      (final and only exit)
```

## Internal Deterministic Surface (Python, not LLM-facing)

| Function / Command | Status | Purpose |
|---|---|---|
| Receipt hydration and dose guardrail | **MANDATORY** | Python restores actual replay fields from evidence handles and validates structured current regimens; no model-written verification flag is consumed. |

## Tool Call Budget
- Maximum 35 tool calls total per case.
- Maximum 3 `analyze_image` calls: permitted for imaging review only, not for dose verification.
- Once the selected dose has readable, applicable evidence and required alternatives are covered, submit `RadiationOutput`; do not repeat a search only to self-certify it.

## Forbidden Tool Patterns
- The LLM must NOT state any Gy dose without first completing guideline evidence lookup and citation capture.
- `pubmed_search_skill` should supplement or fill gaps; do not use it to skip available guideline lookup.
- The LLM must NOT call `perioperative_safety_skill` or `drug_interaction_skill` (out of radiation SA lane).
- The LLM must NOT call `oncokb_query_skill` or any systemic-therapy tools.
- The LLM must NOT use `echo`, `python print`, or `execute` tools to output the final JSON. The only exit path is the `RadiationOutput` schema tool.
