"""node_debate — MDTState field contracts.

Reads (never mutated):
  conflict_records: List[Dict]  — from node_cross_validate / conflict_calculator
    Each record: rule_id/kdp_id, conflicting_agents, majority_option, minority_options
  sa_outputs: List[Dict]        — {agent, output} from call_specialist (read for context)
  messages: List[BaseMessage]   — full session context (read-only)
  conflicts_detected: int       — routing guard; node only reached when > 0

Writes:
  debate_logs: List[str]
    Reducer: operator.add (append-only)
    One string per DebateTurn + one summary string at end

  conflict_records: List[Dict]
    Direct assign (replaces state field — no concurrent writer for this field).
    Resolved records get record["resolved"] = True.
    Escalated records get record["escalated"] = True.

  messages: List[BaseMessage]
    Reducer: add_messages (append-only)
    One SystemMessage with full debate summary.
"""
