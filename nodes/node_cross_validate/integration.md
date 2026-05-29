# Gate 10 — Graph Integration

## Position in the V9 LangGraph

```
[Phase 1: SubAgent Execution]
  node_run_stage1_agents  (imaging, oncology, neurosurgery)
          ↓
  aggregate_stage_1
          ↓
  node_run_stage2_agents  (radiation, molecular)
          ↓
  aggregate_stage_2
          │
          ├─── Send() ───▶  node_cross_validate        ← THIS NODE
          │                  (CR-001..CR-005, pure Python)
          │
          └─── Send() ───▶  node_conflict_calculate
                             (Kendall's W, pairwise kappa, pure Python)
                     ↓
          aggregate_phase_1_5
                     ↓
          route_after_phase_1_5
            ├── (conflicts exist) ──▶  node_debate
            └── (no conflicts)   ──▶  node_evidence_audit
```

## Parallel Fan-out Details

Both `node_cross_validate` and `node_conflict_calculate` are dispatched
simultaneously via `Send()` from `aggregate_stage_2`.  They are independent:
neither reads from the other, and neither blocks the other.

Their outputs are safe to merge because:
- `conflicts_detected` and `conflict_records` use last-write-wins reducers.
- `kendall_w_approx` and `pairwise_kappa` (written by `node_conflict_calculate`)
  also use last-write-wins reducers.
- `messages` uses `add_messages` — both nodes append their own SystemMessage
  without collision.

## State Lifecycle in This Phase

| Step | Node | State Change |
|------|------|--------------|
| Fan-out | `aggregate_stage_2` | Dispatches both parallel nodes |
| This node | `node_cross_validate` | Writes `conflicts_detected`, `conflict_records`, appends `messages` |
| Parallel node | `node_conflict_calculate` | Writes `kendall_w_approx`, `pairwise_kappa`, appends `messages` |
| Merge | `aggregate_phase_1_5` | Combines both outputs into unified MDTState |
| Route | `route_after_phase_1_5` | Reads `conflicts_detected` (from this node) + `conflict_score` (from node_conflict_calculate) |

## Routing Decision (route_after_phase_1_5)

```python
# Pseudocode — actual logic in core/v9_orchestrator_graph.py
if state["conflicts_detected"] > 0 or state["conflict_score"] > THRESHOLD:
    return "node_debate"
else:
    return "node_evidence_audit"
```

`conflict_records` from this node is the primary input to `node_debate` —
it tells the debate which specific CR rules failed and what the clinical
discrepancies are.

## Downstream Consumers of `conflict_records`

### node_debate

`node_debate` reads `state["conflict_records"]` to:
1. Identify which agents are in disagreement.
2. Construct structured debate prompts for the relevant specialists.
3. Produce resolution proposals written to `debate_logs`.

Each `ViolationRecord` in `conflict_records` provides:
- `rule_id`: which consistency rule failed
- `message`: the full clinical detail of the conflict

### node_evidence_audit (indirect)

After debate resolution, the auditor receives the full `messages` history
including the SystemMessage from this node.  The cross-validation summary
is part of the audit trail.

## LangGraph Node Registration

In `core/v9_orchestrator_graph.py`:

```python
# Node registration
graph.add_node("node_cross_validate", node_cross_validate)

# Edge: aggregate_stage_2 fans out to both parallel nodes
graph.add_conditional_edges(
    "aggregate_stage_2",
    lambda s: [
        Send("node_cross_validate", s),
        Send("node_conflict_calculate", s),
    ]
)

# Both converge into aggregate_phase_1_5
graph.add_edge("node_cross_validate", "aggregate_phase_1_5")
graph.add_edge("node_conflict_calculate", "aggregate_phase_1_5")
```

## No Retry / No Fallback

Because this node is pure Python and deterministic, it does not need a retry
mechanism.  If `cross_validate_outputs()` raises an unexpected exception, the
exception propagates to LangGraph's error handler — there is no silent
fallback.  Fix the underlying data or rule logic; do not swallow the error.
