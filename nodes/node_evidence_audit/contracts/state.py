"""
contracts/state.py — node_evidence_audit

Documents which MDTState fields this node reads and writes,
and which LangGraph reducers govern each field.
"""

# ── Reads ──────────────────────────────────────────────────────────────────
#
# final_report: Optional[str]
#   Reducer: direct assign (single writer: node_orchestrator_review)
#   Source:  node_orchestrator_review
#   Shape:   JSON string serialisation of MDTFinalReport Pydantic model
#
# patient_input: str
#   Reducer: direct assign (set once at graph entry, never mutated)
#   Source:  initial MDTState dict passed to graph.stream()
#

# ── Writes ─────────────────────────────────────────────────────────────────
#
# audit_result: Optional[Dict[str, Any]]
#   Reducer: direct assign
#   Content: full AuditorOutput dict from evidence-auditor SA
#
# egr_score: Optional[float]
#   Reducer: direct assign
#   Range:   [0.0, 1.0]; null when audit execution is incomplete
#
# audit_passed: Optional[bool]
#   Reducer: direct assign
#   Value:   egr_score >= 0.85
#
# messages: List[BaseMessage]
#   Reducer: add_messages (LangGraph deduplicating append)
#   Content: one SystemMessage with Phase 2 audit summary
#

STATE_READS = ["final_report", "patient_input"]
STATE_WRITES = ["audit_result", "egr_score", "audit_passed", "messages"]
