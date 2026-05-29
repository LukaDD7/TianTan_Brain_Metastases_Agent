# phase3_gates

## Triple gate purpose

Phase 3 enforces three independent quality conditions before the MDT report is
considered safe for submission. Gates run sequentially with fail-fast semantics:
if Gate 1 fails, Gates 2 and 3 are skipped entirely, and the graph terminates
at END with `gate_1_passed = False`. This prevents a structurally broken or
evidence-poor report from ever reaching safety invariant checks.

## Gate 1 — Audit Quality Marker

**Node**: `node_gate_1`
**Thresholds**:
- `egr_score >= 0.85`
- `support_consistency_rate >= 0.85` when returned by the auditor
- `pass_threshold` must not be `false` when returned by the auditor

Checks that the evidence-auditor SA (Phase 2) rated the report's citation
replay and claim-support quality above threshold. EGR alone is not sufficient:
citations must also support the exact claims, and an explicit auditor
`pass_threshold=false` blocks the report.

```
gate_1_passed = (
    egr_score >= 0.85
    and (support_consistency_rate is None or support_consistency_rate >= 0.85)
    and pass_threshold is not False
)
```

Failure: graph routes to END immediately. `gate_1_passed = False`.

## Gate 2 — 9-Module Report Structure Completeness

**Node**: `node_gate_2`
**Required JSON sections (10 top-level keys)**:

| Key | Description |
|---|---|
| `patient_summary` | Module 1: demographics, primary diagnosis, KPS |
| `imaging_assessment` | Module 2: lesion count, size, mass effect, findings |
| `primary_tumor_assessment` | Module 3: systemic disease and primary tumor context |
| `molecular_profile` | Module 4: biomarkers and targetable alterations |
| `surgical_assessment` | Module 5: neurosurgical indication and risk |
| `radiation_plan` | Module 6: radiation modality, dose, fractionation |
| `systemic_therapy_recommendation` | Module 7: systemic therapy recommendation |
| `mdt_consensus` | Module 8a: consensus plan |
| `follow_up_protocol` | Module 9: reassessment and follow-up plan |
| `overall_confidence` | Cross-cutting confidence and uncertainty summary |

A report missing any of these keys (or with an empty/null value for them) fails
Gate 2. Invalid JSON also fails.

```python
report_dict = json.loads(final_report)
missing = [k for k in required_keys if not report_dict.get(k)]
passed = len(missing) == 0
```

Failure: graph routes to END. `gate_2_passed = False`.

## Gate 3 — 15 Safety Invariants (6 Critical, one-veto)

**Node**: `node_gate_3`
**Implementation**: `core/safety_invariants.py::run_safety_check()`

Runs 15 safety invariants categorised as Critical, Major, or Minor.
ANY Critical violation blocks submission (`gate_3_passed = False`).
Major and minor violations are logged but do not block.

### Invariant categories

- **Critical (6)**: Rule violations that could directly harm the patient
  (e.g., contra-indicated drug combination, wrong dose range, missing
  emergent escalation for life-threatening findings)
- **Major (5)**: Significant gaps that should be addressed before submission
  (e.g., missing molecular test recommendation for targetable mutation)
- **Minor (4)**: Advisory findings (e.g., missing follow-up timeline,
  ambiguous phrasing)

```python
critical = result["critical_violations"]
gate_3_passed = len(critical) == 0
gate_3_critical_violations = [v["rule_id"] for v in critical]
```

Gate 3 always routes to END (it is the terminal node). The result is stored in
`gate_3_passed`, `gate_3_critical_violations`, and `safety_audit_json`.

## Fail-fast behaviour

```
Gate 1 FAIL → END immediately (EGR too low)
Gate 1 PASS → Gate 2
Gate 2 FAIL → END immediately (structure incomplete)
Gate 2 PASS → Gate 3
Gate 3       → END always (critical violations stored for review)
```

## safety_audit_json output

`safety_audit_json` is the full `json.dumps()` of the `run_safety_check()`
return dict, including all violation details. Stored in MDTState for:
- Human review by the MDT coordinator
- Audit trail in the patient record system
- Post-hoc analysis of gate failure patterns

## Test Evidence

Run all gate tests with:
```
cd /Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph
PYTHONPATH=. python -m pytest nodes/phase3_gates/tests/ -v
```

## Test Evidence

```
.................                                                        [100%]
17 passed in 1.16s
```
