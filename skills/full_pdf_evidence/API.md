# API: full_pdf_evidence

`build_collection(source: Path, output: Path, encoder_python: Path, encoder_model: Path, encoder_revision: str) -> dict` builds a complete immutable local snapshot; it validates every source hash and publishes no partial profile.

`load_snapshot(manifest_path: str) -> dict` validates snapshot and file identity; missing/corrupt files raise explicit errors.

`search_snapshot(manifest_path: str, query: str, corpus_id: str='', max_results: int=5) -> dict` returns raw chunks and ranking metadata. Semantic failure has an explicit lexical fallback.

`page_record(manifest_path: str, corpus_id: str, pdf_page: int) -> dict` returns registered page bounds; `render_page` emits PNG bytes and provenance only for a registered source.

```python
from skills.full_pdf_evidence.scripts.runtime import search_snapshot
result = search_snapshot('/registered/manifest.json', 'pemetrexed 肾功能', '', 5)
assert 'semantic_status' in result
```

Only trusted builders/profile loaders accept paths; LLM-facing adapters expose corpus IDs and positive page numbers. Index/model snapshots are immutable and versioned. No procedure in this library gives clinical approval.

## Public Python signatures

```python
def build_collection(source: Path, output: Path, encoder_python: Path,
                     encoder_model: Path, encoder_revision: str) -> dict: ...
def load_snapshot(manifest_path: str) -> dict: ...
def search_snapshot(manifest_path: str, query: str, corpus_id: str = '',
                    max_results: int = 5) -> dict: ...
def page_record(manifest_path: str, corpus_id: str, pdf_page: int) -> dict: ...
def render_page(manifest_path: str, corpus_id: str, pdf_page: int) -> tuple: ...
```

The signatures above describe the implemented API; ellipses are documentation syntax, not runtime functions. read/view adapters live in clinical_evidence_retrieval/scripts/full_pdf_tools.py and carry the same registered document constraints.
