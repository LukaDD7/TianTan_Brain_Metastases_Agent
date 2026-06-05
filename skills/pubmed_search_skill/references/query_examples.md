# PubMed Query Examples

## Drug Name Normalization

Before searching a Chinese or ambiguous drug name:

```python
normalize_drug_name_skill(drug_name="依沃西单抗")
```

Then search:

```python
pubmed_search_skill(
  queries=[
    "ivonescimab colorectal cancer",
    "AK112 colorectal cancer",
    "ivonescimab brain metastases"
  ],
  max_results_per_query=5
)
```

Do not search `ivosidenib` for `依沃西单抗`. `Ivosidenib` is a different drug.

## Good Queries

- `osimertinib brain metastases`
- `osimertinib CNS progression`
- `ivonescimab colorectal cancer`
- `AK112 colorectal cancer`
- `trastuzumab deruxtecan brain metastases breast cancer`
- `KRAS G12C colorectal cancer brain metastases`
- `capecitabine CNS brain metastases`
- `temozolomide colorectal cancer brain metastases`

## Too Narrow

Bad:

```text
ivonescimab refractory colorectal cancer brain metastases CSF pharmacokinetics platelet monitoring randomized phase III
```

Better:

```text
ivonescimab colorectal cancer
ivonescimab brain metastases
AK112 colorectal cancer
```

## Too Broad

Bad:

```text
brain metastases treatment
```

Better:

```text
colorectal cancer brain metastases systemic therapy
capecitabine colorectal cancer brain metastases
```

## Variant Fanout Patterns

Use 2-4 variants:

1. Canonical drug + tumor.
2. Drug alias/research code + tumor.
3. Canonical drug + CNS/brain metastases.
4. Mechanism/class + tumor when drug-specific evidence is sparse.

Avoid repeating variants with the same meaning:

```text
ivonescimab CNS
ivonescimab central nervous system
ivonescimab intracranial
```

Choose one or two CNS phrasings, then stop and disclose a gap if no hit.
