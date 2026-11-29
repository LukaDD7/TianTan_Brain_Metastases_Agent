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

## Result Classes

`api_status` reports whether the live OncoKB API was actually called and
returned a parseable payload:

- `success`: API returned a payload; now inspect annotation fields.
- `not_called`: local validation rejected the input before API access.
- `error`: network/auth/API failure; do not infer OncoKB evidence.

`status` is kept for compatibility with the evidence replay layer, but it is
not enough for clinical interpretation. Interpret the more specific
`annotation_status` / `result_class` before writing a clinical claim:

- `therapeutic_annotation`: OncoKB returned a sensitive/resistance level or
  therapy options. This can support a treatment-level OncoKB claim.
- `biological_annotation_only`: OncoKB returned oncogenicity or mutation-effect
  information, but no therapy level/options. This can support biology claims
  such as oncogenic gain-of-function, but not a drug recommendation.
- `no_oncokb_annotation`: OncoKB returned no therapy level/options and no
  non-unknown oncogenicity/effect annotation for the attempted queries. This is
  a query limitation, not proof that no clinical treatment exists.

Related fields:

- `therapeutic_implications_available`
- `biological_annotation_available`
- `empty_result_reason`
- `attempted_queries`

The wrapper continues trying tumor-type and alteration aliases until it finds a
therapeutic annotation. A biological-only first hit does not stop retry, because
the next alias may still map to a therapy-level annotation.
