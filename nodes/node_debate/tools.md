# Tool / API Surface: node_debate

node_debate does not expose LLM-facing tools. It makes direct LLM calls
internally using `get_subagent_client_langchain()` with `with_structured_output(DebateTurn)`.

## Internal Python API

| Function | Signature | Purpose |
|---|---|---|
| `_run_debate_turn` | `(agent, kdp_id, original_option, majority_option, minority_options, conflict_msg, skill_prompt, round_num) -> DebateTurn` | One bounded LLM call for a single SA debate turn |
| `_load_sa_skill_prompt` | `(agent_name: str) -> str` | Load SKILL.md for the debating SA from `skills_sa/<name>/SKILL.md` |
| `node_debate` | `(state: MDTState) -> dict` | Main node entrypoint |

## LLM call details

- Model: `get_subagent_client_langchain()` → `gpt-5.4-nano`
- Structured output: `with_structured_output(DebateTurn)`
- System prompt: the debating SA's SKILL.md (keeps debate in clinical lane)
- Max rounds: `MAX_DEBATE_ROUNDS = 2`
- Max conflicts processed per run: all records in `conflict_records`
