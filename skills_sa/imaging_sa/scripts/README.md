# Gate 6 — Implementation: imaging_sa

The imaging SA does not have a standalone script file. Its runtime implementation
is fully handled by two existing files in the project core:

---

## Primary Implementation: `core/v9_orchestrator_graph.py` — `call_specialist()`

**Location**: `/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/core/v9_orchestrator_graph.py`

**Function**: `call_specialist(state: AgentCallState)`

This is the SubGraph Wrapper node that is registered as both
`call_specialist_stage_1` and `call_specialist_stage_2` in the LangGraph builder.
When `agent_name == "imaging-specialist"`, this function:

1. Calls `get_sa_config("imaging-specialist")` to retrieve the full SA config dict.
2. Invokes `deepagents.create_deep_agent(**config)` with the config.
3. Passes `state["patient_input"]` as the input message.
4. Receives the structured `ImagingOutput` result.
5. Returns `{"sa_outputs": [{"agent": "imaging-specialist", "output": result.model_dump()}]}`.

The return value is merged into `MDTState["sa_outputs"]` via the `operator.add` reducer,
which safely aggregates concurrent Stage-1 SA results without race conditions.

**Dispatch entrypoint**:

```python
# In v9_orchestrator_graph.py
def dispatch_stage_1(state: MDTState) -> List[Send]:
    return [
        Send("call_specialist_stage_1", {"agent_name": a, "patient_input": state["patient_input"]})
        for a in state.get("stage_1_agents", [])
    ]
```

`"imaging-specialist"` is always present in `stage_1_agents` because
`triage_resolver.py::resolve_triage_agents()` unconditionally adds it (line 14):
```python
agents.add("imaging-specialist")
```

---

## Configuration Registry: `core/sa_configs.py`

**Location**: `/Users/lucachangretta/Agent_Workspace/TiantanBM_Agent_V9_LangGraph/core/sa_configs.py`

**Function**: `get_sa_config("imaging-specialist") -> Dict[str, Any]`

Returns a dict with keys:
- `name`: `"imaging-specialist"`
- `description`: Neuroradiology specialist description string
- `system_prompt`: body of `skills_sa/imaging_sa/SKILL.md` as loaded by `core/sa_configs.py`
- `response_format`: `make_tool_strategy(ImagingOutput)` — structured output tool strategy
- `model`: LangChain-wrapped LLM client from `utils/llm_factory.py`
- `skills`: `[<path_to_skills/_agent_sources/imaging/>]` — skill lane enforcement

**Intended Migration Path** (see `integration.md`):
As of the current codebase, `system_prompt` is sourced from
`skills_sa/imaging_sa/SKILL.md` (the body after YAML frontmatter), keeping
`core/sa_configs.py` as the single registry while SKILL.md remains the canonical
prompt source.

---

## No Custom Scripts Needed

The imaging SA is a pure "deep agent" invocation. There is no bespoke Python script
to run it in isolation — use the full orchestrator for end-to-end runs:

```bash
PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python core/v9_orchestrator_graph.py
```

To test the imaging SA in isolation (without the full orchestrator), use the
integration test at `tests/integration/test_imaging_sa_e2e.py`.
