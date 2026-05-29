# Tool Surface: triage_skill

The triage skill exposes a single structured output schema to the LLM
and one deterministic Python function.

## LLM-Facing Tool (Latent)

| Tool | Signature | Purpose |
|---|---|---|
| `TriageIndicators` | `with_structured_output(TriageIndicators)` | Force the LLM to output exactly 5 boolean flags. No free-text routing. |

The LLM sees `TriageIndicators` as a Pydantic schema via LangChain's
`with_structured_output`.  It has no access to other tools during triage.

## Internal Python Surface (Deterministic)

| Function | Signature | Purpose |
|---|---|---|
| `resolve_triage_agents` | `resolve_triage_agents(flags: dict) -> List[str]` | Maps boolean flags to a sorted list of required specialist agent names. |

The function accepts a flat dict of `{flag_name: bool}` and returns
`List[str]`.  All arguments are scalar-equivalent (dict of scalars).

## CLI Surface

```
python scripts/triage_resolver.py --flags '{"has_cns_metastases": true, ...}'
```

Accepts a JSON string argument (scalar), prints `{"required_agents": [...]}`.

## Forbidden tool shapes
- ❌ No nested JSON parameters in the LLM-facing surface.
- ❌ The LLM must NOT call `triage_resolver.py` directly.
- ❌ The LLM must NOT output free-text agent names.
