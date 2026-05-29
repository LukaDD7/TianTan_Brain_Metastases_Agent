# Node Spec: node_debate

## State reads
- `conflict_records: List[Dict]` — KDP/CR conflicts with conflicting_agents, majority_option, minority_options
- `sa_outputs: List[Dict]` — original SA reports for debate context
- `messages: List[BaseMessage]` — full session history for context
- `conflicts_detected: int` — routing guard (node only executes when > 0)

## State writes
- `debate_logs: List[str]` — one log entry per DebateTurn + one summary line
- `conflict_records: List[Dict]` — same list, records annotated with `resolved` or `escalated` booleans
- `messages: List[BaseMessage]` — one SystemMessage with full debate outcome

## Reducers
- `debate_logs`: `operator.add` (append-only; concurrent-safe)
- `conflict_records`: direct assign (node_debate is the sole writer at this graph position)
- `messages`: `add_messages` (append-only with deduplication)

## Edges
- In: `aggregate_phase_1_5` via `route_after_phase_1_5` (only when `conflicts_detected > 0`)
- Out: `node_orchestrator_review` (unconditional — debate always feeds into review)

## Internal loop (deterministic)
```
for each conflict_record in conflict_records:          # outer loop: KDPs
    for round_num in 1..MAX_DEBATE_ROUNDS:             # inner loop: ≤2 rounds
        for agent in record["conflicting_agents"]:     # Round-Robin within round
            turn = _run_debate_turn(...)               # 1 LLM call
            if turn.position_changed:
                record["resolved"] = True
                break inner loop
    if not resolved:
        record["escalated"] = True
```
