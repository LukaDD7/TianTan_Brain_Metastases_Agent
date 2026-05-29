# Registration: imaging_sa

## Current State

The imaging SA is wired into the V9 orchestrator graph through
`core/sa_configs.py` and `core/v9_orchestrator_graph.py`.

`core/sa_configs.py` registers `"imaging-specialist"` and loads its system
prompt from the body of `skills_sa/imaging_sa/SKILL.md` after YAML frontmatter.
The old `agents/imaging_prompt.py` module has been archived under
`archive/v8_legacy/agents/` and must not be imported by V9 runtime code.

## Dispatch

The imaging SA is always included by
`skills_orchestrator/triage_skill/scripts/triage_resolver.py`:

```python
agents.add("imaging-specialist")
```

`core/v9_orchestrator_graph.py` dispatches Stage 1 specialists through
`Send()` and invokes each registered SA via `call_specialist()`.

## Skill Lane

The imaging SA sees only:

```text
skills/_agent_sources/imaging/pdf-inspector/SKILL.md
```

All other specialist skill lanes are intentionally hidden.

## Output Contract

`call_specialist()` appends:

```python
{"agent": "imaging-specialist", "output": ImagingOutput.model_dump()}
```

to `MDTState.sa_outputs`. The `operator.add` reducer merges this with other SA
outputs safely during parallel execution.
