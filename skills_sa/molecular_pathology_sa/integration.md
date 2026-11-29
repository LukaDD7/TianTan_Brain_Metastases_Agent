# Registration: molecular_pathology_sa

## Dispatch Trigger

`molecular_pathology_sa` is dispatched by `dispatch_stage_1` when `needs_molecular_testing == True` in the MDTState. This flag is set by the triage resolver (`triage_resolver.py`) based on explicit molecular findings in the patient record or missing critical driver gene status.

```python
# core/v9_orchestrator_graph.py (conceptual)
if state.needs_molecular_testing:
    sa_configs_to_run.append(get_sa_config("molecular-pathology"))
```

## SA Config Registration

The SA is registered in `core/sa_configs.py` under the key `"molecular-pathology"`:

```python
# core/sa_configs.py
SA_CONFIGS = {
    ...
    "molecular-pathology": SAConfig(
        agent_name="molecular-pathology-specialist",
        skills_subdir="molecular-pathology",
        output_schema=MolecularOutput,
        system_prompt=MOLECULAR_PATHOLOGY_SYSTEM_PROMPT,
    ),
    ...
}
```

## SKILL.md Location and Migration

The SKILL.md for runtime tool dispatch lives at:
```
skills_sa/molecular_pathology_sa/SKILL.md
```

The `skills_subdir="molecular-pathology"` parameter in `SAConfig` must match the subdirectory under `skills/_agent_sources/` where per-tool SKILL.md files are located:
```
skills/_agent_sources/molecular-pathology/oncokb-query/SKILL.md
skills/_agent_sources/molecular-pathology/pubmed-search/SKILL.md
```

`core/sa_configs.py` already registers `"molecular-pathology-specialist"` and
loads the prompt from `skills_sa/molecular_pathology_sa/SKILL.md`. Do NOT import
from the archived v8 `interactive_main.py`.

## LangGraph Node

The node function reads from `MDTState.patient_input` (and optionally `ngs_report_text` if separately stored), invokes the compiled subgraph, and appends the result to `MDTState.sa_outputs` via the `operator.add` reducer:

```python
# Appended entry format:
{"agent": "molecular-pathology-specialist", "output": MolecularOutput.model_dump()}
```

## scripts/ Directory

See `scripts/README.md` for pointers to `sa_configs.py` and the `call_specialist` node helper. No standalone scripts are required for this SA — all execution flows through the LangGraph node.
