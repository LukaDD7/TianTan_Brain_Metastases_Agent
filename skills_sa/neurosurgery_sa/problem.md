# Problem: neurosurgery_sa

## Goal
Evaluate surgical indication and perioperative risk for brain metastases patients, producing a structured NeurosurgeryOutput that feeds the V9 MDT consensus.

## Anti-goals
- Does NOT decide radiation type, dose, or fractionation — that is radiation_sa's domain.
- Does NOT evaluate systemic therapy (chemotherapy, targeted therapy, immunotherapy selection).
- Does NOT override imaging-specialist's objective parameters (midline shift measurements, lesion diameters); if the current patient record contradicts a stale intermediate file, the live record wins.
- Does NOT perform free-text routing; all downstream routing uses deterministic Python (dispatch_stage_2).

## Upstream
- Type: structured output from prior stage
- Source: imaging-specialist Stage 1 output (MDTState.sa_outputs); specifically uses midline_shift (bool), max_lesion_diameter_cm (float), and lesion_count from imaging SA
- Patient raw text: `MDTState.patient_input` only; never `workspace/sandbox/imaging_extraction.md`.

## Downstream
- Consumer: aggregate_stage_2 node → node_cross_validate → node_orchestrator_review
- Type: NeurosurgeryOutput (schemas/v6_expert_schemas.py) serialised into MDTState.sa_outputs
- KDP votes written: surgery_indication, treatment_urgency, local_therapy_modality

## Context Resolutions
- Reviewed schemas/v6_expert_schemas.py lines 238–269: NeurosurgeryOutput fields including kdp_votes (KDPVote list) and decision_confidence.
- Reviewed `skills_sa/neurosurgery_sa/SKILL.md` for 核心职责, 航道限制, 指南优先协议, 效率约束 sections.
- Reviewed skills/_agent_sources/neurosurgery/ for available sub-skills: perioperative-safety, drug-interaction, pdf-inspector.
- Confirmed (2026-05-13) that Stage 2 therapeutic agents are dispatched via dispatch_stage_2() in core/v9_orchestrator_graph.py.
- Confirmed perioperative_safety_skill is a deterministic tool call (no LLM inference on holding windows).
- Confirmed drug_interaction_skill is a deterministic tool call (RxNav lookup, not LLM memory).
