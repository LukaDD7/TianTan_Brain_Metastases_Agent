# Latent / Deterministic Boundary: node_debate

| Sub-step | Latent (LLM) | Deterministic (Python) | Justification |
|---|---|---|---|
| Decide whether to enter debate | | ✅ `conflicts_detected > 0` check in router | Routing must never be LLM-driven |
| Select which KDPs to debate | | ✅ Iterate `conflict_records` | Deterministic — all detected conflicts are debated |
| Select which agents are minority | | ✅ Read `conflicting_agents` from conflict record | Already computed by conflict_calculator |
| Load SA system prompt for debate turn | | ✅ `open(SKILL.md)` file read | Deterministic file I/O |
| Generate revised/defended position | ✅ LLM call with SA prompt + conflict context | | SA must reason clinically; cannot be rule-based |
| Parse `position_changed` flag | | ✅ Compare `revised_option != original_option` string equality | Deterministic comparison |
| Cap rounds at 2 | | ✅ `round_num <= MAX_DEBATE_ROUNDS` loop guard | Hard deterministic limit |
| Mark conflict as resolved/escalated | | ✅ Set `resolved`/`escalated` bool on conflict dict | Deterministic outcome |
| Build debate summary message | | ✅ Format string from debate results | No judgment required |
