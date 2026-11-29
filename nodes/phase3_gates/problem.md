# Problem: phase3_gates

## Goal
Triple sequential gate check enforcing submission quality before the MDT report is finalized: Gate 1 validates the EGR audit marker (>= 0.85), Gate 2 verifies report structure completeness (4 required JSON sections present), and Gate 3 runs 15 safety invariants where any of the 6 Critical invariant violations blocks submission outright.

## Anti-goals
- Does NOT regenerate, patch, or modify the report — gates are read-only validators; failure produces a blocked state, not a retry
- Does NOT call any LLM — all three gates are deterministic Python
- Does NOT run in parallel — gates are strictly sequential with fail-fast behavior; Gate 2 only runs if Gate 1 passed, Gate 3 only runs if Gate 2 passed

## Upstream
- **egr_score**: `float` — from `node_evidence_audit`, EGR score computed by the evidence-auditor SA
- **audit_passed**: `bool` — pre-computed in `node_evidence_audit` (used for traceability; Gate 1 recomputes from egr_score)
- **final_report**: `str` (JSON) — from `node_orchestrator_review`, the complete MDT report
- **sa_outputs**: `List[Dict]` — from parallel SA execution, passed to `run_safety_check` for context

## Downstream
- **gate_1_passed**, **gate_2_passed**, **gate_3_passed**: consumed by conditional edge routing
- **gate_3_critical_violations**: surfaced in messages for human review
- **safety_audit_json**: full invariant check output for audit trail
- Graph reaches END after Gate 3 (always terminal) or after Gate 1/2 failure (fail-fast END)

## Context Resolutions
- EGR_THRESHOLD = 0.85 confirmed from `core/v9_orchestrator_graph.py` line 222
- Required JSON keys confirmed: executive_summary, treatment_plan, confidence_assessment, follow_up_actions
- run_safety_check API confirmed from `core/safety_invariants.py` lines 615-640
- Routing functions route_after_gate_1, route_after_gate_2 confirmed from orchestrator lines 527-532
