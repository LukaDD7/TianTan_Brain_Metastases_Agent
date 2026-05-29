# Tool / API Surface: radiation_sa

LLM-facing tools must use SCALAR arguments only.

## LLM-Facing Tools

| Tool | Status | Signature | Purpose |
|---|---|---|---|
| NCCN grep — Track 1 (dose lookup) | **MANDATORY** | `grep -i "SRS\|stereotactic" workspace/sandbox/NCCN_CNS.md \| grep -i "dose\|Gy\|fraction"` | Primary dose lookup: extract Gy values for the selected modality from NCCN CNS guideline text. Must be called before any dose is stated. |
| NCCN grep — Track 2 (cross-validation) | **MANDATORY** | `grep -i "radiation\|WBRT\|fSRT\|fractionation\|Gy" workspace/sandbox/NCCN_CNS.md` | Dual-track verification: a second NCCN section grep that must independently confirm the same Gy value. `dose_dual_track_verified` is set to `True` only after both greps agree. |
| `pubmed_search_skill` | **FALLBACK only** | `pubmed_search_skill(query: str, max_results: int) -> list` | Invoked only when Track 1 NCCN grep returns no usable dose for the specific clinical scenario. Returns `{pmid, title, abstract_snippet}`. Cite only returned PMIDs — never fabricate citations. |
| `RadiationOutput` schema | **MANDATORY** | `with_structured_output(RadiationOutput)` | Pydantic model forces valid radiation_modality, dose_fractionation, dose_dual_track_verified, recommended_regimens, kdp_votes, etc. |

All tool arguments are scalar (string or int) — no nested JSON parameters.

## Call Ordering Rule

```
Step 3: NCCN grep Track 1    (MANDATORY — primary dose source)
Step 4: NCCN grep Track 2    (MANDATORY — cross-validation; sets dose_dual_track_verified)
Step 5: pubmed_search_skill  (FALLBACK only, if Track 1 fails)
Step 6: RadiationOutput      (final and only exit)
```

## Internal Deterministic Surface (Python, not LLM-facing)

| Function / Command | Status | Purpose |
|---|---|---|
| `dose_dual_track_verified` flag gate | **MANDATORY** | Python: `True` iff both NCCN greps independently confirm the same Gy value. Prevents LLM memory from leaking into dose claims. |

## Tool Call Budget
- Maximum 35 tool calls total per case.
- Maximum 3 `analyze_image` calls: permitted for imaging review only, not for dose verification.
- Once dose parameters are confirmed by dual-track grep, stop and output `RadiationOutput` immediately.

## Forbidden Tool Patterns
- The LLM must NOT state any Gy dose without first completing Steps 3 and 4 (both NCCN greps).
- `pubmed_search_skill` must NOT be called when NCCN grep has not yet been attempted.
- The LLM must NOT call `perioperative_safety_skill` or `drug_interaction_skill` (out of radiation SA lane).
- The LLM must NOT call `oncokb_query_skill` or any systemic-therapy tools.
- The LLM must NOT use `echo`, `python print`, or `execute` tools to output the final JSON. The only exit path is the `RadiationOutput` schema tool.
