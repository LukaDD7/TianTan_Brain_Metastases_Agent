"""
Gate 3 — State Contract
nodes/node_cross_validate/contracts/state.py

Documents which MDTState fields node_cross_validate reads and writes.
Full MDTState definition lives in core/v9_state.py.
"""

# ---------------------------------------------------------------------------
# READS (consumed from state, never modified)
# ---------------------------------------------------------------------------

READ_FIELDS = {
    "sa_outputs": {
        "type": "Annotated[List[Dict[str, Any]], operator.add]",
        "description": (
            "List of SubAgent output records.  Each entry is a dict with "
            "keys 'agent' (str) and 'output' (Dict[str, Any]).  "
            "node_cross_validate converts this list into a "
            "{agent_name: output_dict} mapping before passing it to "
            "cross_validate_outputs()."
        ),
        "reducer": "operator.add  (parallel-safe append; node_cross_validate only reads)",
    },
}

# ---------------------------------------------------------------------------
# WRITES (returned in the node's return dict and merged into state)
# ---------------------------------------------------------------------------

WRITE_FIELDS = {
    "conflicts_detected": {
        "type": "int",
        "description": (
            "Count of CR rules that failed (0–5).  "
            "0 = all checks consistent.  "
            ">0 = conflicts exist; route_after_phase_1_5 may trigger node_debate."
        ),
        "reducer": "last-write-wins (no Annotated reducer)",
    },
    "conflict_records": {
        "type": "List[Dict[str, Any]]",
        "description": (
            "List of violation record dicts for every failed CR rule.  "
            "Empty list when conflicts_detected == 0.  "
            "Each dict has: rule_id, rule_name, description, passed (False), message.  "
            "Consumed by node_debate."
        ),
        "reducer": "last-write-wins (no Annotated reducer)",
    },
    "messages": {
        "type": "Annotated[List[BaseMessage], add_messages]",
        "description": (
            "node_cross_validate appends exactly one SystemMessage summarising "
            "the cross-validation outcome.  "
            "The add_messages reducer deduplicates by message ID and appends "
            "to the global conversation ledger."
        ),
        "reducer": "add_messages  (LangGraph standard message reducer)",
    },
}

# ---------------------------------------------------------------------------
# NOT TOUCHED (listed for clarity)
# ---------------------------------------------------------------------------

NOT_TOUCHED = [
    "patient_input",
    "triage_flags",
    "stage_1_agents",
    "stage_2_agents",
    "deterministic_skill_results",
    "kendall_w_approx",   # written by node_conflict_calculate, not this node
    "pairwise_kappa",     # written by node_conflict_calculate, not this node
    "debate_logs",
    "audit_result",
    "egr_score",
    "audit_passed",
    "gate_1_passed",
    "gate_2_passed",
    "gate_3_passed",
    "gate_3_critical_violations",
    "safety_audit_json",
    "final_report",
]
