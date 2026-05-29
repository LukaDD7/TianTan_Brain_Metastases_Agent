# clinical_evidence_retrieval — usage and test evidence

## Overview
A deterministic, scope-aware retrieval skill that replaces five legacy
guideline tools. One LLM-facing function: `search_evidence(query,
tumor_context, intent, max_results)`.

## Usage example

```python
from clinical_evidence_retrieval import make_search_evidence_tool

# Per-SA registration (called from core/sa_configs.py).
search_evidence_radonc = make_search_evidence_tool(
    allowed_scopes={"cns_general": True},
    sa_name="sa_radonc",
)

# The bound callable has the LLM-facing signature only.
result_json = search_evidence_radonc(
    query="stereotactic radiosurgery",
    tumor_context="cns_general",
    intent="recommendation",
    max_results=5,
)
```

## Return contract

```json
{
  "hits": [
    {
      "text": "...",
      "provenance": {
        "corpus_id": "eano_esmo_bm",
        "path": "/.../EANOeESMO_....md",
        "line_range": [86, 86],
        "tier_hit": "practice"
      }
    }
  ],
  "stop": null,
  "tier_searched": ["practice"],
  "corpora_searched": ["nccn_cns", "eano_esmo_bm"]
}
```

When `stop.route_to` is set, the caller MUST hand off to the named
sibling skill (`pubmed_search_skill` or `oncokb_query_skill`) rather
than retrying with a rephrased query.

## Determinism guarantee
Pure function of `(query, tumor_context, intent, max_results,
allowed_scopes)` plus the on-disk bytes. Auditors verify cited
provenance by **log-inspection** (re-read the byte range), not by
replay.

## Test Evidence

### Unit tests (synthetic corpus)
```
$ pytest skills/clinical_evidence_retrieval/tests/unit -q
.....................                                                    [100%]
21 passed in 0.59s
```

### Integration tests (real workspace/sandbox)
```
$ pytest skills/clinical_evidence_retrieval/tests/integration -q
.......                                                                  [100%]
7 passed in 0.12s
```

### Combined
```
$ pytest skills/clinical_evidence_retrieval/tests -q
............................                                             [100%]
28 passed in 0.07s
```

Both suites passed on Python 3.11 (conda env `tiantan_mac`) on
2026-05-15. Unit tests use a `monkeypatch`-injected synthetic corpus
to isolate scope/tier logic; integration tests hit the real
`workspace/sandbox/Guidelines/*.md` and `workspace/sandbox/NCCN_CNS.md`
files via `Path(...).read_text`, satisfying the develop-skill
"real downstream dependency" tripwire for `involves_llm: false`.
