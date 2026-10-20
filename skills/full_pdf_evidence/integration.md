# Registration: full_pdf_evidence

## Parent changes
- `core/v9_orchestrator_graph.py`: accepts evidence-profile auto/legacy/doctor-full-v1, resolves a pinned installed profile, records manifest versions in run context.
- `core/evidence_policy.py`: supports manifest2.0.0, adds local page tools and hashes library/Skill sources; image wrapper records metadata and preserves model-visible image content.
- `core/sa_configs.py`: shared page tools for seven specialist roles; preserves StructuredTool content_and_artifact when binding policy.
- `skills/clinical_evidence_retrieval/scripts/corpus_catalog.py`: full-document entries coexist with old selected-page entries; full-profile listing is document-level; date quality remains visible.
- `skills/clinical_evidence_retrieval/scripts/search_evidence.py`: dispatches registered full documents to the immutable hybrid index; legacy selected-page code remains available.
- `skills/clinical_evidence_retrieval/scripts/full_pdf_tools.py`: physical page reading and real image adapter.
- `nodes/node_citation_verify/scripts/verify_citations.py`: page tools included in the physical replay registry.
- Existing SA and retrieval Skills receive explicit workflow/failure/provenance instructions. No new clinical judgment is added to formatter or router.

Exact before/after diffs are saved with the delivery manifest under docs/v9/contracts/full_corpus_rag_v1/implementation_20261019; private baseline and API receipts remain in workspace/traces/full_corpus_rag_20261019.
