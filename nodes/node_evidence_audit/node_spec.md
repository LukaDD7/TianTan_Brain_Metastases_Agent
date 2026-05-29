# Node Spec: node_evidence_audit

## State reads
- final_report: str (draft MDT report from node_orchestrator_review)
- patient_input: str

## State writes
- audit_result: dict (full AuditorOutput dict)
- egr_score: float (Evidence Grading Rate, 0.0-1.0)
- audit_passed: bool (egr_score >= 0.85)
- messages: SystemMessage with audit summary

## Reducers
- messages: add_messages
- audit_result, egr_score, audit_passed: direct assign

## Edges
- In: node_orchestrator_review
- Out: node_gate_1
