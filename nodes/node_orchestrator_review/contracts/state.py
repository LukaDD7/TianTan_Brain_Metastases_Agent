"""node_orchestrator_review — MDTState field contracts.

Reads (never mutated by this node):
  messages: List[BaseMessage]
    Full MDT session history: SA AIMessages, debate SystemMessage, triage HumanMessage.
    Reducer: add_messages (this node appends; prior messages are read-only here).

  sa_outputs: List[Dict]
    SA output records from all call_specialist nodes.
    Shape: [{"agent": str, "output": dict}, ...]
    Reducer: operator.add (append-only; this node only reads).

  conflict_records: List[Dict]
    KDP and CR conflict records from node_conflict_calculate + node_debate.
    Each record has: kdp_id, conflicting_agents, majority_option, minority_options,
    resolved (bool), escalated (bool), message.
    Reducer: last-writer-wins (node_debate is the sole writer; this node reads only).

Writes:
  final_report: str
    JSON-serialised MDTFinalReport.
    Reducer: last-writer-wins (only this node writes final_report in the graph).
    Written once per graph execution.

  messages: List[BaseMessage]
    Reducer: add_messages (append-only).
    Appends one AIMessage(content="# MDT Draft Report\\n<json>", name="orchestrator").

Invariants enforced at write time:
  1. final_report is always valid JSON.
  2. claim_citations inside final_report is never empty when SA citations exist.
  3. The AIMessage appended to messages always has name="orchestrator" for
     downstream traceability.

Not written by this node:
  - sa_outputs       (read-only)
  - conflict_records (read-only)
  - debate_logs      (written by node_debate)
  - audit_report     (written by node_evidence_audit)
  - patient_input    (written by node_triage)
"""
