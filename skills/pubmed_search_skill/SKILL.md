---
name: pubmed-search
description: "Fat Skill for deterministic NCBI PubMed literature search. Use when clinical claims need PMID-grounded evidence, query fanout, CNS/PK evidence, emerging therapy data, safety context, or fallback support after guideline/OncoKB/label evidence is insufficient."
allowed_tools: ["pubmed_search_skill", "normalize_drug_name_skill"]
---

# PubMed Search Skill

This skill retrieves auditable PubMed evidence. The agent chooses the clinical
question and interprets abstracts; deterministic Python handles API calls,
credential loading, batched PMID fetch, parsing, ranking metadata, redaction, and
provenance.

## Progressive Disclosure

Read these files only when needed:

- `references/api_reference.md`: NCBI E-Utilities endpoints, authentication, rate limits, and batch semantics.
- `references/query_examples.md`: good/bad/borderline query variants for brain-metastasis MDT use.
- `references/response_interpretation.md`: returned fields, ranking semantics, evidence gaps, and citation rules.

## Role And Lane

Use PubMed to support claims that require primary literature or recent reviews:

- CNS penetration, intracranial response, PK/CSF/BBB evidence.
- Trial efficacy or safety evidence not sufficiently covered by local guidelines.
- Emerging drugs, antibody-drug conjugates, bispecific antibodies, novel combinations, resistance mechanisms, or rare tumor contexts.
- Evidence gaps where OncoKB, drug labels, local CNS DB, or local guidelines are empty or insufficient.

Do not use PubMed to replace authoritative sources when the claim is a regulatory
label statement, OncoKB level, or local guideline recommendation. Use it as an
additional source or fallback.

## Mental Representation Before Searching

Before calling PubMed, extract:

- Raw patient-record drug name and normalized drug name.
- Primary tumor type and histology.
- Brain-metastasis context: active CNS disease, leptomeningeal disease, prior SRS/WBRT, post-progression state, or unknown.
- Intent: `pk_cns`, `intracranial_efficacy`, `trial_efficacy`, `resistance`, `safety`, `testing`, `rare_case`, or `review_context`.
- Whether the claim needs a trial, review, case report, PK study, or safety label supplement.

For Chinese, brand, or research-code drug names, first call:

```python
normalize_drug_name_skill(drug_name="<raw drug name>")
```

Use `canonical_drug_name` and `aliases_tried` in queries. Preserve the raw name
in reasoning. Important example: `依沃西单抗` is `ivonescimab` / `AK112` /
`SMT112`; it is not `ivosidenib`, `TIBSOVO`, or `艾伏尼布`.

## Tool Protocol

### Single focused query

```python
pubmed_search_skill(queries=["<focused PubMed query>"], max_results_per_query=5)
```

Use when one clinical expression is enough.

### Bounded query fanout

```python
pubmed_search_skill(
  queries=[
    "<canonical drug> <tumor> brain metastases",
    "<drug alias or research code> <tumor>",
    "<canonical drug> CNS"
  ],
  max_results_per_query=5
)
```

Use batch fanout when the first query could fail because of naming variation,
research codes, CNS wording, tumor synonyms, or intent-specific terms. Keep it
bounded: normally 2-4 query variants, maximum 5. Do not repeat equivalent
queries.

## Query Strategy

Start with clinically simple terms. PubMed automatic term mapping can often
expand common disease names better than over-constrained handcrafted Boolean
queries.

Good sequence:

1. Canonical drug + disease: `ivonescimab colorectal cancer`.
2. Alias/code + disease: `AK112 colorectal cancer`.
3. CNS intent: `ivonescimab brain metastases` or `ivonescimab CNS`.
4. Mechanism/class only if drug has few hits: `PD-1 VEGF bispecific colorectal cancer`.
5. Safety intent: `<drug> adverse events platelet renal hepatic`.

Change one meaningful variable at a time: drug synonym, tumor synonym, CNS
wording, evidence type, or date/study filter.

## Stop Conditions

Do not stop just because one PMID exists. Stop when:

- The preferred claim and major alternative/rejected option are supported or explicitly marked as evidence gaps.
- CNS/PK/safety claims have either a returned PMID or a disclosed no-hit.
- Additional query variants would duplicate the same source family.
- The budget is exhausted and remaining gaps are recorded.

If PubMed returns no hits, it means no hit for that query and top-N settings. It
does not prove absence of evidence.

## Ranking And Interpretation

The tool preserves PubMed's original `sort=relevance` PMID order in
`pmid_ranked_list`. It also adds deterministic local fields to each article:

- `pubmed_rank`: NCBI rank within that query.
- `deterministic_relevance_score`: local transparent score based on title/abstract term matches, CNS context, study markers, recency, and PubMed rank bonus.
- `match_reasons`: why the article scored.
- `exclusion_reasons`: missing CNS context, old article, or similar cautions.
- In fanout mode: `query_hits`, `query_variant_count`, and `batch_relevance_score`.

Use `match_reasons` to decide which abstract is most relevant, but cite the PMID
and the supporting abstract sentence, not the score.

## Citation Contract

For every PubMed-derived `CitedClaim`:

- `citation`: `PMID:<number>` or `[PubMed: PMID <number>]`.
- `tool_name`: `pubmed_search_skill`.
- `tool_args`: exact query/queries and max result setting used.
- `source_core_summary`: one title/abstract sentence directly supporting the claim.
- `verification_method`: `pubmed_pmid_check` or `pubmed_abstract_match`.
- `verified`: true only if the PMID was returned by the tool in this session or carried forward from an upstream verified citation.

Do not cite PMIDs from memory, guideline reference lists, or model knowledge
unless they were returned by the tool or provided as verified upstream evidence.

## Completion Criteria

The PubMed portion is complete when the agent can state:

- What exact query variants were tried.
- Which PMIDs were returned and why the selected ones are relevant.
- Which claims are supported, weakly supported, or still evidence gaps.
- What PubMed did not establish.
- How the citation can be replayed.
