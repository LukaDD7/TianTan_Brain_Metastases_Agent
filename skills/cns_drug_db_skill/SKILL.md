---
name: cns-drug-db
description: "Deterministic local database lookup for CNS drug penetration parameters (CSF/plasma ratio, penetrance class, intracranial ORR). MUST be called before recommending any systemic agent for CNS metastases — CNS penetrance must never be inferred from memory."
allowed_tools: ["cns_drug_db_skill"]
---

## Tool Purpose

This skill exposes the registered Python tool `cns_drug_db_skill`.
It performs a deterministic lookup against `skills/cns_drug_db_skill/data/cns_penetration_db.json`.
Use it whenever CNS activity is part of selecting, comparing, accepting, or rejecting systemic therapy for brain metastases.

---

## MUST CALL WHEN

- Any systemic agent (TKI, chemotherapy, immunotherapy, ADC) is being recommended or discussed for a patient with CNS metastases.
- You are comparing two or more drugs and CNS penetrance is a differentiating factor (e.g., osimertinib vs. gefitinib; lorlatinib vs. alectinib).
- OncoKB returns multiple Level 1/2 drugs and you must select the most appropriate for brain metastases.
- CNS penetrance or intracranial response rate is cited in the report — the value must come from this database, not training data.

Call this skill once per drug being evaluated for CNS activity.

---

## MUST NOT infer from training data

- CSF/plasma penetration ratios for any drug (e.g., do NOT write "osimertinib probably has good CNS penetrance").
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

Example:
```python
cns_drug_db_skill(drug_name="osimertinib")
```

Drug names should be lowercase generic names (e.g., `osimertinib`, `lorlatinib`, `trastuzumab deruxtecan`).

---

## Output Format

The tool returns a JSON string. Important fields:

| Field | Meaning |
|---|---|
| `status` | `success` when the local DB has a matching drug; `no_hits` when not curated |
| `drug_name` | Matched drug name |
| `csf_plasma_ratio` | Numeric ratio if available |
| `csf_penetration` | Local class/descriptor of CNS penetration |
| `cns_orr_percent` | Intracranial ORR percentage when curated |
| `key_study`, `pmid` | Supporting trial/publication metadata |

**Decision rules after receiving output:**

- `penetrance_class: "high"`: Drug is preferred for CNS metastases — annotate explicitly in report.
- `penetrance_class: "low"` or `"none"`: Drug should not be the primary CNS recommendation; escalate to a higher-penetrance alternative if one exists.
- If two drugs have the same evidence level, prefer the one with higher `penetrance_class`.

**Citation format:**
When using this in an SA `CitedClaim`, include:

```json
{
  "citation": "Local CNS penetration DB: {drug_name}",
  "citation_type": "local_guideline",
  "tool_name": "cns_drug_db_skill",
  "tool_args_json": "{\"drug_name\":\"osimertinib\"}",
  "source_core_summary": "{CSF ratio / CNS ORR / key study summary}"
}
```

If `status=no_hits`, do not cite it as positive evidence. Use PubMed or drug-label evidence for CNS activity instead.
