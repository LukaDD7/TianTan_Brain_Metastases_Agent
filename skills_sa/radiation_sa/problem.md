# Problem: radiation_sa

## Goal
Select the optimal local radiation modality (SRS, fSRT, WBRT, or Hippocampal-sparing WBRT) and verify the prescribed Gy dose via dual-track NCCN grep + VLM visual confirmation for brain metastases patients.

## Anti-goals
- Does NOT decide systemic therapy selection (chemotherapy, targeted therapy, immunotherapy) — that is primary-oncology-specialist's domain.
- Does NOT decide surgical indication or perioperative risk — that is neurosurgery_sa's domain.
- Does NOT call perioperative_safety_skill or drug_interaction_skill (out of lane).
- Does NOT call pubmed_search_skill as the primary source; PubMed is a fallback only when NCCN CNS guideline grep returns no usable dose recommendation.
- Does NOT render entire guideline PDFs — only targeted pages containing the relevant dose table (maximum 3 pages).
- Does NOT use LLM inference alone to decide Gy values; all dose numbers must be traceable to a grep match or VLM-verified page.

## Upstream
- Type: structured output from Stage 1 diagnostic specialists
- Source: imaging-specialist output (lesion count, max diameter, midline shift); primary-oncology-specialist output (histology, radioresistance profile, EGFR/ALK/BRAF status)
- Patient raw text: `MDTState.patient_input` only.

## Downstream
- Consumer: aggregate_stage_2 node → node_cross_validate → node_orchestrator_review
- Type: RadiationOutput (schemas/v6_expert_schemas.py lines 320–365) serialised into MDTState.sa_outputs
- KDP votes written: local_therapy_modality (SRS/fSRT/WBRT choice), treatment_urgency

## Context Resolutions
- Reviewed schemas/v6_expert_schemas.py lines 274–365: RadiationOutput, RecommendedRegimen, HistoricalTreatment.
- Reviewed `skills_sa/radiation_sa/SKILL.md` for 核心职责, 航道限制, 指南优先协议 (NCCN-first), 效率约束 (max 35 tool calls).
- Reviewed skills/_agent_sources/radiation-oncology/: pdf-inspector and pubmed-search available.
- Confirmed (2026-05-13) that dual-track dose verification requires: (1) NCCN grep match, (2) pdf-inspector VLM page render. dose_dual_track_verified field must be set to true only after both tracks pass.
- Confirmed pubmed_search_skill is fallback only (no NCCN recommendation present).
- Confirmed Stage 2 dispatch via dispatch_stage_2() in core/v9_orchestrator_graph.py.
