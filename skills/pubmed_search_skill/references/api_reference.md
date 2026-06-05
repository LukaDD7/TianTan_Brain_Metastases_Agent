# PubMed API Reference For MDT Agents

## API Family

The tool uses NCBI E-Utilities:

- `ESearch`: searches PubMed and returns a ranked PMID list.
- `EFetch`: fetches article XML for a comma-separated PMID list.

The registered runtime tool is:

- `pubmed_search_skill(queries, max_results_per_query=5)`

The CLI wrapper is:

```bash
PYTHONPATH=. python skills/pubmed_search_skill/scripts/search_pubmed.py \
  --query "ivonescimab colorectal cancer" --max-results 5
```

Repeat `--query` for batch fanout.

## Authentication And Rate Limits

The tool reads credentials with this precedence:

1. Environment variables.
2. `.env.local`.
3. `.env`.

Supported variables:

- `NCBI_API_KEY`
- `NCBI_EMAIL`

NCBI permits higher request rates with an API key. Without a key, conservative
usage should assume roughly 3 requests/second. With a key, NCBI commonly permits
up to 10 requests/second. The MDT graph should still keep query fanout bounded.

## Batch Semantics

ESearch accepts one query expression per request. `pubmed_search_skill` with
multiple `queries` does not send several independent queries in one ESearch
call. It performs bounded workflow fanout:

1. Run ESearch for each query variant.
2. For each query, batch EFetch the returned PMID list.
3. Deduplicate articles by PMID.
4. Preserve each query variant's hit list and rank.
5. Add deterministic relevance scores and match reasons.

## Returned Fields

Single-query output includes:

- `query`
- `query_translation`
- `sort`
- `total_count`
- `pmid_ranked_list`
- `api_key_used`
- `articles`

Each article includes:

- `pmid`
- `title`
- `journal`
- `year`
- `abstract_snippet`
- `doi`
- `pubmed_rank`
- `deterministic_relevance_score`
- `match_reasons`
- `exclusion_reasons`

Fanout output additionally includes:

- `queries`
- `per_query_results`
- `deduped_pmid_list`
- `query_hits`
- `query_variant_count`
- `batch_relevance_score`

## Error Semantics

- `status=error`: API/network/parsing problem or empty query list.
- `status=partial`: ESearch succeeded but EFetch failed; PMID list may still be useful for retry.
- `status=success` with empty `articles`: no returned PMIDs for this exact query and result cap.

No-hit is not proof that the evidence does not exist.
