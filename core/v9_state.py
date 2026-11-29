import operator
from typing import TypedDict, List, Dict, Any, Annotated, Optional
from langgraph.graph.message import add_messages
from langchain_core.messages import BaseMessage


def merge_dict_state(left: Optional[Dict[str, Any]], right: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """LangGraph reducer for dict-valued state channels.

    `operator.add` is correct for append-only list channels, but Python dicts do
    not support `+`. Deterministic skill outputs are keyed by skill/result name,
    so later writes should update/extend the existing mapping.
    """
    merged: Dict[str, Any] = {}
    if isinstance(left, dict):
        merged.update(left)
    if isinstance(right, dict):
        merged.update(right)
    return merged


def merge_revision_task_state(left, right):
    merged = merge_dict_state(left, right)
    for key, value in (right or {}).items():
        if value is None:
            merged.pop(key, None)
    return merged


def merge_harness_observability(left, right):
    from core.harness_observability import merge_observability
    return merge_observability(left, right)


class MDTState(TypedDict):
    """
    Global State for the MDT Orchestration Graph (V9).
    The ultimate "Medical Record Folder" and "Conversation Ledger".
    """
    # 0. The Conversation Context (The most critical piece)
    # add_messages is LangGraph's standard reducer for chat histories.
    # It automatically appends new messages, and handles message ID deduplication.
    # All Agent-to-Agent (A2A) communications and system injections go here.
    messages: Annotated[List[BaseMessage], add_messages]

    # 1. Input Data & Ground Truth
    run_contract_context: Optional[Dict[str, Any]]
    patient_input: str
    patient_id: Optional[str]
    patient_source_file: Optional[str]
    patient_visit_label: Optional[str]

    # 2. Triage Flags & Routing (Phase 0)
    triage_flags: Dict[str, bool]
    stage_1_agents: List[str]
    stage_2_agents: List[str]

    # 3. Deterministic Skill Outputs (Raw Data Vault)
    # When a deterministic Python script runs (like oncokb_query), the raw JSON
    # result is stored here. It can then be formatted into a message and injected
    # into the `messages` array for the LLM to read.
    deterministic_skill_results: Annotated[Dict[str, Any], merge_dict_state]
    prognostic_context: Optional[Dict[str, Any]]

    # 4. Reducer Aggregation: Raw SA Outputs (Phase 1)
    # Safe parallel aggregation of JSON reports from Sub-Agents
    sa_outputs: Annotated[List[Dict[str, Any]], operator.add]
    source_evidence_pool: List[Dict[str, Any]]
    evidence_receipts: Annotated[List[Dict[str, Any]], operator.add]
    workflow_validation: Optional[Dict[str, Any]]
    pharmacy_context_sha256: Optional[str]
    sa_completion_passed: Optional[bool]
    sa_completion_errors: Optional[List[str]]
    sa_evidence_density_passed: Optional[bool]
    sa_evidence_density_errors: Optional[List[str]]
    sa_evidence_density_warnings: Optional[List[str]]
    sa_evidence_review_decision: Optional[Dict[str, Any]]
    sa_preflight_warnings: Optional[List[str]]
    sa_preflight_decision: Optional[Dict[str, Any]]
    sa_revision_requests: Optional[List[Dict[str, Any]]]
    sa_revision_count: Optional[int]
    sa_base_revision_count: Optional[int]
    sa_reviewed_revision_count: Optional[int]
    sa_schema_recovery_count: Optional[int]
    sa_preflight_revision_count: Optional[int]
    sa_revision_dispatch: Optional[Dict[str, Any]]
    submitted_revision_review_retry_count: Optional[int]
    submitted_revision_review_recovery: Optional[Dict[str, Any]]
    pharmacy_execution_recovery: Optional[Dict[str, Any]]
    sa_revision_tasks: Annotated[Dict[str, Any], merge_revision_task_state]
    failure_arbitration_decision: Optional[Dict[str, Any]]
    failure_arbitration_count: Optional[int]
    failure_arbitration_stage_counts: Optional[Dict[str, int]]
    failure_arbitration_warning: Optional[str]
    harness_observability: Annotated[Dict[str, Any], merge_harness_observability]

    # 5. Cross-Validation & Consistency Metrics (Phase 1.5)
    # These are populated by the cross_agent_validator script.
    conflicts_detected: int
    kendall_w_approx: Optional[float]
    pairwise_kappa: Optional[float]
    conflict_records: List[Dict[str, Any]]

    # 6. Debate Context (Phase 1.6)
    debate_logs: Annotated[List[str], operator.add]

    # 7. Evidence Audit (Phase 2)
    audit_result: Optional[Dict[str, Any]]
    audit_recovery: Optional[Dict[str, Any]]
    egr_score: Optional[float]
    audit_passed: Optional[bool]
    inline_citation_audit_passed: Optional[bool]
    inline_citation_audit_status: Optional[str]
    inline_citation_audit_errors: Optional[List[str]]
    inline_citation_audit_structured_errors: Optional[List[Dict[str, Any]]]
    inline_citation_patch_requests: Optional[List[Dict[str, Any]]]
    inline_citation_patch_count: Optional[int]
    citation_ref_map: Optional[Dict[str, Any]]
    citation_ref_postprocess_errors: Optional[List[str]]
    duration_handoff_gaps: Optional[List[Dict[str, Any]]]

    # 8. Phase 3 Gate Results
    gate_1_passed: Optional[bool]
    gate_1_metrics: Optional[Dict[str, Any]]
    gate_1_soft_warnings: Optional[List[str]]
    actionability_warnings: Optional[List[str]]
    gate_2_passed: Optional[bool]
    gate_3_passed: Optional[bool]
    gate_3_critical_violations: Optional[List[str]]
    safety_audit_json: Optional[str]

    # 9. Final Artifacts
    final_report: Optional[str]
    revision_count: Optional[int]
    report_execution_receipt: Optional[Dict[str, Any]]
    report_request_receipts: Optional[List[Dict[str, Any]]]

class AgentCallState(TypedDict, total=False):
    """
    Local State for the individual SA Node triggered by Send()

    On initial pass (Stage 1 / Stage 2), the SA receives `patient_input` and
    starts a fresh checkpoint thread.

    On revision pass, `is_revision=True` and the orchestrator passes
    `revision_reason` (the gate's complaint) plus optional `revision_context`
    (e.g. cross-SA findings the SA didn't see before). The SA's own prior
    message history is recovered via stable-thread checkpoint resume in
    `call_specialist`, so it does NOT need its own prior output re-injected.
    """
    run_contract_context: Dict[str, Any]
    source_revision: int
    agent_name: str
    patient_input: str
    # Pass a slice of the global context if needed
    context_messages: List[BaseMessage]
    is_revision: bool
    revision_reason: str
    revision_context: str
    clinical_context: str
    review_context_sha256: str
    review_option_ids: List[str]
    review_source_options: List[Dict[str, Any]]
    review_upstream_outputs: List[Dict[str, Any]]
    evidence_receipts: List[Dict[str, Any]]
    revision_tasks: List[Dict[str, Any]]
    prior_output: Dict[str, Any]
