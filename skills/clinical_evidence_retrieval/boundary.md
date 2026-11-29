# Latent / Deterministic Boundary — clinical_evidence_retrieval

## Latent (LLM judgment)
| Step | Who | What |
|---|---|---|
| Pick candidate corpus | Caller SA | Read `list_evidence_corpora()` output and choose the guideline/review source that is clinically relevant. |
| Pick `query` | Caller SA | Decide what clinical fact is being asked. |
| Expand context | Caller SA | Decide whether a `search_evidence` hit needs `fetch_evidence_passage`. |
| Use sibling evidence tools | Caller SA | Decide when guideline text is insufficient and OncoKB/PubMed/drug labels are needed. |

## Deterministic (Python code)
| Step | What |
|---|---|
| Corpus discovery | Combine manually curated practice/review corpora with auto-discovered Markdown files under the guideline directory. |
| Visibility filter | Apply any registered visibility scope, usually all local guideline corpora for clinical SAs. |
| Tier order | Practice-first ordering only in legacy context/all-corpus compatibility mode. Concrete `corpus_id` searches inspect only that source. |
| Passage match | Case-insensitive fixed-window lexical scoring over .md text. |
| Provenance | `corpus_id`, `path`, `line_range`, `tier_hit`. |
| Bounded reading | `search_evidence` returns compact windows; `fetch_evidence_passage` clips at 100 physical lines. |

## Determinism property
Every call is a pure function of `(query, corpus_id, max_results,
allowed_scopes)` plus the bytes-on-disk of the .md files.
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
