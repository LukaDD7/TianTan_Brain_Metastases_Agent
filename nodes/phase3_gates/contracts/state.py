"""
contracts/state.py — phase3_gates

Documents which MDTState fields each gate node reads and writes,
and which LangGraph reducers govern each field.
"""

# ── node_gate_1 ────────────────────────────────────────────────────────────
#
# Reads:
#   egr_score: Optional[float]
#     Reducer: direct assign (set by node_evidence_audit)
#
# Writes:
#   gate_1_passed: Optional[bool]
#     Reducer: direct assign
#   messages: add_messages
#

# ── node_gate_2 ────────────────────────────────────────────────────────────
#
# Reads:
#   final_report: Optional[str]
#     Reducer: direct assign (set by node_orchestrator_review)
#
# Writes:
#   gate_2_passed: Optional[bool]
#     Reducer: direct assign
#   messages: add_messages
#

# ── node_gate_3 ────────────────────────────────────────────────────────────
#
# Reads:
#   final_report: Optional[str]  — passed as report_text to run_safety_check
#   sa_outputs: List[Dict]       — passed as sa_outputs dict to run_safety_check
#
# Writes:
#   gate_3_passed: Optional[bool]
#     Reducer: direct assign
#   gate_3_critical_violations: Optional[List[str]]
#     Reducer: direct assign
#   safety_audit_json: Optional[str]
#     Reducer: direct assign (JSON-serialised run_safety_check result)
#   messages: add_messages
#

STATE_READS_GATE_1 = ["egr_score"]
STATE_READS_GATE_2 = ["final_report"]
STATE_READS_GATE_3 = ["final_report", "sa_outputs"]

STATE_WRITES_GATE_1 = ["gate_1_passed", "messages"]
STATE_WRITES_GATE_2 = ["gate_2_passed", "messages"]
STATE_WRITES_GATE_3 = ["gate_3_passed", "gate_3_critical_violations", "safety_audit_json", "messages"]
