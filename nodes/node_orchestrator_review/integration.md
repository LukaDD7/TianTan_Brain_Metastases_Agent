# Registration: node_orchestrator_review

## Position in the graph

```
Phase 1 (SA parallel fan-out)
    └── aggregate_phase_1_5
            ├── (conflicts_detected > 0) ──▶ node_debate ──┐
            │                                               │
            └── (conflicts_detected == 0) ─────────────────┤
                                                            ▼
                                             node_orchestrator_review
                                                            │
                                                            ▼
                                              node_evidence_audit
```

`node_orchestrator_review` is the first Phase 2 node. It always runs — the only
variation is whether it receives input from `node_debate` (conflict path) or
directly from `aggregate_phase_1_5` (no-conflict path).

## Graph wiring (core/v9_orchestrator_graph.py)

```python
# Phase 1.6 conditional — specify targets so visualiser can draw both edges
builder.add_conditional_edges(
    "aggregate_phase_1_5", route_after_phase_1_5,
    ["node_debate", "node_orchestrator_review"],
)
# node_debate always feeds into orchestrator_review
builder.add_edge("node_debate", "node_orchestrator_review")
# orchestrator_review always feeds into evidence_audit
builder.add_edge("node_orchestrator_review", "node_evidence_audit")
```

Routing function:
```python
def route_after_phase_1_5(state: MDTState) -> str:
    if state.get("conflicts_detected", 0) > 0:
        return "node_debate"
    return "node_orchestrator_review"
```

## State flow

### What arrives at node_orchestrator_review

| Field | Populated by | Content |
|---|---|---|
| `messages` | `call_specialist` + `node_debate` | SA AIMessages + debate SystemMessage |
| `sa_outputs` | `call_specialist` (parallel fan-in) | `[{agent, output}, ...]` for all invoked SAs |
| `conflict_records` | `node_conflict_calculate` + `node_debate` | KDP records with `resolved`/`escalated` booleans |

### What node_orchestrator_review produces

| Field | Written to | Consumed by |
|---|---|---|
| `final_report` | `MDTState.final_report` | `node_evidence_audit` (reads & parses as JSON) |
| `messages` | `MDTState.messages` (appended) | `node_evidence_audit` (reads full history) |

### What node_evidence_audit reads from final_report

```python
# node_evidence_audit (v9_orchestrator_graph.py:617)
final_report = state.get("final_report", "")
report_dict = json.loads(final_report)
report_citations = report_dict.get("claim_citations", [])
```

The EGR pipeline runs on `report_citations`. If `claim_citations` is empty, the
EGR score will be 0. The deterministic reinsertion guard in `node_orchestrator_review`
prevents this.

## Migration note: system prompt is inlined

The synthesis prompt for `node_orchestrator_review` is defined inline in the node
function body (`core/v9_orchestrator_graph.py:571-595`), not loaded from a SKILL.md
file. This is **intentional and correct** for SYNTHESIS-ONLY nodes:

1. The prompt is tightly coupled to the `MDTFinalReport` Pydantic schema — module
   names, field descriptions, and constraints must stay in sync.
2. Loading from SKILL.md would require a file read at runtime and would make the
   schema-prompt contract implicit rather than explicit.
3. SA deep agents use SKILL.md because their prompts encode clinical domain knowledge
   that changes independently of the schema. The orchestrator's prompt encodes schema
   structure, not clinical knowledge.

If the `MDTFinalReport` schema changes, the inline prompt must be updated in the same
commit to keep schema and prompt consistent.

## Implementation import

`node_orchestrator_review` is defined directly in `core/v9_orchestrator_graph.py` and
registered as a LangGraph node there:

```python
# core/v9_orchestrator_graph.py
builder.add_node("node_orchestrator_review", node_orchestrator_review)
```

Unlike `node_debate` (which delegates to `nodes/node_debate/scripts/debate_engine.py`),
`node_orchestrator_review` contains all its logic in the graph file because it is a
single-function, single-LLM-call node with no reusable sub-components.
