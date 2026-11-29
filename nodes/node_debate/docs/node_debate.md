# node_debate

## When to use
Automatically triggered by `route_after_phase_1_5` when `conflicts_detected > 0`.
Never called directly — it is a conditional LangGraph node that only runs when
cross-validation and/or conflict-calculation detect disagreement between SAs.

## Contract summary
- Reads: `conflict_records`, `sa_outputs`, `messages`
- Writes: `debate_logs` (appended), `conflict_records` (annotated with resolved/escalated), `messages` (summary appended)

## Protocol
For each conflict record, up to `MAX_DEBATE_ROUNDS = 2` Round-Robin turns:
1. Minority agent receives its SKILL.md + conflict context → single LLM call.
2. If the agent revises position → `resolved = True`, stop early.
3. After 2 rounds without consensus → `escalated = True`.

## Example (programmatic)
```python
from nodes.node_debate.scripts.debate_engine import run_debate
from utils.llm_factory import get_subagent_client_langchain

conflict = {
    "kdp_id": "surgery_indication",
    "majority_option": "No_Surgery",
    "conflicting_agents": ["neurosurgery-specialist"],
    "minority_options": {"neurosurgery-specialist": "Emergency_Surgery"},
    "message": "Agreement rate 0.5",
}
records, logs = run_debate([conflict], llm=get_subagent_client_langchain())
print(records[0].get("resolved"), records[0].get("escalated"))
```

## Known limits
- One LLM call per agent per round — no multi-turn reasoning within a round.
- `position_changed` detection is string equality; semantic synonyms not handled.
- Requires `skills_sa/<agent>/SKILL.md` for in-lane prompts; generic fallback if missing.
- Does not re-run cross-validation post-resolution.

## Test Evidence

```
$ PYTHONPATH=. python -m pytest nodes/node_debate/tests/unit/ -q
```

...............                                                          [100%]
15 passed in 0.07s
```
