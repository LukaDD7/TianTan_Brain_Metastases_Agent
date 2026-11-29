# node_orchestrator_review

## Purpose

`node_orchestrator_review` is the Phase 2 entry point in the TiantanBM V9 LangGraph
pipeline. It synthesises the outputs of all invoked specialist agents (SAs) and the
structured debate outcome into a single, clinically coherent 9-module MDT Final Report
(`MDTFinalReport`).

The node is **SYNTHESIS ONLY**: it consolidates and paraphrases information already
produced by the SAs. It must not introduce new clinical facts, diagnoses, drug
recommendations, or citations.

## When it runs

After `node_debate` (if conflicts were detected) or directly after `aggregate_phase_1_5`
(if no conflicts), and before `node_evidence_audit`.

```
node_debate ─────────────────────────────────────────────────────────────────────┐
                                                                                 ▼
aggregate_phase_1_5 ──(conflicts_detected == 0)──▶ node_orchestrator_review ──▶ node_evidence_audit
```

## Inputs

| Field | Type | Source |
|---|---|---|
| `messages` | `List[BaseMessage]` | Full MDT session history (SA AIMessages + debate SystemMessage) |
| `sa_outputs` | `List[Dict]` | Structured SA output records from `call_specialist` nodes |
| `conflict_records` | `List[Dict]` | KDP conflict records from `node_conflict_calculate` + `node_debate` |

## Outputs

| Field | Type | Description |
|---|---|---|
| `final_report` | `str` | JSON-serialised `MDTFinalReport` (always valid JSON) |
| `messages` | `List[BaseMessage]` | Appends one `AIMessage(name="orchestrator")` with the report |

## 9-Module MDTFinalReport Schema

The report is structured as a Pydantic model with the following modules:

### Module 1 — `patient_summary` (PatientSummaryModule)
- `patient_demographics: str` — age, sex, comorbidities
- `primary_diagnosis: str` — tumour type and histology
- `kps_score: Optional[int]` — Karnofsky Performance Status (null if not stated)

Source: patient_input / triage output

### Module 2 — `imaging_assessment` (ImagingModule)
- `lesion_count: Optional[int]` — number of brain metastases
- `max_diameter_cm: Optional[float]` — maximum lesion diameter
- `mass_effect: str` — none / mild / moderate / severe / not reported
- `key_imaging_findings: str` — verbatim summary from imaging SA

Source: imaging-specialist SA

### Module 3 — `primary_tumor_assessment` (str)
Systemic disease control, prior treatment lines, CNS-penetrance assessment.

Source: primary-oncology SA

### Module 4 — `molecular_profile` (str)
Targetable mutations, OncoKB evidence levels, supplementary testing recommendations.
Must not infer biomarker status from treatment history.

Source: molecular-pathology SA

### Module 5 — `surgical_assessment` (str)
Surgical indication category (emergent / elective / not indicated), urgency,
contraindications, ASA class.

Source: neurosurgery SA

### Module 6 — `radiation_plan` (str)
Radiation modality (SRS / fSRT / WBRT / HA-WBRT), dose, fractionation,
radiotoxicity risk flags.

Source: radiation-oncology SA

### Module 7 — `systemic_therapy_recommendation` (str)
Drug name, line of therapy, CNS penetrance classification, perioperative holding parameters.
Must not recommend a drug not proposed by at least one SA.

Source: primary-oncology SA

### Module 8a — `mdt_consensus` (str)
Agreed treatment intent and primary plan from majority KDP vote positions.

### Module 8b — `dissenting_opinions` (Optional[str])
**Required** when any `conflict_record` has `escalated=True`.
Must name the dissenting SA, the KDP disputed, and the alternative position.
Null only when no escalated conflicts exist.

### Module 9 — `follow_up_protocol` (str)
Imaging re-assessment interval, response assessment standard (RANO-BM),
re-evaluation trigger criteria.

### Cross-cutting fields
- `overall_confidence: str` — synthesised from Kendall's W and EGR score if available
- `claim_citations: List[CitationRef]` — see Citation Passthrough Architecture below

## Citation Passthrough Architecture

### Why claim_citations must be preserved

`claim_citations` is the bridge between the orchestrator and the EGR (Evidence Grading
and Review) pipeline in `node_evidence_audit`. The auditor reads `final_report`, parses
`claim_citations`, and verifies each citation against PubMed / guideline databases.

If `claim_citations` is empty or truncated, the EGR pipeline cannot grade the report's
evidence base, and the overall EGR score will be deflated or undefined.

### How citations flow

1. **Extraction (pre-LLM, deterministic)**: `_extract_citations_from_sa_outputs(sa_outputs)`
   traverses all SA outputs and collects citations from these fields:
   - `imaging_citations` (imaging-specialist)
   - `oncology_citations` (primary-oncology)
   - `radiation_citations` (radiation-oncology)
   - `molecular_citations` (molecular-pathology)
   - `audit_findings` (evidence-auditor, if present)

2. **LLM instruction**: The synthesis prompt explicitly instructs the LLM to reproduce
   citations verbatim from the SA citation block appended to the prompt.

3. **Deterministic reinsertion (post-LLM)**: After `report.model_dump()`, if
   `claim_citations` is empty but extracted citations exist, the full extracted list is
   injected unconditionally:
   ```python
   if not report_dict.get("claim_citations") and citations:
       report_dict["claim_citations"] = citations
   ```
   This guard ensures citation integrity regardless of LLM output quality.

### CitationRef schema

```python
class CitationRef(BaseModel):
    claim: str           # The clinical claim text
    citation: str        # PMID, guideline section, or OncoKB entry
    evidence_level: str  # "Level 1" / "Level 2" / "Level 3" / "Level 4"
    source_agent: str    # Which SA produced this citation
    verified: bool       # SA self-verification flag
```

## Constraint: Synthesis Only, No New Clinical Facts

The orchestrator operates under a strict synthesis constraint derived from CLAUDE.md §5.3
and the node's system prompt:

- **Must NOT** introduce clinical diagnoses not in SA outputs.
- **Must NOT** recommend drugs or procedures not proposed by at least one SA.
- **Must NOT** infer biomarker status from treatment history.
- **Must NOT** fabricate PMIDs or guideline citations.
- **Must NOT** become a deep agent, ReAct loop, or tool-calling agent.

When an SA was not invoked at triage, the orchestrator writes exactly:
> "Not assessed — \<sa-name\> SA not invoked at triage."

for that module. It must not fill in the module from general knowledge.

## CLAUDE.md §5.3 compliance

This node is implemented as exactly **one LLM call** via `llm.with_structured_output(MDTFinalReport)`.
It must never be refactored into a deep agent. Any PR that converts this node into an
agent loop must be rejected at review.

## Known limits

- If the LLM does not fill a module (returns an empty string), the node does not retry.
  Module completeness is validated by `node_evidence_audit` at EGR scoring time.
- `dissenting_opinions` detection relies on the `escalated=True` flag being correctly
  set by `node_debate`; the orchestrator does not re-read raw conflict metrics.
- The synthesis prompt is inlined in the node function (not from a SKILL.md file).
  This is intentional for SYNTHESIS-ONLY nodes: the prompt is tightly coupled to the
  MDTFinalReport schema and must evolve in lock-step with schema changes.

## Test Evidence

```
$ PYTHONPATH=. python -m pytest nodes/node_orchestrator_review/tests/unit/ -v
```

See `tests/unit/test_node_orchestrator_review.py` for the full suite.
