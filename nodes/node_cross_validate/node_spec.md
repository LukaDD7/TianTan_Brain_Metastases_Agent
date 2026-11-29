# Gate 5 — Node Specification

## Identity

| Attribute   | Value |
|-------------|-------|
| Node name   | `node_cross_validate` |
| Phase       | Phase 1.5A |
| Type        | Deterministic (pure Python) |
| LLM calls   | ZERO |
| External API calls | ZERO |
| File I/O    | NONE |

## State Contract

### Reads

| Field | Type | Source |
|-------|------|--------|
| `sa_outputs` | `List[Dict[str, Any]]` | Written by all SA nodes via `operator.add` reducer |

Each element of `sa_outputs` must be `{"agent": str, "output": Dict}`.
Elements not matching this shape are silently filtered out.

### Writes

| Field | Type | Reducer |
|-------|------|---------|
| `conflicts_detected` | `int` | last-write-wins |
| `conflict_records` | `List[Dict[str, Any]]` | last-write-wins |
| `messages` | `List[BaseMessage]` | `add_messages` (append) |

## Logic Summary

```
1. Extract sa_outputs from state (default: [])
2. Build outputs_by_agent dict:
     { entry["agent"]: entry["output"]
       for entry in sa_outputs
       if isinstance(entry, dict) and "agent" in entry and "output" in entry }
3. Call cross_validate_outputs(outputs_by_agent)
   → returns { violations_count, passed_checks, total_checks, summary,
               violations (list of failed rule records), ... }
4. conflicts   = result["violations_count"]
4. records     = result["violations"]
5. Append SystemMessage(content=f"Cross-validation: {conflicts} violation(s). {summary}")
6. Return {
     "conflicts_detected": conflicts,
     "conflict_records": records,
     "messages": [system_message],
   }
```

## Parallel Execution Context

`node_cross_validate` runs **in parallel** with `node_conflict_calculate`.
Both are fan-out destinations of `aggregate_stage_2` via LangGraph `Send`.

```
aggregate_stage_2
  ├── node_cross_validate      (CR-001..CR-005, pure Python)
  └── node_conflict_calculate  (Kendall's W, kappa, pure Python)
          ↓
  aggregate_phase_1_5          (merges both outputs)
          ↓
  route_after_phase_1_5        (routing decision)
          ↓
  node_debate  (if conflicts_detected > 0 OR conflict_score > threshold)
```

## No-LLM Enforcement

Per CLAUDE.md §5.3:

> `node_cross_validate` = pure Python, must not call LLM, must call
> `tools/cross_agent_validator.py`.

Any future modification that introduces a model call into this node is a
hard violation of project architecture rules.

## Error Handling

- Missing `sa_outputs` key: `state.get("sa_outputs", [])` — returns `[]`,
  all 5 rules pass, `conflicts_detected = 0`.
- Malformed entries in `sa_outputs`: filtered out by `isinstance` check.
- Exception inside a CR rule: each rule is wrapped by the validator in a
  try/except — violations list may be incomplete but the node will not crash.
