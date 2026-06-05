---
name: clinical_evidence_retrieval
description: "Unified retrieval over the local clinical-guideline corpus. Replaces legacy ls/grep/sed-style guideline access with list_evidence_corpora, search_evidence, and fetch_evidence_passage. Use when the subagent needs guideline-grade or review-grade text for recommendations, dose, diagnostic, gene, trial, PK, or safety context."
allowed_tools: ["list_evidence_corpora", "search_evidence", "fetch_evidence_passage"]
---

# clinical_evidence_retrieval

## When to use
Call these tools whenever the subagent needs to inspect or cite a local
practice-tier guideline (NCCN, ESMO, ASCO/SNO) or review-tier reference.
The agent chooses the relevant `corpus_id`; Python only provides bounded,
auditable file access.

## How to use
Use the three tools as an audit-friendly replacement for `ls`, `grep`,
and `sed -n` over local guidelines:

1. `list_evidence_corpora()` when you need to see available guideline sources.
2. `search_evidence(query, corpus_id, max_results)` to find candidate passages
   in one selected guideline.
3. `fetch_evidence_passage(corpus_id, start_line, end_line)` to expand a
   hit's context by physical line range before citing it. The tool caps each
   fetch at 100 physical lines so the agent gets enough local context without
   reading an entire guideline chapter at once.

For `search_evidence`, use scalar arguments:

- `query` — the clinical phrase you want substring-matched, e.g.
  `"EGFR exon 19"`, `"stereotactic radiosurgery"`, `"30 Gy"`.
- `corpus_id` — choose this from `list_evidence_corpora()`, e.g.
  `nccn_cns`, `eano_esmo_bm`, `esmo_nsclc_oncogene`, or an
  `auto_*` discovered document.
- `max_results` — cap returned windows. Default is usually enough; the tool
  never returns more than 50 candidate windows for one query.

## What you must not do
- Do not use filesystem or shell tools for guideline lookup. Use these
  registered tools so `node_citation_verify` can replay the evidence path.
- Do not assume guidelines cannot mention genes, drug efficacy, PK, or trial
  data. You may search guideline text for any clinically relevant phrase.
  Use PubMed/OncoKB/drug labels as additional sources when primary literature
  or molecular annotation is needed.
- Do not cite a broad hit without checking the local context. If the hit
  is short or ambiguous, call `fetch_evidence_passage` around its
  `line_range` and cite that fetched passage.
- If `stop.reason="too_many_hits"`, do not inspect results one by one. Narrow
  the query by adding a concrete drug/gene/modality/dose, choosing a more
  specific corpus, or changing from a generic term like `"brain metastases"` to
  the clinical decision phrase you need.

## Return shape
A JSON-encoded `SearchEvidenceResult` with fields:
- `hits`: list of `{text, provenance{corpus_id,path,line_range,tier_hit}}`
- `stop`: optional `{reason, message, route_to}`
- `tier_searched`, `corpora_searched`: audit fields

The deterministic-substring contract means same args → same bytes →
same JSON. Auditors verify by log-inspection and/or deterministic replay.

## Where output goes
Pass `hits[*].provenance` upward into your reasoning trace verbatim.
For final citations, prefer the final supporting tool call:
`tool_name="fetch_evidence_passage"` with `tool_args` containing `corpus_id`,
`start_line`, and `end_line`. If the search hit itself is already sufficiently
specific, `tool_name="search_evidence"` remains valid with `tool_args`
containing `query`, `corpus_id`, and `max_results`.
