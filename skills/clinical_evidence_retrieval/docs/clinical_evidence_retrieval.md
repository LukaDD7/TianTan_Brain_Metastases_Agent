# clinical_evidence_retrieval — usage and test evidence

## Overview
A deterministic retrieval skill that replaces five legacy guideline tools with
an Agent-Evidence Interface: `list_evidence_corpora()`,
`search_evidence(query, corpus_id, max_results)`, and
`fetch_evidence_passage(corpus_id, start_line, end_line)`.

## Usage example

```python
from clinical_evidence_retrieval import (
    make_list_evidence_corpora_tool,
    make_search_evidence_tool,
)

# Per-SA registration (called from core/sa_configs.py).
list_corpora = make_list_evidence_corpora_tool(
    allowed_scopes={"*": True},
    sa_name="sa_radonc",
)
search_evidence_radonc = make_search_evidence_tool(
    allowed_scopes={"*": True},
    sa_name="sa_radonc",
)

# The bound callable has the LLM-facing signature only.
catalog_json = list_corpora()
result_json = search_evidence_radonc(
    query="stereotactic radiosurgery",
    corpus_id="nccn_cns",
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

When `stop.reason="no_hits"`, the caller may choose another corpus, refine the
query, or use a sibling source such as PubMed/OncoKB/drug labels. A no-hit is a
retrieval limitation, not proof that the guideline lacks the concept.

## Determinism guarantee
Pure function of `(query, corpus_id, max_results, allowed_scopes)` plus the
on-disk bytes. Auditors verify cited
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
