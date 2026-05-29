# Latent / Deterministic Boundary — clinical_evidence_retrieval

## Latent (LLM judgment)
| Step | Who | What |
|---|---|---|
| Pick `query` | Caller SA | Decide what clinical fact is being asked. |
| Pick `tumor_context` | Caller SA | Map patient/case to one of the 8 fixed scope keys. |
| Pick `intent` | Caller SA | One of `recommendation`, `dose`, `diagnostic`, `pk_data`, `trial_efficacy`, `gene_variant`. |
| Interpret STOP signal | Caller SA | If STOP is returned, hand off to the named sibling skill. |

## Deterministic (Python code)
| Step | What |
|---|---|
| Scope filter | Intersect `allowed_scopes` (from registration) with `tumor_context` against `CORPUS[*].tumor_scope`. |
| Tier order | Sort eligible corpora practice-first, then review. |
| STOP routing | If `intent in {pk_data, trial_efficacy}` → STOP→pubmed; if `intent == gene_variant` → STOP→oncokb. |
| Passage match | Case-insensitive fixed-window lexical scoring over .md text. |
| Provenance | `corpus_id`, `path`, `line_range`, `tier_hit`. |
| Fallback | Review-tier searched only when ALL practice-tier corpora return zero hits. |

## Determinism property
Every call is a pure function of `(query, tumor_context, intent,
max_results, allowed_scopes)` plus the bytes-on-disk of the .md files.
Same args → same bytes → same result. There is no randomness, no
network, no clock, no LLM in the hot path. This is the reason the
auditor strategy below is log-inspection rather than replay.

## Downstream tool determinism table
| Downstream tool | Deterministic? | Citation-verification strategy |
|---|---|---|
| `search_evidence` (this skill) | Yes — pure file read + lexical scoring | LOG-INSPECT: auditor re-reads the cited byte range from the recorded `path` + `line_range` and checks the citation text is a substring. No re-call. |
| `fetch_evidence_passage` (this skill) | Yes — pure file read by corpus id + line range | LOG-INSPECT: auditor re-reads the same line range and checks the citation text is a substring. |
| `pubmed_search_skill` | No — live API, paginated, ranked | REPLAY: auditor re-issues the recorded query and checks the cited PMID still appears in the top-N. |
| `oncokb_query_skill` | No — live API, versioned KB | REPLAY: auditor re-issues the gene/variant query and checks the cited level/recommendation matches. |
| Legacy `search_nccn` / `search_guideline` | Yes (when not retired) | LOG-INSPECT — same property as `search_evidence`. |
