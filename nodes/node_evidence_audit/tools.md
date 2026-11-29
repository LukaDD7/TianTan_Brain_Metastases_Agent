# Tool / API Surface: node_evidence_audit

This node has no LLM-facing tools of its own. It wraps the evidence-auditor
SA (deep agent), which has its own internal tool set.

## SA invocation pattern

```python
from core.sa_configs import get_sa_config
from deepagents import create_deep_agent  # guarded by _DEEPAGENTS_AVAILABLE

sa_config = get_sa_config("evidence-auditor")
agent = create_deep_agent(**sa_config)
response = agent.invoke({"messages": [HumanMessage(content=audit_input)]})
```

## Configuration lookup

| Function | Source | Returns |
|---|---|---|
| `get_sa_config("evidence-auditor")` | `core/sa_configs.py` | dict with model, system_prompt, tools |
| `create_deep_agent(**sa_config)` | `deepagents` package | compiled LangGraph subgraph |

## EGR_THRESHOLD

```python
EGR_THRESHOLD = 0.85  # defined in core/v9_orchestrator_graph.py line 222
```

## Fallback path

When `_DEEPAGENTS_AVAILABLE` is False (deepagents not installed), the node
falls back to a direct LLM call using the same `sa_config["model"]` and
`sa_config["system_prompt"]`, then regex-parses the JSON block from the
response. This ensures the node is runnable in environments without deepagents.

## Failure handling

If both deep-agent and direct LLM paths raise exceptions, `audit_output`
contains `{"_error": str(e)}` and is marked `incomplete`; `egr_score` is null
and `audit_passed` is False. The gate fails safely without converting an
execution failure into a clinical EGR of zero.
