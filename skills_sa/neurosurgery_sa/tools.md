# Tool / API Surface: neurosurgery_sa

LLM-facing tools must use SCALAR arguments only.

## LLM-Facing Tools

| Tool | Status | Signature | Purpose |
|---|---|---|---|
| `perioperative_safety_skill` | **MANDATORY** | `perioperative_safety_skill(drug_name: str, procedure_type: str) -> dict` | Look up the pre-operative holding window (days) and post-operative restart window (days) for a specific drug and procedure. Returns `{drug, hold_days_pre_op, restart_days_post_op, source_guideline, notes}`. Must be called once per identified medication. Never guess hold/restart intervals from LLM memory. |
| `drug_interaction_skill` | **MANDATORY when ≥2 drugs** | `drug_interaction_skill(drug_a: str, drug_b: str) -> dict` | Check the interaction severity between two drugs via RxNav API. Returns `{drug_a, drug_b, severity, description, source}`. Call once per drug pair; do not call more than 10 pairs in a single case. |

Both tools use only scalar (string) arguments — no nested JSON objects.

## Internal Deterministic Surface (Python, not LLM-facing)

| Function / Command | Status | Signature | Purpose |
|---|---|---|---|
| NCCN grep | **MANDATORY** | `grep -i "surgical\|resection\|biopsy\|midline shift" workspace/sandbox/NCCN_CNS.md` | Extract guideline lines supporting or contraindicating surgery. Must be executed before stating any NCCN threshold. |
| `NeurosurgeryOutput` schema | **MANDATORY** | `with_structured_output(NeurosurgeryOutput)` | Pydantic model forces valid surgical_urgency, surgical_goal, anesthesia_risk_asa, kdp_votes, etc. |

## Call Ordering Rule

```
Step 2: perioperative_safety_skill × N   (once per drug — MANDATORY)
Step 3: drug_interaction_skill × M pairs (MANDATORY if ≥2 drugs)
Step 4: NCCN grep                        (MANDATORY before finalising indication)
Step 5: NeurosurgeryOutput               (final and only exit)
```

## Forbidden Tool Patterns
- No nested JSON arguments in `perioperative_safety_skill` or `drug_interaction_skill` calls.
- The LLM must NOT state any medication holding window without first calling `perioperative_safety_skill`.
- The LLM must NOT call `pubmed_search_skill` (surgical decisions are NCCN-grounded; PubMed is not in scope for this SA).
- The LLM must NOT call `oncokb_query_skill` or any systemic-therapy tools.
- The LLM must NOT use `echo`, `python print`, or `execute` tools to output the final JSON. The only exit path is the `NeurosurgeryOutput` schema tool.
- Maximum 30 tool calls total; maximum 3 `analyze_image` calls (SA rarely needs imaging re-read).
