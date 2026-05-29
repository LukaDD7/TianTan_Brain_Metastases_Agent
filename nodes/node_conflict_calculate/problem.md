# Problem: node_conflict_calculate

## Goal
Phase 1.5B statistical quantification of inter-SA disagreement using Cohen's κ (pairwise) and Kendall's W approximation (categorical) across the 5 standard KDPs (local_therapy_modality, surgery_indication, systemic_therapy_class, treatment_urgency, molecular_testing_need), producing numeric agreement scores that downstream routing can act on.

## Anti-goals
- Does NOT resolve conflicts — structured debate (node_debate) handles that
- Does NOT call any LLM or external service — pure deterministic Python math
- Does NOT perform the routing decision — route_after_phase_1_5 in v9_orchestrator_graph.py owns that

## Upstream
- **sa_outputs**: `List[Dict[str, Any]]` — from MDTState, populated in parallel by call_specialist_stage_1 / call_specialist_stage_2; each entry has `{"agent": str, "output": dict}` where output may contain a `kdp_votes` list

## Downstream
- **kendall_w_approx**: consumed by `route_after_phase_1_5` (conflict routing decision)
- **pairwise_kappa**: consumed by `node_orchestrator_review` context messages
- Both written to MDTState at the `aggregate_phase_1_5` join point, alongside node_cross_validate results

## Context Resolutions
- KDP list confirmed from `_STANDARD_KDPS` in `core/v9_orchestrator_graph.py` (line 214)
- Math implementations confirmed in `tools/conflict_calculator.py`
- Runs in parallel with `node_cross_validate` via fan-out from `aggregate_stage_2`
