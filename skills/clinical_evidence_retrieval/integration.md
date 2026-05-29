# Registration / Integration — clinical_evidence_retrieval

This skill is **NOT applied** in this scaffolding step. The diffs
below are the exact changes that the main-repo migration step will
apply to `core/sa_configs.py` and
`nodes/node_citation_verify/scripts/verify_citations.py`. Do not
apply them here.

---

## Diff 1 — `core/sa_configs.py`

```diff
--- a/core/sa_configs.py
+++ b/core/sa_configs.py
@@
-from core.shared_tools.guideline_tools import (
-    search_nccn,
-    extract_nccn_section,
-    list_nccn_sections,
-    search_guideline,
-    list_guidelines,
-    _TUMOR_GUIDELINE_MAP,
-)
+from skills.clinical_evidence_retrieval import make_search_evidence_tool
@@
-_NCCN_TOOLS = [search_nccn, extract_nccn_section, list_nccn_sections]
-_TUMOR_GUIDELINE_TOOLS = [search_guideline, list_guidelines]
-_AUDITOR_TOOLS = [search_nccn, search_guideline]
+# Per-SA scope is closed over at registration time. The LLM-facing
+# signature is always (query, tumor_context, intent, max_results).
+_RADONC_SCOPE   = {"cns_general": True}
+_NEUROSURG_SCOPE = {"cns_general": True}
+_MEDONC_NSCLC_OG = {"nsclc_oncogene": True, "cns_general": True}
+_MEDONC_NSCLC_NOG = {"nsclc_non_og": True, "cns_general": True}
+_MEDONC_MELANOMA = {"melanoma": True, "cns_general": True}
+_MEDONC_BREAST   = {"breast": True, "cns_general": True}
+_MEDONC_CRC      = {"colorectal": True, "cns_general": True}
+_MEDONC_OVARIAN  = {"ovarian": True, "cns_general": True}
+_MEDONC_GASTRIC  = {"gastric": True, "cns_general": True}
+_AUDITOR_SCOPE   = {k: True for k in (
+    "cns_general", "nsclc_oncogene", "nsclc_non_og",
+    "melanoma", "breast", "colorectal", "ovarian", "gastric",
+)}
+
+_RADONC_TOOLS    = [make_search_evidence_tool(_RADONC_SCOPE,    sa_name="sa_radonc")]
+_NEUROSURG_TOOLS = [make_search_evidence_tool(_NEUROSURG_SCOPE, sa_name="sa_neurosurg")]
+_AUDITOR_TOOLS   = [make_search_evidence_tool(_AUDITOR_SCOPE,   sa_name="sa_auditor")]
@@
-# Tumor-specific medical-oncology SAs wire _TUMOR_GUIDELINE_TOOLS below.
+# Tumor-specific medical-oncology SAs each get their own bound instance.
+_MEDONC_TOOLS_BY_TUMOUR = {
+    "nsclc_oncogene": [make_search_evidence_tool(_MEDONC_NSCLC_OG,  "sa_medonc_nsclc_og")],
+    "nsclc_non_og":   [make_search_evidence_tool(_MEDONC_NSCLC_NOG, "sa_medonc_nsclc_nog")],
+    "melanoma":       [make_search_evidence_tool(_MEDONC_MELANOMA,  "sa_medonc_melanoma")],
+    "breast":         [make_search_evidence_tool(_MEDONC_BREAST,    "sa_medonc_breast")],
+    "colorectal":     [make_search_evidence_tool(_MEDONC_CRC,       "sa_medonc_crc")],
+    "ovarian":        [make_search_evidence_tool(_MEDONC_OVARIAN,   "sa_medonc_ovarian")],
+    "gastric":        [make_search_evidence_tool(_MEDONC_GASTRIC,   "sa_medonc_gastric")],
+}
```

Notes:
- `_TUMOR_GUIDELINE_MAP` is no longer needed: tumour-to-corpus mapping
  is now declarative inside
  `skills/clinical_evidence_retrieval/scripts/corpus_catalog.py`.
- All five legacy tool imports are removed in one pass; SA bundle
  references (`_NCCN_TOOLS`, `_TUMOR_GUIDELINE_TOOLS`) are renamed to
  per-SA bundles. Downstream call-sites that referenced the old names
  must be migrated in the same commit.

---

## Diff 2 — `nodes/node_citation_verify/scripts/verify_citations.py`

```diff
--- a/nodes/node_citation_verify/scripts/verify_citations.py
+++ b/nodes/node_citation_verify/scripts/verify_citations.py
@@
-from core.shared_tools.guideline_tools import search_nccn, search_guideline
+from pathlib import Path
+from skills.clinical_evidence_retrieval import CORPUS
@@
-def _verify_guideline_citation(citation):
-    # Old path: re-issue the search and check the cited snippet is in
-    # the top-N. This was a *replay* strategy and was racy w.r.t. tool
-    # ordering.
-    hits = search_nccn(citation.query) or search_guideline(
-        citation.query, citation.tumor_context
-    )
-    return any(citation.snippet in h["text"] for h in hits)
+def _verify_guideline_citation(citation):
+    """LOG-INSPECT strategy.
+
+    `search_evidence` is deterministic (pure file read + substring),
+    so we do NOT replay the call. Instead we re-open the cited file
+    at the recorded `line_range` and confirm the snippet is a
+    substring of those exact bytes.
+    """
+    entry = CORPUS.get(citation.provenance.corpus_id)
+    if entry is None:
+        return False
+    path = Path(entry.path)
+    if str(path) != citation.provenance.path:
+        return False  # corpus moved on disk -> reject
+    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
+    start, end = citation.provenance.line_range
+    window = "\n".join(lines[start - 1 : end])
+    return citation.snippet.lower() in window.lower()
```

Notes:
- Strategy changes from REPLAY → LOG-INSPECT exactly as documented in
  `boundary.md`. PubMed/OncoKB citations continue to use REPLAY in
  their own branches of `verify_citations.py`.
- Citation records must carry `provenance.{corpus_id, path,
  line_range, tier_hit}` — the new `SearchEvidenceResult` already
  emits these. Auditor schemas in `schemas/` may need a matching
  update; that is tracked separately under task #15.

---

## Application order
1. Land `skills/clinical_evidence_retrieval/` (this scaffold) on
   `main`.
2. Apply Diff 1 + Diff 2 in a single commit, plus any rename of SA
   bundle references that the diff implies.
3. Delete `core/shared_tools/guideline_tools.py` after one release
   cycle of co-existence.
