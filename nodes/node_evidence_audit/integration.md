# Registration: node_evidence_audit

## Parent graph / orchestrator changes

The node is already registered in `core/v9_orchestrator_graph.py` as part of
the v9.0 initial implementation. The relevant diff that wired it in:

```diff
+# Phase 2 — evidence audit
+builder.add_node("node_evidence_audit", node_evidence_audit)

 # Draft report → Phase 2 → Phase 3 gates (sequential, fail-fast)
 builder.add_edge("node_orchestrator_review", "node_evidence_audit")
+builder.add_edge("node_evidence_audit", "node_gate_1")
```

## Linear edge topology

```
node_orchestrator_review
        |
        v
node_evidence_audit
        |
        v
node_gate_1
```

This is a strict linear chain. There is no conditional routing out of
`node_evidence_audit` itself — it always proceeds to `node_gate_1`.
The pass/fail decision is made inside `node_gate_1` via `route_after_gate_1`.

## Edge registration in build_v9_mdt_graph()

```python
builder.add_edge("node_orchestrator_review", "node_evidence_audit")
builder.add_edge("node_evidence_audit", "node_gate_1")
```

Line references: `core/v9_orchestrator_graph.py` lines 596–597.
