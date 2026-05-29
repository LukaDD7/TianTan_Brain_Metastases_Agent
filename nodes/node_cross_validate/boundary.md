# Gate 2 — Boundary

## Determinism Contract

`node_cross_validate` is a **pure-Python deterministic node**.  It contains
no latent/LLM component of any kind.

### Allowed

| Component | Allowed? | Notes |
|-----------|----------|-------|
| `cross_validate_outputs(outputs_by_agent)` (alias for `tools.cross_agent_validator.validate`) | YES | The only external call allowed |
| Standard Python builtins (`dict`, `list`, `str`, `isinstance`, etc.) | YES | |
| LangChain `SystemMessage` construction | YES | For appending to `messages` |
| Reading from `state["sa_outputs"]` | YES | Sole state read |
| Writing `conflicts_detected`, `conflict_records`, `messages` | YES | Sole state writes |

### Prohibited

| Component | Prohibited | Reason |
|-----------|------------|--------|
| Any LLM / model call (`ChatOpenAI`, `ChatAnthropic`, `AzureChatOpenAI`, etc.) | HARD PROHIBITED | CLAUDE.md §5.3 — node_cross_validate must be pure Python |
| `requests`, `httpx`, or any HTTP client | PROHIBITED | No external API calls |
| File I/O (open, read, write) | PROHIBITED | No file system side effects |
| Global mutable state | PROHIBITED | CLAUDE.md §5.2 — breaks LangGraph's no-side-effect node assumption |
| Random number generation | PROHIBITED | Determinism invariant |
| `async` execution inside the node body | PROHIBITED | Node is called synchronously by LangGraph |

## Binary Result Semantics

Each CR rule evaluation returns a `(bool, str)` tuple.  The bool is the
**pass/fail result** — there is no third state, no confidence interval, and
no soft-warning category exposed to downstream nodes.

The `violations` list in the result dict contains only **failed** checks.
`conflicts_detected` is the exact integer count of failed rules (0–5).

## Separation from node_conflict_calculate

| Concern | node_cross_validate | node_conflict_calculate |
|---------|--------------------|-----------------------|
| Method | Binary rule check (CR-001..CR-005) | Statistical agreement (Kendall's W, kappa) |
| Output | violations list | numeric conflict_score |
| LLM? | Never | Never (also pure Python) |
| Trigger for debate? | conflicts_detected > 0 | conflict_score > threshold |
| Run order | Parallel (same fan-out) | Parallel (same fan-out) |

Both nodes run simultaneously after `aggregate_stage_2` and their outputs
are merged by `aggregate_phase_1_5` before routing.
