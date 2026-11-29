"""
contracts/state.py — node_conflict_calculate

Documents which MDTState fields this node reads and writes,
and which LangGraph reducers govern each field.
"""

# ── Reads ──────────────────────────────────────────────────────────────────
#
# sa_outputs: List[Dict[str, Any]]
#   Reducer: operator.add  (parallel SA outputs are appended via Send())
#   Source:  call_specialist_stage_1 / call_specialist_stage_2
#   Shape:   [{"agent": str, "output": dict}, ...]
#            output dict may contain "kdp_votes": list of {kdp_id, chosen_option}
#

# ── Writes ─────────────────────────────────────────────────────────────────
#
# kendall_w_approx: float
#   Reducer: direct assign  (single writer — no concurrent updater)
#   Range:   [0.0, 1.0]
#
# pairwise_kappa: float
#   Reducer: direct assign
#   Range:   [-1.0, 1.0], typically [0.0, 1.0] for clinical KDPs
#
# messages: List[BaseMessage]
#   Reducer: add_messages  (LangGraph deduplicating append)
#   Content: one SystemMessage with Phase 1.5B summary line
#

STATE_READS = ["sa_outputs"]
STATE_WRITES = ["kendall_w_approx", "pairwise_kappa", "messages"]
