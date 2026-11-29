# OncoKB API Query Reference

This is a local, compact reference for specialist agents. It summarizes the
official OncoKB API input contract and the clinician-style workflow for turning
a molecular pathology report into an auditable OncoKB query.

Official sources:

- OncoKB API documentation: https://api.oncokb.org/
- OncoKB API annotation endpoint examples: https://api.oncokb.org/oncokb-website/api
- OncoKB Swagger UI: https://www.oncokb.org/swagger-ui/index.html
- OncoKB FAQ: https://faq.oncokb.org/
- OncoTree tumor type browser: http://oncotree.mskcc.org

Local companion references:

- `oncokb_api_info_official_2026-05-14.md`: local copy of the official API Info page.
- `oncokb_tool_request_implementation.md`: V9 registered-tool request mapping and override parameters.

## What Doctors Usually Start From

Clinicians usually start from the pathology or NGS report, not from an API
endpoint. Extract:

1. Tumor diagnosis and histology: for example lung adenocarcinoma, colorectal
   adenocarcinoma, melanoma, glioma.
2. Biomarker category:
   - SNV/indel/protein change: EGFR L858R, KRAS G12V, BRAF V600E.
   - Exon class reported by clinical shorthand: EGFR exon 19 deletion.
   - Fusion/rearrangement: EML4-ALK fusion, CD74-ROS1 fusion.
   - Copy-number alteration: ERBB2 amplification, MET amplification, CDKN2A
     deletion.
   - Genomic location or HGVSg: 7:g.140453136A>T or MAF-style genomic
     coordinates.
3. Whether the finding is positive, negative, equivocal, or merely a control
   statement. Query only explicit positive/non-negative tumor findings.
4. Whether the finding is a molecular alteration versus an IHC/receptor status.
   IHC-only ER/PR/HER2/MMR/MSI descriptions are clinical pathology findings,
   not OncoKB mutation/CNA endpoint inputs.

## Official API Input Concepts

OncoKB mutation annotation endpoints expect a tumor type using OncoTree naming:
OncoTree code, OncoTree name, or OncoTree main type. Internal repo corpus ids
such as `nsclc_oncogene` are not clinical tumor types.

For protein-change annotation, the official query concept is:

- `hugoSymbol`: HUGO gene symbol, for example `EGFR`.
- `alteration`: protein change, for example `L858R`, `V600E`, `R273C`, or
  `E746_A750del`.
- `tumorType`: OncoTree tumor type name/code/main type.

Other endpoint families include:

- `byHGVSg`: use when the report gives HGVS genomic notation such as
  `7:g.140453136A>T`.
- `byGenomicChange`: use when the report gives MAF-style genomic location:
  `chromosome,start,end,referenceAllele,variantAllele`.
- `structuralVariants`: use for fusions/rearrangements.
- `copyNumberAlterations`: use for amplification, gain, deletion, or loss.

## Agent Contract In This Repo

Normally call:

`oncokb_query_skill(gene=<gene>, alteration=<patient-report wording>, tumor_type=<clinical diagnosis>)`

Use the patient report wording for `alteration`. The Python tool owns endpoint
selection, URL construction, encoding, protein-change cleanup, and known alias
retry.

When the first call returns no auditable levels/options, the SA may make a
second, more explicit call using simple override strings:

`oncokb_query_skill(gene="EGFR", alteration="exon 19 deletion", tumor_type="Lung Adenocarcinoma", endpoint_hint="protein_change", alteration_candidates="E746_A750del;L747_A750delinsP", tumor_type_candidates="Non-Small Cell Lung Cancer")`

This exposes clinical flexibility without requiring nested JSON or bash.

Good tumor_type inputs:

- `Lung Adenocarcinoma`
- `Non-Small Cell Lung Cancer`
- `Colorectal Cancer`
- `Melanoma`
- `Glioma`
- `Breast Cancer`

Avoid passing local retrieval contexts as tumor_type:

- `nsclc_oncogene`
- `cns_general`
- `colorectal` if the precise diagnosis is available

If only an abbreviation is known, prefer the clinical expansion:

- NSCLC -> `Non-Small Cell Lung Cancer` or, when histology is known,
  `Lung Adenocarcinoma`.
- CRC/mCRC -> `Colorectal Cancer`.

## When To Override `alteration_type`

Leave `alteration_type="auto"` unless the report is ambiguous and the category
is clinically clear.

Use:

- `alteration_type="cna"` for explicit copy-number calls such as `CDKN2A
  deletion`, `MET amplification`, or `ERBB2 amplification`.
- `alteration_type="fusion"` only when the report clearly states fusion,
  rearrangement, or translocation and the automatic parser is likely ambiguous.
- `alteration_type="hgvsg"` only for HGVS genomic strings.

Do not use `alteration_type` to force a desired answer.

## Reading Tool Output

Trust positive fields only when they are present:

- `api_status`
- `annotation_status`
- `result_class`
- `highest_sensitive_level`
- `highest_resistance_level`
- `therapy_options`
- `oncogenic`
- `mutation_effect`
- `matched_alteration`

Interpret `api_status` first, then `annotation_status`/`result_class`:

- `api_status=success`: OncoKB returned a parseable payload.
- `api_status=not_called`: the tool rejected the input before API call, usually
  because the alteration was missing, invalid, or IHC/receptor-only.
- `api_status=error`: API/network/auth failure. Do not infer OncoKB evidence.

Interpret `annotation_status` / `result_class`:

- `therapeutic_annotation`: may support OncoKB treatment-level claims.
- `biological_annotation_only`: may support oncogenicity/mutation-effect claims,
  but not drug-level claims.
- `no_oncokb_annotation`: query limitation/no mapped OncoKB annotation. This is
  not proof that no treatment exists.

If levels and `therapy_options` are empty, treat it as a negative/limited tool
result, not as proof that no therapy exists. Check `attempted_queries` for tumor
type and alteration normalization. Consider a more clinically precise tumor
type, a corrected endpoint/alteration, disease guidelines, or current molecular
retesting if the case context is post-progression.

If a retry used a different `matched_alteration` or tumor type, cite the actual
matched query and disclose that normalization/alias fallback occurred when it
matters clinically.

## Common Clinical Examples

- Report: `EGFR 19外显子缺失`, lung adenocarcinoma.
  Call: `oncokb_query_skill(gene="EGFR", alteration="exon 19 deletion", tumor_type="Lung Adenocarcinoma")`.

- Report: `EGFR T790M`, NSCLC after first-generation EGFR TKI.
  Call: `oncokb_query_skill(gene="EGFR", alteration="T790M", tumor_type="Non-Small Cell Lung Cancer")`.

- Report: `KRAS G12V`, colorectal adenocarcinoma.
  Call: `oncokb_query_skill(gene="KRAS", alteration="G12V", tumor_type="Colorectal Cancer")`.

- Report: `CD74-ROS1 fusion`, lung adenocarcinoma.
  Call: `oncokb_query_skill(gene="ROS1", alteration="CD74-ROS1 fusion", tumor_type="Lung Adenocarcinoma")`.

- Report: `HER2 IHC 3+` in breast cancer.
  Do not query OncoKB with the IHC-only phrase. Use breast cancer guideline/
  pathology criteria for HER2-positive disease, and query OncoKB only if
  FISH/ISH/NGS reports `ERBB2 amplification` or an explicit ERBB2 mutation.
  If amplification is confirmed, call:
  `oncokb_query_skill(gene="ERBB2", alteration="amplification", tumor_type="Breast Cancer", alteration_type="cna")`.

- Report: `HER2 1+` or `HER2-low`.
  Do not query as actionable ERBB2 amplification unless FISH/ISH/NGS says
  amplification or mutation.
