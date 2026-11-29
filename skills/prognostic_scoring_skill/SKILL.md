---
name: prognostic-scoring
version: 1.0.0
category: clinical_decision_support
description: |
  [FUNCTION]: Deterministic disease-specific GPA applicability checker and calculator for brain metastases prognosis.
  [VALUE]: Selects the correct tumor-specific GPA family (NSCLC, Breast, Melanoma, GI, RCC, SCLC), refuses unsupported primaries, and returns missing factors instead of guessing prognosis.
  [TRIGGER_HOOK]: Called by the V9 graph before Orchestrator final synthesis. The Orchestrator interprets its structured output in prognostic_assessment.
  [DATA_SOURCE]: Sperduto et al., JCO 2020 summary report (PMID: 32931399) — updated diagnosis-specific GPA framework.
---

# Prognostic Scoring Skill: Disease-Specific GPA Protocol

## Identity & Core Rule
You are calling a deterministic scoring script. The output is calculated from a tumor-specific GPA model, NOT from LLM reasoning. If required variables are missing, the script returns `can_calculate=false`; do not impute values.

## Execution Command
```bash
python /skills/prognostic_scoring_skill/scripts/calculate_ds_gpa.py \
    --tumor_type "<TYPE>" \
    --kps "<KPS>" \
    [--age <AGE>] \
    [--n_brain_mets <N>] \
    [--ecm <yes|no>] \
    [--molecular <positive|negative>] \
    [--breast_subtype "<SUBTYPE>"] \
    [--braf <positive|negative>] \
    [--json]
```

## Factor Collection Checklist (MANDATORY before calling)

Before executing, extract these values from the patient record:

| Factor | Source in Patient Record | Required For |
|:-------|:------------------------|:-------------|
| `--tumor_type` | 病理诊断 | ALL |
| `--kps` | 体力状态 (KPS/ECOG) | ALL |
| `--age` | 年龄 | NSCLC, GI, SCLC |
| `--n_brain_mets` | 影像报告（脑MRI） | NSCLC, GI, Melanoma, RCC, SCLC |
| `--ecm` | PET-CT / 分期报告 | NSCLC, GI, SCLC |
| `--molecular` | 基因检测报告 | NSCLC (EGFR/ALK) |
| `--breast_subtype` | IHC/FISH 报告 | Breast |
| `--braf` | 基因检测报告 | Melanoma |

Supported model selection:
- NSCLC -> Lung-molGPA / updated lung DS-GPA.
- Breast -> Breast-GPA.
- Melanoma -> Melanoma-GPA.
- GI cancers (gastric/GEJ, colorectal, esophageal) -> GI-GPA.
- RCC -> RCC-GPA.
- SCLC -> SCLC-GPA.
- Unknown or unsupported primary -> no numeric GPA; return missing/unsupported status.

## ECOG to KPS Mapping (if KPS not directly available)
| ECOG | KPS Range |
|:-----|:---------|
| 0 | 100 |
| 1 | 70-80 |
| 2 | 50-60 |
| 3 | 30-40 |
| 4 | 10-20 |

## Example Calls

**NSCLC with EGFR mutation:**
```bash
python /skills/prognostic_scoring_skill/scripts/calculate_ds_gpa.py \
    --tumor_type "NSCLC" --kps "80" --age 58 \
    --n_brain_mets 2 --ecm yes --molecular positive
```

**HER2+ Breast Cancer:**
```bash
python /skills/prognostic_scoring_skill/scripts/calculate_ds_gpa.py \
    --tumor_type "Breast" --kps "90" \
    --breast_subtype "HER2+HR+"
```

**GI cancer with extracranial metastases:**
```bash
python /skills/prognostic_scoring_skill/scripts/calculate_ds_gpa.py \
    --tumor_type "胃/贲门腺癌" --kps "60" --age 57 \
    --n_brain_mets 2 --ecm yes --json
```

## Citation Format
The script output contains the citation. Copy it verbatim:
```
[Local: prognostic_scoring_skill/scripts/calculate_ds_gpa.py] + [PubMed: PMID 32931399]
```
