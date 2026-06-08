---
name: cns-drug-db
description: "Deterministic local database lookup for CNS drug penetration parameters (CSF/plasma ratio, penetrance class, intracranial ORR). MUST be called before recommending any systemic agent for CNS metastases — CNS penetrance must never be inferred from memory."
allowed_tools: ["cns_drug_db_skill", "pubmed_fetch_pmids_skill", "pubmed_search_skill"]
---

## Tool Purpose

This skill exposes the registered Python tool `cns_drug_db_skill`.
It performs a deterministic lookup against `skills/cns_drug_db_skill/data/cns_penetration_db.json`.
Use it whenever CNS activity is part of selecting, comparing, accepting, or rejecting systemic therapy for brain metastases.

This is a small curated local evidence cache, not a comprehensive pharmacology
knowledge base. Treat `status=no_hits` as "not curated locally", not as proof that
the drug has no CNS activity or no published CNS evidence.

When a local entry returns PMID pointers, treat those PMIDs as evidence pointers
that still need replay. Call `pubmed_fetch_pmids_skill(pmids=<pmid list>)` and
only use the local CNS value as positive evidence if at least one fetched
title/abstract plausibly matches the same drug and CNS/brain metastasis/PK or
intracranial efficacy context.

---

## MUST CALL WHEN

- Any patient-specific systemic agent (TKI, chemotherapy, immunotherapy, ADC) is being recommended or discussed for a patient with CNS metastases.
- You are comparing two or more patient-specific drugs and CNS penetrance is a differentiating factor.
- OncoKB returns multiple Level 1/2 drugs and you must select the most appropriate for brain metastases.
- CNS penetrance or intracranial response rate is cited in the report — the value must come from this database, not training data.

Call this skill once per drug being evaluated for CNS activity. Do not call it for
example drugs or drugs from a different tumor/mutation context.

---

## MUST NOT infer from training data

- CSF/plasma penetration ratios for any drug (e.g., do NOT write
  "`<drug>` probably has good CNS penetrance").
- Penetrance class (high / medium / low / none) for any agent.
- Intracranial objective response rate (iORR) from memory.
- Whether a drug's CNS activity is supported by clinical data vs. preclinical only.
- Any quantitative CNS pharmacokinetic parameter.

---

## Query Protocol

Call the registered tool directly. One drug per call.

```python
cns_drug_db_skill(drug_name="{generic_drug_name}")
```

Example placeholder:
```python
cns_drug_db_skill(drug_name="<patient_specific_candidate_drug>")
```

Drug names should be lowercase generic names from the current patient's explicit
candidate list.

---

## Output Format

The tool returns a JSON string. Important fields:

| Field | Meaning |
|---|---|
| `status` | `success` when the local DB has a matching drug; `no_hits` when not curated |
| `drug_name` | Matched drug name |
| `csf_plasma_ratio` | Numeric ratio if available |
| `csf_plasma_ratio_range` | Reported range when curated |
| `csf_penetration` | Local class/descriptor of CNS penetration |
| `cns_penetration_rating` | Local qualitative rating when curated |
| `cns_orr_percent` | Intracranial ORR percentage when curated |
| `cns_dcr_percent`, `cns_pfs_improvement`, `cns_pfs_months` | Other intracranial efficacy fields when curated |
| `key_study`, `pmid`, `last_reviewed` | Supporting trial/publication metadata and local curation date |

**Decision rules after receiving output:**

- Do not reduce CNS activity to one field. CSF/plasma ratio, intracranial ORR,
  CNS PFS, and label/guideline context answer different questions.
- If the local DB returns a qualitative field such as `csf_penetration` or
  `cns_penetration_rating`, cite that exact field name and value.
- If two patient-specific drugs have similar oncologic evidence, CNS activity can
  be a differentiator only when supported by curated local data or PubMed/label
  fallback evidence.

**Citation format:**
When using this in an SA `CitedClaim`, include:

```json
{
  "citation": "Local CNS penetration DB: {drug_name}",
  "citation_type": "local_guideline",
  "tool_name": "cns_drug_db_skill",
  "tool_args_json": "{\"drug_name\":\"<patient_specific_candidate_drug>\"}",
  "source_core_summary": "{CSF ratio / CNS ORR / key study summary}"
}
```

If `status=no_hits`, do not cite it as positive evidence. Use guideline/review
search and PubMed PK / intracranial efficacy evidence for CNS activity instead,
and label the final statement as an evidence gap if no auditable source is found.
