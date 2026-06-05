# Tool / API Surface: evidence_auditor_sa

Use registered V9 clinical evidence retrieval tools only.

## Primary Tools

| Tool | Signature | Purpose |
|---|---|---|
| `list_evidence_corpora` | `list_evidence_corpora()` | List visible local guideline/review corpora. |
| `search_evidence` | `search_evidence(query: str, corpus_id: str, max_results: int)` | Physical evidence lookup in one selected local guideline/review corpus. |
| `fetch_evidence_passage` | `fetch_evidence_passage(corpus_id: str, start_line: int, end_line: int)` | Fetch exact source lines for local citation support. |

## EGR Formula

```
egr_score = verified_citations / total_sampled_claims
```

- `verified_citations`: count of claims where `physical_traceability=True` AND `support_consistency=True`.
- `total_sampled_claims`: total number of claims evaluated in this audit pass.
- Threshold: `egr_score >= 0.85` required to pass. Enforced in `node_evidence_audit` via `EGR_THRESHOLD = 0.85`.

## Tool Usage Rules

1. **Batch same-source queries**: Multiple claims from the same guideline → one `pdf-inspector` call.
2. **No retry on empty result**: If tool returns empty/not-found → immediately mark `physical_traceability: false`. Do not retry the same query.
3. **Max tool calls**: 50 total. At limit, stop and output current results with remaining claims marked `verified: false`.
4. **`pubmed_search_skill` for PMID check**: Pass only the PMID string (e.g., `"12345678"`), not a full search query.

## Forbidden

- Do NOT use `oncokb_query_skill` — molecular evidence re-querying is out of scope for the auditor.
- Do NOT use internal medical knowledge as a substitute for tool calls.
- Do NOT call `analyze_image` more than 3 times.
