# Registration: node_conflict_calculate

## Parent graph / orchestrator changes

The node is already registered in `core/v9_orchestrator_graph.py` as of the
v9.0 initial implementation. The relevant diff that added it is shown below for
reference:

```diff
+# Phase 1.5 — parallel cross-validate + conflict-calculate
+builder.add_node("node_cross_validate", node_cross_validate)
+builder.add_node("node_conflict_calculate", node_conflict_calculate)
+builder.add_node("aggregate_phase_1_5", lambda state: None)

 # Phase 1.5 fan-out (parallel)
+builder.add_conditional_edges(
+    "aggregate_stage_2",
+    lambda s: ["node_cross_validate", "node_conflict_calculate"],
+    ["node_cross_validate", "node_conflict_calculate"],
+)
+builder.add_edge("node_cross_validate", "aggregate_phase_1_5")
+builder.add_edge("node_conflict_calculate", "aggregate_phase_1_5")
+
+# Phase 1.6 conditional
+builder.add_conditional_edges("aggregate_phase_1_5", route_after_phase_1_5)
```

## Fan-out topology

```
aggregate_stage_2
    |
    +---> node_cross_validate   ─┐
    |                             ├──> aggregate_phase_1_5 ──> route_after_phase_1_5
    +---> node_conflict_calculate ┘
```

Both nodes run in parallel (LangGraph Send semantics via conditional edge
returning a list). The `aggregate_phase_1_5` barrier node is a no-op lambda
that serves as the join point. Both nodes write to separate MDTState fields so
there is no write conflict at the join.
