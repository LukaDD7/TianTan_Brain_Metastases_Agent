# Registration: evidence_auditor_sa

## Dispatch Trigger (Phase 2)

`evidence_auditor_sa` is invoked by `node_evidence_audit` in Phase 2 of the LangGraph orchestration. It always runs after `node_orchestrator_review` completes — there is no conditional gate. It receives the completed draft MDT report from `MDTState.final_report`.

```python
# core/v9_orchestrator_graph.py (conceptual Phase 2 sequence)
# Phase 1: dispatch_stage_1 → specialist SAs → node_cross_validate → node_orchestrator_review
# Phase 2: node_evidence_audit (always runs)
graph.add_edge("node_orchestrator_review", "node_evidence_audit")
```

## EGR Threshold

`EGR_THRESHOLD = 0.85` is defined as a constant in `node_evidence_audit`. The node computes `audit_passed` deterministically:

```python
# core/v9_orchestrator_graph.py — node_evidence_audit
EGR_THRESHOLD = 0.85
SCR_THRESHOLD = 0.85

def node_evidence_audit(state: MDTState) -> dict:
    auditor_output: AuditorOutput = run_evidence_auditor(state)
    egr_score = auditor_output.evidence_grounding_rate
    scr = auditor_output.support_consistency_rate
    fabricated = any(
        not f.physical_traceability and not f.support_consistency
        for f in auditor_output.audit_findings
    )
    audit_passed = (egr_score >= EGR_THRESHOLD) and (scr >= SCR_THRESHOLD) and not fabricated
    return {
        "audit_result": auditor_output.model_dump(),
        "egr_score": egr_score,
        "audit_passed": audit_passed,
    }
```

## SA Config Registration

The SA is registered in `core/sa_configs.py` under the key `"evidence-auditor"`:

```python
# core/sa_configs.py
SA_CONFIGS = {
    ...
    "evidence-auditor": SAConfig(
        agent_name="evidence-auditor",
        skills_subdir="evidence-auditor",
        output_schema=AuditorOutput,
        system_prompt=AUDITOR_SYSTEM_PROMPT,
    ),
    ...
}
```

## SKILL.md Location and Migration

The SKILL.md for runtime tool dispatch lives at:
```
skills_sa/evidence_auditor_sa/SKILL.md
```

The `skills_subdir="evidence-auditor"` parameter in `SAConfig` must match the subdirectory under `skills/_agent_sources/` where per-tool SKILL.md files are located:
```
skills/_agent_sources/evidence-auditor/pubmed-search/SKILL.md
skills/_agent_sources/evidence-auditor/pdf-inspector/SKILL.md
```

## scripts/ Directory

See `scripts/README.md` for pointers to `sa_configs.py` and the `call_specialist` node helper. No standalone scripts are required for this SA — all execution flows through `node_evidence_audit` in the LangGraph orchestration.
