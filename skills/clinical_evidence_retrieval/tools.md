# Tool / API Surface — clinical_evidence_retrieval

## LLM-facing tools

Three narrow tools are exposed to the calling subagent. They are scoped,
registered, and replayable equivalents of `ls`, `grep`, and `sed -n`.

### `list_evidence_corpora`

```python
def list_evidence_corpora(
    tumor_context: str,
) -> str
```

Returns guideline corpus ids available for the bound SA scope.

### `search_evidence`

```python
def search_evidence(
    query: str,
    tumor_context: str,   # "nsclc_oncogene" | "nsclc_non_og" | "melanoma"
                          # | "breast" | "colorectal" | "ovarian"
                          # | "gastric" | "cns_general"
    intent: str,          # "recommendation" | "dose" | "diagnostic"
                          # | "pk_data" | "trial_efficacy" | "gene_variant"
    max_results: int = 5,
) -> str
```

All arguments are scalar (`str`, `int`) per develop-skill Rule 2. The
return value is a JSON-encoded `SearchEvidenceResult` string so the
LLM sees a stable, schema-versioned payload.

`search_evidence` performs deterministic fixed-window passage retrieval.
It accepts normal clinical phrases; callers no longer need to compress
queries to one token to avoid physical-line misses.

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
auditable citations.

## Python-internal (non-LLM-facing)

### Tool factories

`make_search_evidence_tool`, `make_list_evidence_corpora_tool`, and
`make_fetch_evidence_passage_tool` are used by `core/sa_configs.py` to
bind per-SA scope at registration time. The scope is closed-over,
immutable, and captured in a `ScopeBinding` for the auditor.

### `CORPUS: dict[str, CorpusEntry]`

Declarative catalog of all corpora. Each entry carries `path`,
`tier` (`"practice" | "review"`), and `tumor_scope: list[str]`. Not
LLM-facing.

## Return-value semantics

- `hits: []` and `stop: StopSignal` — hand off to `stop.route_to` if set.
- `hits: [...]` — usable evidence; provenance is verbatim and
  auditable.
- `tier_searched` records which tiers were actually consulted (proves
  the fall-back happened only when practice was empty).
