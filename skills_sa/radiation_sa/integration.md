# Registration: radiation_sa

## Dispatch Mechanism

`radiation_sa` is a Stage 2 therapeutic specialist. It is dispatched by
`dispatch_stage_2()` in `core/v9_orchestrator_graph.py` after all Stage 1
diagnostic agents (`imaging-specialist`, `primary-oncology-specialist`,
`molecular-pathology-specialist`) have written their outputs to `MDTState`.

```python
# core/v9_orchestrator_graph.py (existing code, no changes needed)
def dispatch_stage_2(state: MDTState) -> Union[List[Send], str]:
    stage_2_agents = state.get("stage_2_agents", [])
    if not stage_2_agents:
        return "aggregate_stage_2"
    return [
        Send("call_specialist_stage_2", {"agent_name": a, "patient_input": state["patient_input"]})
        for a in stage_2_agents
    ]
```

`radiation-oncology-specialist` is added to `stage_2_agents` by `triage_resolver.py`
when `has_cns_metastases` is `True`.

## SA Config Registration

To activate `radiation_sa` as a real DeepAgent, register it in
`core/sa_configs.py`:

`core/sa_configs.py` already registers `"radiation-oncology-specialist"` and
loads the prompt from `skills_sa/radiation_sa/SKILL.md` via
`_load_skill_md_prompt()`. Legacy `agents/radiation_prompt.py` has been archived
and must not be imported by V9 runtime code.

## Graph Edge Registration

No new graph edges are required. The existing Stage 2 fan-out pattern
already handles `radiation-oncology-specialist`:

```
aggregate_stage_1
    └─ dispatch_stage_2()
           ├─ Send("call_specialist_stage_2", {agent_name: "neurosurgery-specialist", ...})
           └─ Send("call_specialist_stage_2", {agent_name: "radiation-oncology-specialist", ...})
```

## Schema Location

```
schemas/v6_expert_schemas.py  # RadiationOutput (lines 320–365)
                               # RecommendedRegimen (lines 274–302)
                               # HistoricalTreatment (lines 305–317)
```

## SKILL.md Location

```
skills_sa/radiation_sa/SKILL.md
```

Read by `call_specialist` via `get_sa_config("radiation-oncology-specialist")["skill_md_path"]`.

## Safety Invariants

Dose values in `recommended_regimens[*].total_dose_gy` are validated by
`core/safety_invariants.py` guardrails (e.g. SI-002: SRS single-fraction ≤24 Gy).
The guardrail consumes the structured current regimen directly; no model-written
self-verification flag participates in admission.

## Validation

Before merging:
```bash
PYTHONPATH=. python ../shared-agent-skill/develop-skill/scripts/validate_skill.py \
    skills_sa/radiation_sa
```
Exit code 0 required.
