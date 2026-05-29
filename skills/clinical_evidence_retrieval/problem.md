# Problem — clinical_evidence_retrieval

## Goal
Replace the five fragmented guideline tools (`search_nccn`,
`extract_nccn_section`, `list_nccn_sections`, `search_guideline`,
`list_guidelines`) with a single, deterministic, scope-aware retrieval
function `search_evidence(query, tumor_context, intent, max_results)`
that walks a declarative corpus catalog, prefers practice-tier guidelines
(NCCN, ESMO, ASCO/SNO), falls back to review-tier corpora only when the
practice tier is empty, and emits typed STOP signals that route queries
out of guideline territory (PK data, trial efficacy, gene/variant) to
the correct downstream skill (`pubmed_search_skill` or
`oncokb_query_skill`).
Add narrow companion tools `list_evidence_corpora(tumor_context)` and
`fetch_evidence_passage(corpus_id,start_line,end_line)` so agents can
simulate human guideline reading without unregistered filesystem access.

## Anti-goals
- Do NOT replace `pubmed_search_skill` or `oncokb_query_skill`. When the
  caller's intent is `pk_data` or `trial_efficacy`, the tool returns a
  STOP signal pointing at PubMed; for `gene_variant`, at OncoKB.
- Do NOT implement semantic / vector ranking. This skill is a
  deterministic lexical matcher over .md text. Embeddings, LLM reranking,
  and synonym expansion are out of scope.
- Do NOT mutate or summarise the retrieved text. We return raw line
  ranges plus a provenance record. Summarisation is a Latent step done
  by the calling SA.
- Do NOT register itself in `core/sa_configs.py` or
  `nodes/node_citation_verify/scripts/verify_citations.py`. The exact
  diff is written to `integration.md` for review; application is a
  separate step.
- Do NOT modify `core/shared_tools/guideline_tools.py`. The legacy tools
  remain in place until the main-repo migration step.

## Upstream
- SA orchestrator (`core/sa_configs.py`) — builds per-SA tool bundles.
  Each SA's bundle is constructed with `make_search_evidence_tool(
  allowed_scopes=...)` so the scope is closed-over at registration time
  and is not part of the LLM-facing signature.
- Subagent LLM (Opus/Sonnet) — selects `query`, `tumor_context`, and
  `intent` and calls the bound tool.

## Downstream
- File system: read-only access to `workspace/sandbox/NCCN_CNS.md` and
  the per-corpus directories under `workspace/sandbox/Guidelines/`.
- Auditor (`node_citation_verify`) — receives provenance records
  (`corpus_id`, `path`, `line_range`, `tier_hit`) and verifies by
  log-inspection (the call is pure → same args → same bytes), not by
  replay.
- Routing siblings: `pubmed_search_skill`, `oncokb_query_skill` —
  receive control via the STOP-signal contract.

## Context Resolutions
- `Brain_metastasis/` review corpus has no tumour-specific scope in its
  filename; classified as `cns_general` by default per the
  parent-task's explicit instruction.
- The mentioned `core/sa_configs.py` and
  `nodes/node_citation_verify/scripts/verify_citations.py` files are
  not present in the current worktree; the develop-skill protocol's
  Gate 10 is satisfied by writing the *would-be* diff to
  `integration.md` for application in the main repo, which matches the
  parent task's explicit instruction ("DO NOT apply it. Leave both
  files untouched").
- Practice-tier vs review-tier classification follows the parent
  task's definition verbatim: NCCN, ESMO, ASCO/SNO → practice;
  everything else under `Guidelines/` → review.
