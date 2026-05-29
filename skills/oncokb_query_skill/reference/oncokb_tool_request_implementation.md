# OncoKB Tool Request Implementation Notes

This repo exposes OncoKB to specialist agents through the registered LangChain
tool `oncokb_query_skill`, implemented in:

`skills/molecular_evidence_tools/scripts/api_tools.py`

The older CLI script is:

`skills/oncokb_query_skill/scripts/query_oncokb.py`

The CLI shows the same official endpoint shapes, but V9 agents do not call it
through bash. Runtime SA calls use the registered Python tool.

## Runtime Base URL

Current runtime base URL:

`https://www.oncokb.org/api/v1`

The tool sends:

`Authorization: Bearer <ONCOKB_API_KEY>`

## Official Endpoint Shapes Used

Protein mutation:

```text
GET /annotate/mutations/byProteinChange
params: hugoSymbol, alteration, tumorType, referenceGenome?
```

HGVS genomic expression:

```text
GET /annotate/mutations/byHGVSg
params: hgvsg, tumorType, referenceGenome?
```

Genomic location:

```text
GET /annotate/mutations/byGenomicChange
params: genomicLocation, tumorType, referenceGenome?
```

Copy number:

```text
GET /annotate/copyNumberAlterations
params: hugoSymbol, copyNameAlterationType, tumorType, referenceGenome?
```

Structural variant/fusion:

```text
GET /annotate/structuralVariants
params: hugoSymbolA, hugoSymbolB, tumorType, structuralVariantType, isFunctionalFusion, referenceGenome?
```

## Flexible Repair Parameters

Normal call:

```python
oncokb_query_skill(gene="EGFR", alteration="exon 19 deletion", tumor_type="Lung Adenocarcinoma")
```

If the first result has no level/options and official docs suggest a better
query, call again with simple override strings rather than nested JSON:

```python
oncokb_query_skill(
    gene="EGFR",
    alteration="exon 19 deletion",
    tumor_type="Lung Adenocarcinoma",
    endpoint_hint="protein_change",
    alteration_candidates="E746_A750del;L747_A750delinsP",
    tumor_type_candidates="Non-Small Cell Lung Cancer",
)
```

Useful overrides:

- `endpoint_hint`: `protein_change`, `hgvsg`, `genomic_change`, `fusion`, or
  `cna`.
- `alteration_candidates`: semicolon- or pipe-separated OncoKB alteration
  candidates, such as `E746_A750del;L747_A750delinsP`.
- `tumor_type_candidates`: semicolon- or pipe-separated OncoTree names/codes to
  try after the primary `tumor_type`.
- `reference_genome`: `GRCh37` or `GRCh38` when genomic coordinates are used.

The tool records every physical request in `attempted_queries`. A claim should
cite the matched query, not the originally guessed query.
