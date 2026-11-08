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
  guideline_corpus: str | None    # Selected corpus_id from list_evidence_corpora()

Output:
  RadiationOutput (schemas/v6_expert_schemas.py lines 320–365)
    is_radioresistant_histology: bool
    radiation_modality: "SRS" | "fSRT" | "WBRT" | "Hippocampal-sparing WBRT" | "none"
    dose_fractionation: str                  # e.g. "24Gy/1f", "30Gy/10f"
    dose_dual_track_verified: bool           # True only after independent traceable evidence confirms dose
    radionecrosis_risk_score: float | null  # 0.0–1.0, or null = "not computed, no score" (see limitations)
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
print(result.dose_dual_track_verified)   # True only if independent traceable evidence confirmed dose
```

## Dose Evidence Protocol

1. Call `list_evidence_corpora()` and choose a CNS guideline/review corpus.
2. Call `search_evidence(query, corpus_id, max_results)` for modality, dose,
   fractionation, or size-threshold evidence.
3. Call `fetch_evidence_passage(corpus_id, start_line, end_line)` for final
   source context. Fetches are capped at 100 physical lines.
4. Use `pubmed_search_skill(queries=[...], max_results_per_query=...)` only to
   supplement or fill gaps when guideline evidence is insufficient.

Set `dose_dual_track_verified = true` only when independent traceable evidence
confirms the same dose/fractionation. If verification is incomplete, set it to
false and disclose the gap.

## Known Limits

- The local guideline corpus must be current. If no guideline passage supports
  the selected dose, use PubMed only as supplement/fallback and mark
  `dose_dual_track_verified = false` unless independent traceable support is found.
- Maximum 35 tool calls — complex multi-lesion cases with multiple alternative regimens
  may exhaust the budget before all alternatives are verified. The SA will verify the
  primary recommendation and skip secondary alternatives.
- `radionecrosis_risk_score` must be null unless a validated radionecrosis prediction
  model with all required input variables was actually retrieved and computed. A bare
  numeric estimate (e.g. 0.45 without a model) fails clinical audit. When null, put the
  qualitative risk wording in `local_rejected_alternatives` (that field reaches the
  clinical review projection; `reasoning` does not). Never use 0 as a "no score" sentinel.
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
