# Registration: phase3_gates

## Parent graph / orchestrator changes

All three gate nodes are registered in `core/v9_orchestrator_graph.py` as part
of the v9.0 initial implementation. The relevant diff:

```diff
+# Phase 3 — three gates
+builder.add_node("node_gate_1", node_gate_1)
+builder.add_node("node_gate_2", node_gate_2)
+builder.add_node("node_gate_3", node_gate_3)

 # Draft report → Phase 2 → Phase 3 gates (sequential, fail-fast)
 builder.add_edge("node_orchestrator_review", "node_evidence_audit")
 builder.add_edge("node_evidence_audit", "node_gate_1")
+builder.add_conditional_edges("node_gate_1", route_after_gate_1, ["node_gate_2", END])
+builder.add_conditional_edges("node_gate_2", route_after_gate_2, ["node_gate_3", END])
+builder.add_edge("node_gate_3", END)
```

## Routing functions

```python
# core/v9_orchestrator_graph.py line 527
def route_after_gate_1(state: MDTState) -> str:
    return "node_gate_2" if state.get("gate_1_passed") else END

# core/v9_orchestrator_graph.py line 531
def route_after_gate_2(state: MDTState) -> str:
    return "node_gate_3" if state.get("gate_2_passed") else END
```

## Fail-fast topology

```
node_evidence_audit
        |
        v
  node_gate_1 ──[EGR < 0.85]──> END (submission blocked)
        |
  [EGR >= 0.85]
        |
        v
  node_gate_2 ──[missing sections]──> END (submission blocked)
        |
  [all sections present]
        |
        v
  node_gate_3 ──> END  (always terminal)
                  gate_3_passed = False if any critical violation
```

Gate 3 does NOT have a conditional edge — it always proceeds to END. The
pass/fail result is in `gate_3_passed` and `gate_3_critical_violations` for
human review.
