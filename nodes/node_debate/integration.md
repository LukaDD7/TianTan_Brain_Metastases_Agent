# Registration: node_debate

## Graph wiring (core/v9_orchestrator_graph.py)

```diff
 # Phase 1.6 conditional — specify targets so visualiser can draw them
 builder.add_conditional_edges(
     "aggregate_phase_1_5", route_after_phase_1_5,
     ["node_debate", "node_orchestrator_review"],
 )
 builder.add_edge("node_debate", "node_orchestrator_review")
```

The routing function `route_after_phase_1_5`:
```python
def route_after_phase_1_5(state: MDTState) -> str:
    if state.get("conflicts_detected", 0) > 0:
        return "node_debate"
    return "node_orchestrator_review"
```

## Implementation import
```python
# Inside node_debate() in v9_orchestrator_graph.py:
from nodes.node_debate.scripts.debate_engine import run_debate
```

## CLAUDE.md impact
Section §5.3 updated: `node_debate` is no longer deferred. It is implemented as
a sequence of bounded LLM calls (one per minority agent per round), not a deep agent.
