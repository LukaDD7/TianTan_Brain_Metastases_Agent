# Tool / API Surface — clinical_evidence_retrieval

## LLM-facing tools

Three narrow tools are exposed to the calling subagent. They are scoped,
registered, and replayable equivalents of `ls`, `grep`, and `sed -n`.

### `list_evidence_corpora`

```python
def list_evidence_corpora(
) -> str
```

Returns visible guideline corpus ids, tiers, scopes, and paths. This is the
Agent-facing equivalent of `ls` over the local evidence corpus.

### `search_evidence`

```python
def search_evidence(
    query: str,
    corpus_id: str,       # choose from list_evidence_corpora()
    max_results: int = 5,
) -> str
```

All arguments are scalar (`str`, `int`) per develop-skill Rule 2. The
return value is a JSON-encoded `SearchEvidenceResult` string so the
LLM sees a stable, schema-versioned payload.

`search_evidence` performs deterministic fixed-window passage retrieval inside
one selected corpus. It accepts normal clinical phrases; callers no longer need
to compress queries to one token to avoid physical-line misses.

If a query matches more than 50 unique windows in the selected corpus, the tool
returns `stop.reason="too_many_hits"` with no hits and asks the caller to
refine the query. This follows the SWE-agent summarized-search pattern: broad
queries should not force the agent to inspect a long result list.

### `fetch_evidence_passage`

```python
def fetch_evidence_passage(
    corpus_id: str,
    start_line: int,
    end_line: int,
) -> str
```

Fetches a physical line range from a catalogued guideline corpus. Use it
to expand context around a promising `search_evidence` hit and to create
auditable citations. Requests longer than 100 physical lines are clipped to
the first 100 lines of the requested range.

## Python-internal (non-LLM-facing)

### Tool factories

`make_search_evidence_tool`, `make_list_evidence_corpora_tool`, and
`make_fetch_evidence_passage_tool` are used by `core/sa_configs.py` to
bind per-SA scope at registration time. The scope is closed-over,
immutable, and captured in a `ScopeBinding` for the auditor.

### `CORPUS: dict[str, CorpusEntry]`

Catalog of all corpora. Manually curated practice guidelines carry explicit
metadata; additional Markdown files under the guideline directory are
auto-discovered as review-tier `auto_*` corpora. Each entry carries `path`,
`tier` (`"practice" | "review"`), and `tumor_scope: list[str]`.

## Return-value semantics

- `hits: []` and `stop: StopSignal` — hand off to `stop.route_to` if set.
- `stop.reason="too_many_hits"` — query is too broad; refine it or choose a
  narrower corpus.
- `hits: [...]` — usable evidence; provenance is verbatim and
  auditable.
- `tier_searched` records which tiers were actually consulted (proves
  the fall-back happened only when practice was empty).
