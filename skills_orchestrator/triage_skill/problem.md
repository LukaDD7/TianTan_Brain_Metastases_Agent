# Problem: triage_skill

## Goal
Provide Phase 0 clinical triage for the MDT orchestrator: extract boolean
clinical flags from unstructured patient records using an LLM, then
deterministically map those flags to the set of specialist sub-agents that
must be summoned.

The skill enforces the **Latent vs Deterministic** boundary:
- **Latent** (LLM): reading complex medical text and answering 5 boolean
  clinical questions.
- **Deterministic** (Python): `triage_resolver.py` maps flags → agent list.

## Anti-goals
- NOT a treatment recommender.  The triage skill never decides what to treat.
- NOT responsible for agent scheduling or concurrency; the orchestrator graph
  handles stage-1 vs stage-2 dispatch.
- **Structured Debate (Phase 1.6)**: deferred to a later architecture phase.
  The debate node currently forwards conflicts to the orchestrator for manual
  resolution.  It is NOT part of triage_skill's scope.
- **node_debate implementation**: deferred.  The debate protocol is
  architecture design for the second half of V9 and is NOT part of this skill.

## Upstream
- Invocation: the orchestrator's `node_triage` reads `SKILL.md` as a system
  prompt and calls `triage_resolver.resolve_triage_agents()` with the
  extracted flags.
- Inputs: raw `patient_input` text from `MDTState`.

## Downstream
- `triage_flags: Dict[str, bool]` written to MDTState.
- `stage_1_agents` / `stage_2_agents` lists written to MDTState.
- Specialist sub-agents dispatched via `Send()`.

## Context Resolutions
- Reviewed `schemas/v9_triage_schema.py` for the 4-flag Pydantic model
  (TriageIndicators).
- Reviewed `tools/cross_agent_validator.py` for downstream consistency
  rules that depend on accurate triage flags.
- User confirmed (2026-05-13) that debate is deferred to later phase.
