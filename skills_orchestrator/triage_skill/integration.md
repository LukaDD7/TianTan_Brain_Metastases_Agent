# Registration: triage_skill

## Where this skill is registered

### Graph node registration

The triage skill is consumed by `core/v9_orchestrator_graph.py`:

```python
# node_triage reads SKILL.md as a system prompt
from skills_orchestrator.triage_skill.scripts.triage_resolver import resolve_triage_agents

def node_triage(state: MDTState):
    skill_prompt = get_triage_skill_prompt()  # reads SKILL.md
    llm = get_subagent_client_langchain()
    structured_llm = llm.with_structured_output(TriageIndicators)
    # ... extract flags, then:
    all_agents = resolve_triage_agents(flags_dict)
```

### Graph edge registration

```python
builder.add_edge(START, "node_triage")
builder.add_conditional_edges("node_triage", dispatch_stage_1, ...)
```

`node_triage` is the first node after `START`.  Its output
(`stage_1_agents`, `stage_2_agents`) drives all downstream dispatching.

### Schema location

The Pydantic model `TriageIndicators` lives at:
```
schemas/v9_triage_schema.py
```

### Resolver location

The deterministic routing script lives at:
```
skills_orchestrator/triage_skill/scripts/triage_resolver.py
```
