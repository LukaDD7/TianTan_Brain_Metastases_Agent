# Problem: evidence_auditor_sa

## Goal
Perform a Phase 2 independent audit of the draft MDT report by verifying physical citation traceability (can each sampled claim be traced to a real source?), support consistency (do the cited sources actually support the claims made?), and EBM level grading accuracy — computing an Evidence Grounding Rate (EGR) against a required threshold of ≥ 0.85.

## Anti-goals
- Does NOT generate new medical recommendations or clinical guidance.
- Does NOT rewrite the MDT report — it only flags findings and provides revision suggestions.
- Is NOT a specialist SA — it has no KDP votes and does not participate in MDT consensus formation.
- Does NOT use internal knowledge / pre-training memory to validate citations — every verification must be executed via a real tool call.
- Does NOT audit its own outputs (no self-referential audit loop).

## Upstream
- **final_report** (str): Draft MDT report text produced by `node_orchestrator_review`. Sourced from MDTState.final_report.
- **patient_input** (str): Raw patient record text from MDTState.patient_input. Provides clinical ground truth for claim plausibility checks.

## Downstream
- **audit_result** in MDTState: the full AuditorOutput JSON.
- **egr_score** in MDTState: float in [0, 1], computed as `verified_citations / total_sampled_claims`.
- **audit_passed** in MDTState: bool, `True` iff `egr_score >= 0.85` AND no fabricated citations AND `support_consistency_rate >= 0.85`.

## Context Resolutions
- The EGR threshold of 0.85 is enforced in `node_evidence_audit` via `EGR_THRESHOLD = 0.85`.
- Sampling protocol: SA-pre-verified claims (`verified=True`) are sampled at 10–20%; unverified claims receive full triple-audit.
- A single fabricated citation triggers immediate `pass_threshold: False` regardless of EGR.
- Triple-audit = (1) physical traceability, (2) support consistency, (3) EBM level correctness.
