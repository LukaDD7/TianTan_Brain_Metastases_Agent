# PubMed Response Interpretation

## Ranking

The tool returns two ranking layers:

1. `pmid_ranked_list`: NCBI PubMed `sort=relevance` order.
2. Local deterministic enrichment in each article.

Local scoring is transparent and designed for triage, not as a clinical evidence
grade:

- Title query-term match: higher weight.
- Abstract query-term match: lower weight.
- Explicit CNS/brain-metastasis context when the query asks for CNS evidence.
- Clinical study markers such as trial, randomized, cohort, phase I/II/III.
- Review/guideline marker when background synthesis is useful.
- Recency bonus for 2020 or later.
- Small bonus for PubMed's original rank.

Fanout mode adds:

- `query_hits`: which query variants retrieved the article.
- `query_variant_count`: how many variants retrieved it.
- `batch_relevance_score`: best single-query score plus a small coverage bonus.

## What Counts As Evidence

Search results include a compact `abstract_snippet` and `abstract_snippet_truncated`.
When truncated, read selected PMIDs with `pubmed_fetch_pmids_skill(pmids=[...])`.
The exact fetch returns `articles[].abstract` (complete PubMed abstract text) and
`abstract_sections` (original label/category plus text). Read the relevant results
and population/endpoint boundaries before claiming a PFS, DOR, confidence interval
or safety finding. Complete abstract text is not full article text. If
`abstract_available=false`, no abstract was supplied; do not infer a negative result.

Positive evidence:

- PMID returned by the tool.
- Title/abstract sentence directly states the studied drug, tumor, CNS context,
  safety signal, PK finding, or testing implication.
- Study type is appropriate to the claim.

Weak evidence:

- Non-CNS article used to support only general systemic efficacy.
- Review article without primary data.
- Case report or small case series.
- Preclinical study for a clinical recommendation.

No evidence:

- No returned PMIDs for the exact query.
- Returned article is about a different drug or disease.
- Abstract lacks the claimed endpoint.
- Tool result only supports a general mechanism, not the specific patient claim.

## Citation

Use:

```text
[PubMed: PMID <number>]
```

For `CitedClaim` provenance:

```json
{
  "tool_name": "pubmed_search_skill",
  "tool_args": {"queries": ["ivonescimab colorectal cancer"], "max_results_per_query": 5},
  "verification_method": "pubmed_abstract_match",
  "source_core_summary": "<one concise supporting title/abstract sentence>"
}
```

For bounded fanout:

```json
{
  "tool_name": "pubmed_search_skill",
  "tool_args": {
    "queries": ["ivonescimab colorectal cancer", "AK112 colorectal cancer"],
    "max_results_per_query": 5
  }
}
```

Do not cite deterministic scores as clinical evidence. Scores only explain why
the article was surfaced.
