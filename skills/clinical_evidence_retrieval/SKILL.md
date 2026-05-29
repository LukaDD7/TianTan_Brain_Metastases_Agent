---
name: clinical_evidence_retrieval
description: "Unified, scope-aware retrieval over the local clinical-guideline corpus. Replaces the legacy search_nccn / search_guideline / extract_nccn_section / list_nccn_sections / list_guidelines family with a single deterministic tool. Use when the subagent needs a guideline-grade citation for a recommendation, dose, or diagnostic step. Do NOT use for PK data, trial efficacy, or gene/variant lookups — those return typed STOP signals routing to pubmed_search_skill or oncokb_query_skill."
allowed_tools: ["list_evidence_corpora", "search_evidence", "fetch_evidence_passage"]
---

# clinical_evidence_retrieval

## When to use
Call `search_evidence` whenever the subagent needs to cite a
practice-tier guideline (NCCN, ESMO, ASCO/SNO) or a review-tier
reference for the patient's tumour scope. The tool is bound to your
per-SA scope at registration time; you cannot override it.

## How to use
Use the three tools as an audit-friendly replacement for `ls`, `grep`,
and `sed -n` over local guidelines:

1. `list_evidence_corpora(tumor_context)` when you need to see available
   in-scope guideline sources.
2. `search_evidence(query, tumor_context, intent, max_results)` to find
   candidate guideline passages.
3. `fetch_evidence_passage(corpus_id, start_line, end_line)` to expand a
   hit's context by physical line range before citing it.

For `search_evidence`, use three scalar arguments plus `max_results`:

- `query` — the clinical phrase you want substring-matched, e.g.
  `"EGFR exon 19"`, `"stereotactic radiosurgery"`, `"30 Gy"`.
- `tumor_context` — one of: `nsclc_oncogene`, `nsclc_non_og`,
  `melanoma`, `breast`, `colorectal`, `ovarian`, `gastric`,
  `cns_general`.
- `intent` — one of: `recommendation`, `dose`, `diagnostic`,
  `pk_data`, `trial_efficacy`, `gene_variant`.

Then trust route STOP signals. If `stop.route_to` is set, hand off to
that sibling skill (`pubmed_search_skill` or `oncokb_query_skill`).

## What you must not do
- Do not use filesystem or shell tools for guideline lookup. Use these
  registered tools so `node_citation_verify` can replay the evidence path.
- Do not call this tool for `pk_data`, `trial_efficacy`, or
  `gene_variant` intents expecting a hit. It will always STOP and
  route you to PubMed or OncoKB. Call those skills directly.
- Do not cite a broad hit without checking the local context. If the hit
  is short or ambiguous, call `fetch_evidence_passage` around its
  `line_range` and cite that fetched passage.

## Return shape
A JSON-encoded `SearchEvidenceResult` with fields:
- `hits`: list of `{text, provenance{corpus_id,path,line_range,tier_hit}}`
- `stop`: optional `{reason, message, route_to}`
- `tier_searched`, `corpora_searched`: audit fields

The deterministic-substring contract means same args → same bytes →
same JSON. Auditors verify by log-inspection, not by replay.

## Where output goes
Pass `hits[*].provenance` upward into your reasoning trace verbatim.
For final citations, prefer the final supporting tool call:
`tool_name="fetch_evidence_passage"` with `tool_args` containing
`corpus_id`, `start_line`, and `end_line`. If the search hit itself is
already sufficiently specific, `tool_name="search_evidence"` remains valid.
