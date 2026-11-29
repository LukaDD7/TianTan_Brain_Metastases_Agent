# neurosurgery_sa — Documentation

## When to Use

Invoke `neurosurgery_sa` when the MDT triage phase has determined that the patient
has significant mass effect, hydrocephalus, or a midline shift suggesting surgical
intervention may be needed (`has_mass_effect_or_hydrocephalus = True`). It is a
**Stage 2 therapeutic** specialist dispatched by `dispatch_stage_2()` after imaging
and pathology Stage 1 agents have completed.

Do not invoke this skill for:
- Radiation dose/fractionation decisions (use `radiation_sa`)
- Systemic therapy selection (use `primary-oncology-specialist`)
- Molecular testing decisions (use `molecular-pathology-specialist`)

## Contract Summary

```
Input:
  patient_input: str           # Raw patient record (authoritative)
  imaging_summary: str | None  # JSON from imaging-specialist (midline_shift, diameter, count)
  current_medications: str | None  # Comma-separated medication list

Output:
  NeurosurgeryOutput (schemas/v6_expert_schemas.py lines 238–268)
    surgical_urgency: "emergency" | "elective" | "not_recommended"
    surgical_goal: "decompression" | "resection" | "biopsy" | "none"
    surgical_rationale: List[CitedClaim]   # Evidence-grounded; execution metadata is hydrated by Python
    anesthesia_risk_asa: int | null        # ASA I-IV as 1-4; null when not clinically supportable
    bleeding_risk_concern: bool
    medication_holding: List[str]          # From perioperative_safety_skill
    local_rejected_alternatives: List[str]
    kdp_votes: List[KDPVote]               # surgery_indication, treatment_urgency, local_therapy_modality
    decision_confidence: float             # 0.0–1.0
```

## Example

```python
from langchain_core.messages import SystemMessage, HumanMessage
from utils.llm_factory import get_subagent_client_langchain
from schemas.v6_expert_schemas import NeurosurgeryOutput

skill_md = open("skills_sa/neurosurgery_sa/SKILL.md").read()
llm = get_subagent_client_langchain().with_structured_output(NeurosurgeryOutput)

result = llm.invoke([
    SystemMessage(content=skill_md),
    HumanMessage(content="Patient: 65yo male, 4cm left frontal lobe metastasis, "
                         "midline shift 8mm. Current meds: aspirin 100mg, dexamethasone 4mg."),
])

print(result.surgical_urgency)   # "emergency"
print(result.medication_holding) # ["阿司匹林: 术前停药7天", ...]
```

## Known Limits

- `perioperative_safety_skill` database may not have entries for every novel targeted therapy.
  In that case, the SA outputs `[需专家复核]` in the relevant `medication_holding` entry.
- The SA does not independently verify imaging parameters; it trusts the imaging-specialist
  Stage 1 output. If imaging-specialist output is absent, it falls back to patient_input text.
- `decision_confidence` is self-assessed; it is not calibrated against outcomes data.
- Maximum 30 tool calls — complex multi-drug cases may hit the ceiling before all interactions
  are checked. The SA will output with available data and mark unchecked pairs.

## Test Evidence

### Unit Tests (Gate 7)

```
$ PYTHONPATH=. pytest skills_sa/neurosurgery_sa/tests/unit/ -v
(expected: all schema validation tests pass without LLM)
```

### Integration Tests (Gate 8)

```
$ PYTHONPATH=. pytest skills_sa/neurosurgery_sa/tests/integration/ -v
(requires LLM API key — see utils/llm_factory.py for setup)
```

## Test Evidence

```
................                                                         [100%]
16 passed in 0.05s
```
