# Tool / API Surface: neurosurgery_sa

Use registered V9 Python tools only. Guideline lookup uses clinical evidence
ACI rather than shell.

## LLM-Facing Tools

| Tool | Status | Signature | Purpose |
|---|---|---|---|
| `perioperative_safety_skill` | **MANDATORY** | `perioperative_safety_skill(drug_name: str, procedure_type: str) -> dict` | Look up the pre-operative holding window (days) and post-operative restart window (days) for a specific drug and procedure. Returns `{drug, hold_days_pre_op, restart_days_post_op, source_guideline, notes}`. Must be called once per identified medication. Never guess hold/restart intervals from LLM memory. |
| `drug_interaction_skill` | **MANDATORY when ≥2 drugs** | `drug_interaction_skill(drug_a: str, drug_b: str) -> dict` | Check the interaction severity between two drugs via RxNav API. Returns `{drug_a, drug_b, severity, description, source}`. Call once per drug pair; do not call more than 10 pairs in a single case. |
| `list_evidence_corpora` | Guideline discovery | `list_evidence_corpora()` | List visible local guidelines/reviews. |
| `search_evidence` | Surgical guideline lookup | `search_evidence(query: str, corpus_id: str, max_results: int)` | Search one selected corpus for surgery/resection/biopsy/mass-effect support. |
| `fetch_evidence_passage` | Physical context expansion | `fetch_evidence_passage(corpus_id: str, start_line: int, end_line: int)` | Fetch source lines, capped at 100 lines. |
| `NeurosurgeryOutput` schema | **MANDATORY** | `with_structured_output(NeurosurgeryOutput)` | Pydantic model forces valid surgical_urgency, surgical_goal, anesthesia_risk_asa, kdp_votes, etc. |

## Call Ordering Rule

```
Step 2: perioperative_safety_skill × N   (once per drug — MANDATORY)
Step 3: drug_interaction_skill × M pairs (MANDATORY if ≥2 drugs)
Step 4: list_evidence_corpora → search_evidence → fetch_evidence_passage
Step 5: NeurosurgeryOutput               (final and only exit)
```

## Forbidden Tool Patterns
- No nested JSON arguments in `perioperative_safety_skill` or `drug_interaction_skill` calls.
- The LLM must NOT state any medication holding window without first calling `perioperative_safety_skill`.
- The LLM must NOT call `pubmed_search_skill` (surgical decisions are NCCN-grounded; PubMed is not in scope for this SA).
- The LLM must NOT call `oncokb_query_skill` or any systemic-therapy tools.
- The LLM must NOT use `echo`, `python print`, or `execute` tools to output the final JSON. The only exit path is the `NeurosurgeryOutput` schema tool.
- Maximum 30 tool calls total; maximum 3 `analyze_image` calls (SA rarely needs imaging re-read).
