# molecular_pathology_sa

## When to Use

Invoke `molecular_pathology_sa` when `needs_molecular_testing == True` in the MDTState triage output. This is triggered when the patient record contains explicit molecular findings (NGS/IHC/FISH/PCR results, or named gene+alteration/fusion/amplification) OR when critical driver gene status is missing for a tumor type with known targetable mutations (e.g., lung adenocarcinoma without EGFR/ALK/ROS1 results). The SA must NOT be invoked for imaging-only cases or when no molecular data exists and no testing gap is identified.

## Contract Summary

**Input** (`PatientInput` from `contracts/input.py`):
- `patient_text: str` — raw patient record (authoritative source)
- `ngs_report_text: Optional[str]` — pre-extracted NGS/IHC report text (optional)

**Output** (`MolecularOutput` from `schemas/v6_expert_schemas.py`):
- `reasoning: str` — mutation parsing and OncoKB evidence derivation chain
- `oncokb_evidence_level: Optional[str]` — highest OncoKB level found (Level 1–4, or null)
- `variant_details: List[str]` — list of identified variants (e.g., `["EGFR L858R", "TP53 mutation"]`)
- `further_testing_required: bool` — True if critical driver gene gaps remain
- `testing_priority: str` — clinical testing order or status summary
- `molecular_citations: List[CitedClaim]` — self-verifying OncoKB/PubMed citations
- `local_rejected_alternatives: List[str]` — excluded interpretations or testing options
- `kdp_votes: List[KDPVote]` — votes on `molecular_testing_need` and `systemic_therapy_class`
- `decision_confidence: float` — [0, 1]; high for Level 1/2, low for VUS or untested

## OncoKB Dependency

Every identified biomarker triggers a mandatory `oncokb_query_skill(gene, alteration, tumor_type)` call. Results populate `oncokb_evidence_level` and each `CitedClaim` in `molecular_citations`. If OncoKB returns no result, the claim is flagged `[需专家复核]` and `verified=False`.

## Example

```python
from schemas.v6_expert_schemas import MolecularOutput

result = MolecularOutput.model_validate({
    "reasoning": "EGFR L858R identified in lung adenocarcinoma. OncoKB query returned Level 1.",
    "oncokb_evidence_level": "Level 1",
    "variant_details": ["EGFR L858R"],
    "further_testing_required": False,
    "testing_priority": "核心驱动基因检测已完成",
    "molecular_citations": [{
        "claim": "EGFR L858R对奥希替尼敏感 (OncoKB Level 1)",
        "citation": "[OncoKB: EGFR L858R]",
        "source_core_summary": "OncoKB Level 1: EGFR L858R → Osimertinib (Sensitivity)",
        "evidence_level": "Level 1",
        "claim_type": "gene_drug_response",
        "citation_type": "oncokb",
        "verification_method": "oncokb_api",
        "verification_evidence": "OncoKB API Level 1, Oncogenic, Osimertinib sensitivity",
        "verified": True,
        "source_agent": "molecular-pathology-specialist",
    }],
    "local_rejected_alternatives": [],
    "kdp_votes": [{
        "kdp_id": "molecular_testing_need",
        "chosen_option": "Targeted_Panel",
        "confidence": 0.9,
        "evidence_level": "Level 1",
        "rationale_summary": "EGFR L858R confirmed; targeted panel sufficient",
    }],
    "decision_confidence": 0.92,
})
```

## Known Limits

- Cannot interpret variants of uncertain significance (VUS) without explicit OncoKB evidence; these are flagged with `[需专家复核]` and low `decision_confidence`.
- Does NOT interpret imaging, PET-CT, or pathology slide images — that is imaging_sa's domain.
- Does NOT decide systemic therapy regimen — it votes on `systemic_therapy_class` KDP only.
- `pdf-inspector` is forbidden; this SA cannot access guideline PDFs.
- Maximum 8 tool calls per invocation; very complex multi-mutation panels may require manual expert review if budget is exhausted.
- Prior targeted therapy use (without confirmed biomarker) is treated as "疑似/需复核", not as evidence of a known variant.

## Test Evidence

```
# Run after implementation:
PYTHONPATH=. pytest skills_sa/molecular_pathology_sa/tests/ -v
```

See `tests/unit/test_molecular_pathology_sa.py` for schema validation tests.
See `tests/integration/test_molecular_pathology_sa_e2e.py` for live LLM tests (requires ANTHROPIC_API_KEY).

## Test Evidence

```
.......................                                                  [100%]
23 passed in 0.05s
```
