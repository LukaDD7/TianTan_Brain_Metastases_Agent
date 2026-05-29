# radiation_sa — Documentation

## When to Use

Invoke `radiation_sa` when the MDT triage phase has determined that the patient
has CNS metastases requiring local therapy evaluation (`has_cns_metastases = True`).
It is a **Stage 2 therapeutic** specialist dispatched by `dispatch_stage_2()` after
imaging, primary-oncology, and molecular-pathology Stage 1 agents have completed.

Do not invoke this skill for:
- Surgical indication decisions (use `neurosurgery_sa`)
- Systemic therapy selection (use `primary-oncology-specialist`)
- Perioperative drug management (use `perioperative_safety_skill` via `neurosurgery_sa`)

## Contract Summary

```
Input:
  patient_input: str              # Raw patient record (authoritative)
  imaging_summary: str | None     # JSON from imaging-specialist (lesion_count, diameter, midline_shift)
  histology_summary: str | None   # JSON from primary-oncology-specialist (cancer_type, radioresistance)
  nccn_cns_path: str              # Path to NCCN CNS grep file (default: workspace/sandbox/NCCN_CNS.md)

Output:
  RadiationOutput (schemas/v6_expert_schemas.py lines 320–365)
    is_radioresistant_histology: bool
    radiation_modality: "SRS" | "fSRT" | "WBRT" | "Hippocampal-sparing WBRT" | "none"
    dose_fractionation: str                  # e.g. "24Gy/1f", "30Gy/10f"
    dose_dual_track_verified: bool           # True only after NCCN grep + VLM page render
    radionecrosis_risk_score: float          # 0.0–1.0
    radiation_citations: List[CitedClaim]    # NCCN-grounded, self-verified
    recommended_regimens: List[RecommendedRegimen]   # Structured dose records for guardrail
    historical_treatments: List[HistoricalTreatment] # Prior therapy — exempt from guardrail
    local_rejected_alternatives: List[str]
    kdp_votes: List[KDPVote]                 # local_therapy_modality, treatment_urgency
    decision_confidence: float               # 0.0–1.0
```

## Example

```python
from langchain_core.messages import SystemMessage, HumanMessage
from utils.llm_factory import get_subagent_client_langchain
from schemas.v6_expert_schemas import RadiationOutput

skill_md = open("skills_sa/radiation_sa/SKILL.md").read()
llm = get_subagent_client_langchain().with_structured_output(RadiationOutput)

result = llm.invoke([
    SystemMessage(content=skill_md),
    HumanMessage(content="Patient: 55yo male, melanoma brain met, single 1.8cm lesion, "
                         "no midline shift. Histology: radioresistant."),
])

print(result.radiation_modality)         # "SRS"
print(result.dose_fractionation)         # "24Gy/1f"
print(result.dose_dual_track_verified)   # True (if NCCN grep + VLM both confirmed)
```

## Dual-Track Dose Verification Protocol

1. **Track 1 (Grep)**: `grep -i "SRS\|Gy" workspace/sandbox/NCCN_CNS.md`
   → returns matching lines with page references.
2. **Track 2 (VLM)**: `pdf-inspector` renders the specific dose-table page (section `brain-c`)
   → VLM reads back Gy value from image.
3. Both tracks must return the same Gy value for `dose_dual_track_verified = true`.

If only Track 1 is available (PDF render fails), set `dose_dual_track_verified = false`
and add `[需专家复核]` to the relevant `radiation_citations` entry.

## Known Limits

- NCCN CNS pre-parsed file (`workspace/sandbox/NCCN_CNS.md`) must exist and be current.
  If file is absent, the SA falls back to `pubmed_search_skill` and marks
  `dose_dual_track_verified = false`.
- Maximum 35 tool calls — complex multi-lesion cases with multiple alternative regimens
  may exhaust the budget before all alternatives are verified. The SA will verify the
  primary recommendation and skip secondary alternatives.
- `radionecrosis_risk_score` is a clinical estimate; it is not a validated ML model output.
- Radioresistance classification (melanoma, RCC) is based on LLM semantic judgment of
  the histology summary; it may not cover rare histologies.

## Test Evidence

### Unit Tests (Gate 7)

```
$ PYTHONPATH=. pytest skills_sa/radiation_sa/tests/unit/ -v
(expected: all schema validation tests pass without LLM)
```

### Integration Tests (Gate 8)

```
$ PYTHONPATH=. pytest skills_sa/radiation_sa/tests/integration/ -v
(requires LLM API key — see utils/llm_factory.py for setup)
```

## Test Evidence

```
.......................                                                  [100%]
23 passed in 0.05s
```
