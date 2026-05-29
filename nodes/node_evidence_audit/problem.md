# Problem: node_evidence_audit

## Goal
Phase 2 wrapper node that invokes the evidence-auditor deep agent on the draft MDT report to verify physical citations, EBM-level grading, and support consistency, then extracts the EGR (Evidence Grading Rate) score and compares it to the 0.85 threshold to produce `audit_passed`.

## Anti-goals
- Does NOT audit SA outputs directly — the auditor SA handles that internally within its deep-agent context
- Does NOT rewrite or modify the report — it only annotates it with a pass/fail verdict
- Does NOT perform Gate 1 threshold comparison — that logic lives in node_gate_1; this node surfaces egr_score and audit_passed for downstream use

## Upstream
- **final_report**: `str` (JSON) — output of `node_orchestrator_review`, the draft MDT synthesis
- **patient_input**: `str` — original patient record, passed to auditor for citation context

## Downstream
- **egr_score**: consumed by `node_gate_1` (EGR >= 0.85 check)
- **audit_result**: consumed by `node_gate_1` and surfaced in messages for traceability
- **audit_passed**: consumed by `node_gate_1` routing logic

## Context Resolutions
- EGR_THRESHOLD = 0.85 confirmed from `core/v9_orchestrator_graph.py` (line 222)
- Deep agent invocation pattern confirmed from `node_evidence_audit` implementation (lines 368-434)
- Fallback to direct LLM call when deep agents unavailable (_DEEPAGENTS_AVAILABLE guard)
