# Registration / Integration — clinical_evidence_retrieval

This skill is already integrated into the V9 LangGraph runtime. It provides
Agent-facing, replayable equivalents of `ls`, `grep`, and `sed -n` over the
local guideline corpus.

## Runtime registration

`core/sa_configs.py` registers three bound tools for clinical SAs:

```python
from skills.clinical_evidence_retrieval import (
    make_fetch_evidence_passage_tool,
    make_list_evidence_corpora_tool,
    make_search_evidence_tool,
)

guideline_tools = [
    make_list_evidence_corpora_tool({"*": True}, sa_name=sa_name),
    make_search_evidence_tool({"*": True}, sa_name=sa_name),
    make_fetch_evidence_passage_tool({"*": True}, sa_name=sa_name),
]
```

The LLM-facing signatures are intentionally scalar and simple:

```python
list_evidence_corpora() -> str
search_evidence(query: str, corpus_id: str, max_results: int = 5) -> str
fetch_evidence_passage(corpus_id: str, start_line: int, end_line: int) -> str
```

`allowed_scopes` is captured by the factory and is not exposed to the Agent.
Current clinical SA bundles use broad visibility (`{"*": True}`) so the Agent
can choose clinically relevant guidelines instead of being routed by a hard
coded tumor-context map.

## Agent workflow

1. Call `list_evidence_corpora()` to inspect available guideline/review sources.
2. Pick the clinically relevant `corpus_id`.
3. Call `search_evidence(query, corpus_id, max_results)` with a specific
   clinical phrase.
4. If the hit is useful but context is narrow, call
   `fetch_evidence_passage(corpus_id,start_line,end_line)`.
5. Put the final supporting call into `claim_citations`.

If `search_evidence` returns `stop.reason="too_many_hits"`, the query is too
broad. The Agent should refine the phrase or choose a narrower corpus. This is
a normal retrieval refinement signal, not a graph safety failure.

## Compatibility path

Direct Python callers may still use the legacy shape:

```python
search_evidence(query, tumor_context, intent, max_results)
```

This path exists for old citation replay and compatibility tests. It should
not be used in new Agent prompts. In particular, `intent` no longer routes
`pk_data`, `trial_efficacy`, or `gene_variant` away from guideline search.

## Citation verification

`nodes/node_citation_verify/scripts/verify_citations.py` can replay
`search_evidence` and `fetch_evidence_passage` from recorded `tool_args`.
For final report quality, prefer citing the more specific final call:

```json
{
  "tool_name": "fetch_evidence_passage",
  "tool_args_json": "{\"corpus_id\":\"nccn_cns\",\"start_line\":1742,\"end_line\":1748}"
}
```

`search_evidence` citations remain valid when the returned hit itself is
sufficiently specific and not a broad discovery query.

## Corpus catalog

`scripts/corpus_catalog.py` contains manually curated practice guideline
metadata and auto-discovers additional Markdown files under
`workspace/sandbox/Guidelines/**/*.md` as review-tier `auto_*` corpora. This
keeps guideline additions visible to the Agent without changing registration
code.
