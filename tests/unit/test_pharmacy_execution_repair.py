"""Pharmacy execution recovery and bounded repair regressions (synthetic only)."""
import json
import pytest
from types import SimpleNamespace
from unittest.mock import patch

from langchain_core.messages import AIMessage, ToolMessage

from core.evidence_receipts import ReceiptStore, canonical_json, _fetch_v1
from core.revision_tracking import prepare_tasks
from core.v9_orchestrator_graph import (
    PHARMACY_AGENT, _current_pharmacy_repair_request, _receipt_delta,
    _replay_checkpoint_read_receipts, dispatch_sa_revisions,
    node_orchestrator_sa_preflight_review,
    route_after_orchestrator_sa_preflight_review,
)
from skills.evidence_reliability.scripts.binding import bind_one
from skills.evidence_reliability.scripts.handoff import receipt_handle


def test_specialist_debug_logging_is_opt_in_and_does_not_change_tools(monkeypatch):
    import core.sa_configs as sa_configs
    get_sa_config = sa_configs.get_sa_config
    monkeypatch.setenv("TIANTAN_SA_DEBUG", "0")
    assert get_sa_config("oncology-pharmacy-specialist")["debug"] is False
    monkeypatch.setenv("TIANTAN_SA_DEBUG", "1")
    assert get_sa_config("oncology-pharmacy-specialist")["debug"] is True
def _context():
    return {"evidence_handoff_version": "1.0.0", "evidence_policy": "standard",
            "pharmacy_review_v1": True, "receipt_run_id": "synthetic"}


def _store(source=True):
    context = _context()
    store = ReceiptStore(context, f"synthetic/{PHARMACY_AGENT}")
    if source:
        store.record("pharmacy_label_lookup", {"drug_name": "synthetic"}, {
            "status": "success", "retrieval_status": "content_available",
            "safety_sections": {"warnings_precautions": "synthetic label warning"},
        })
    return store, context


def _read_messages(store, context, *, max_chars=6000):
    source = next(row for row in store.rows() if row["tool_name"] == "pharmacy_label_lookup")
    result = _fetch_v1(store, context,
                       receipt_handle(source) + ":section:warnings_precautions",
                       0, max_chars, "")
    call = {"id": "read-1", "name": "fetch_evidence_receipt",
            "args": {"receipt_id": receipt_handle(source) + ":section:warnings_precautions",
                     "offset": 0, "max_chars": max_chars}}
    return [AIMessage(content="", tool_calls=[call]),
            ToolMessage(content=result, name="fetch_evidence_receipt",
                        tool_call_id="read-1")]


def test_exact_checkpoint_read_replay_is_idempotent_and_deduplicated():
    store, context = _store()
    messages = _read_messages(store, context)
    source = next(row for row in store.rows() if row["tool_name"] == "pharmacy_label_lookup")
    # Simulate the actual defect: the graph persisted the source but lost its read.
    resumed = ReceiptStore(context, store.scope_id, [source])
    recovered = _replay_checkpoint_read_receipts(resumed, context, messages)
    assert len(recovered) == 1
    assert _replay_checkpoint_read_receipts(resumed, context, messages) == recovered
    assert len(resumed.new_rows()) == 1
    assert len(_receipt_delta(resumed, [resumed.get(recovered[0])])) == 1
    assert _receipt_delta(resumed, [resumed.get(recovered[0])])[0]["receipt_id"] == recovered[0]


def _messages_with_parent(store, context):
    source = next(row for row in store.rows() if row["tool_name"] == "pharmacy_label_lookup")
    parent_call = {"id": "source-1", "name": "pharmacy_label_lookup",
                   "args": {"drug_name": "synthetic"}}
    parent = ToolMessage(content=canonical_json({
        "status": "success", "evidence_receipt_id": source["receipt_id"],
        "evidence_handle": source["receipt_id"], "body_chars": 100,
    }), name="pharmacy_label_lookup", tool_call_id="source-1")
    return [AIMessage(content="", tool_calls=[parent_call]), parent,
            *_read_messages(store, context)]


def _parent_tool(context, calls, result=None):
    from core.evidence_policy import current_context
    from core.evidence_receipts import call_with_receipt

    def pharmacy_label_lookup(drug_name):
        calls.append(drug_name)
        return canonical_json(result or {
            "status": "success", "retrieval_status": "content_available",
            "safety_sections": {"warnings_precautions": "synthetic label warning"},
        })

    def execute(**kwargs):
        return call_with_receipt(pharmacy_label_lookup, current_context(), (), kwargs)

    return SimpleNamespace(name="pharmacy_label_lookup", func=execute)


def test_missing_checkpoint_parent_is_reexecuted_exactly_once_without_a_model(monkeypatch):
    import core.v9_orchestrator_graph as graph
    original, context = _store()
    messages = _messages_with_parent(original, context)
    source = next(row for row in original.rows() if row["tool_name"] == "pharmacy_label_lookup")
    resumed = ReceiptStore(context, original.scope_id)
    calls = []
    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: (_ for _ in ()).throw(
        AssertionError("physical replay must not invoke a clinical model")))

    recovered = _replay_checkpoint_read_receipts(
        resumed, context, messages,
        {"pharmacy_label_lookup": _parent_tool(context, calls)})

    assert len(recovered) == 1
    assert calls == ["synthetic"]
    assert {row["receipt_id"] for row in resumed.new_rows()} == {
        source["receipt_id"], recovered[0]}
    assert _replay_checkpoint_read_receipts(
        resumed, context, messages,
        {"pharmacy_label_lookup": _parent_tool(context, calls)}) == recovered
    assert calls == ["synthetic"]


@pytest.mark.parametrize("change", ["parent", "read_id", "read_handle", "read_body"])
def test_parent_or_read_identity_and_body_changes_are_not_admitted(change):
    original, context = _store()
    messages = _messages_with_parent(original, context)
    resumed = ReceiptStore(context, original.scope_id)
    calls = []
    result = None
    if change == "parent":
        result = {"status": "success", "retrieval_status": "content_available",
                  "safety_sections": {"warnings_precautions": "changed source"}}
    elif change == "read_id":
        actual = json.loads(messages[-1].content)
        actual["evidence_receipt_id"] = "er_changed"
        messages[-1].content = canonical_json(actual)
    elif change == "read_handle":
        actual = json.loads(messages[-1].content)
        actual["evidence_handle"] = "Echanged"
        messages[-1].content = canonical_json(actual)
    else:
        actual = json.loads(messages[-1].content)
        actual["text"] = "changed read"
        messages[-1].content = canonical_json(actual)

    assert _replay_checkpoint_read_receipts(
        resumed, context, messages,
        {"pharmacy_label_lookup": _parent_tool(context, calls, result)}) == []
    assert resumed.new_rows() == []


def test_later_same_argument_parent_cannot_substitute_for_missing_attempt():
    original, context = _store()
    messages = _messages_with_parent(original, context)
    later = original.record("pharmacy_label_lookup", {"drug_name": "synthetic"}, {
        "status": "success", "retrieval_status": "content_available",
        "safety_sections": {"warnings_precautions": "later source attempt"},
    })
    resumed = ReceiptStore(context, original.scope_id, [later])
    calls = []

    assert _replay_checkpoint_read_receipts(
        resumed, context, messages,
        {"pharmacy_label_lookup": _parent_tool(context, calls)}) == []
    assert calls == []
    assert [row["receipt_id"] for row in resumed.rows()] == [later["receipt_id"]]


def test_checkpoint_read_replay_recovers_earlier_attempt_when_later_attempt_is_persisted():
    store, context = _store()
    first_messages = _read_messages(store, context)
    source = next(row for row in store.rows() if row["tool_name"] == "pharmacy_label_lookup")
    args = {"receipt_id": receipt_handle(source) + ":section:warnings_precautions",
            "offset": 0, "max_chars": 6000}
    second_result = _fetch_v1(store, context, args["receipt_id"], 0, 6000, "")
    second_messages = [
        AIMessage(content="", tool_calls=[{
            "id": "read-2", "name": "fetch_evidence_receipt", "args": args,
        }]),
        ToolMessage(content=second_result, name="fetch_evidence_receipt",
                    tool_call_id="read-2"),
    ]
    messages = [*first_messages, *second_messages]
    reads = [json.loads(message.content)["evidence_receipt_id"]
             for message in messages if isinstance(message, ToolMessage)]
    later_read = store.get(reads[1])

    resumed = ReceiptStore(context, store.scope_id, [source, later_read])
    recovered = _replay_checkpoint_read_receipts(resumed, context, messages)

    assert recovered == reads
    assert [row["receipt_id"] for row in resumed.new_rows()] == [reads[0]]
    first_delta = _receipt_delta(resumed, (resumed.get(receipt_id) for receipt_id in recovered))
    assert [row["receipt_id"] for row in first_delta] == [reads[0]]

    persisted = [source, later_read, *first_delta]
    next_store = ReceiptStore(context, store.scope_id, persisted)
    second_recovery = _replay_checkpoint_read_receipts(next_store, context, messages)
    assert second_recovery == reads
    assert _receipt_delta(next_store, (next_store.get(receipt_id) for receipt_id in second_recovery)) == []
    assert _replay_checkpoint_read_receipts(next_store, context, [*messages, *messages]) == reads
    for receipt_id in reads:
        row = resumed.get(receipt_id)
        assert row is not None
        assert bind_one({"claim_id": "ph_" + receipt_id[-4:], "claim": "synthetic",
                         "evidence_handle": receipt_handle(row)},
                        resumed.rows(), {**context, "_receipt_store": resumed}) is None


def test_specialist_returns_receipt_from_final_checkpoint_exactly_once(monkeypatch, tmp_path):
    import core.v9_orchestrator_graph as graph
    from core.evidence_policy import evidence_context

    store, context = _store()
    messages = _read_messages(store, context)
    messages[0].content = ""
    source = next(row for row in store.rows() if row["tool_name"] == "pharmacy_label_lookup")

    class CheckpointAgent:
        def __init__(self):
            self.reads = 0

        def get_state(self, config):
            self.reads += 1
            return SimpleNamespace(values={} if self.reads == 1 else {"messages": messages})

        def stream(self, payload, **kwargs):
            yield {"messages": messages}

    agent = CheckpointAgent()
    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: agent)
    import core.trace_recorder as trace_recorder
    monkeypatch.setattr(trace_recorder, "get_sa_checkpointer", lambda *args: object())
    trace_recorder._SA_CHECKPOINTER_CACHE.clear()
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": None, "system_prompt": "Submit synthetic assessment"})
    with evidence_context(context):
        record = graph.call_specialist({
            "agent_name": PHARMACY_AGENT, "patient_input": "synthetic",
            "evidence_receipts": [source], "run_contract_context": context,
            "review_context_sha256": "a" * 64, "review_option_ids": [],
        }, {"configurable": {"thread_id": "synthetic", "trace_run_dir": str(tmp_path)}})

    assert agent.reads >= 2, "Replay must use the actual final SA checkpoint, not captured locals"
    returned = record["evidence_receipts"]
    assert len(returned) == 1 and returned[0]["tool_name"] == "fetch_evidence_receipt"
    assert record["sa_outputs"][0]["replayed_read_receipt_ids"] == [returned[0]["receipt_id"]]
    assert len({row["receipt_id"] for row in returned}) == len(returned)


def test_tampered_read_result_and_missing_parent_are_not_admitted():
    store, context = _store()
    messages = _read_messages(store, context)
    tampered = json.loads(messages[1].content)
    tampered["text"] = "different text"
    messages[1].content = canonical_json(tampered)
    assert _replay_checkpoint_read_receipts(store, context, messages) == []

    store, context = _store(source=False)
    store.record("pharmacy_label_lookup", {"drug_name": "unavailable"}, {
        "status": "error", "reason": "no_hits"})
    call = {"id": "read-1", "name": "fetch_evidence_receipt",
            "args": {"receipt_id": "Einvalid:section:warnings_precautions"}}
    result = {"status": "error", "reason": "unknown_or_invalid_run_receipt",
              "evidence_handle": "invented", "evidence_receipt_id": "invented"}
    messages = [AIMessage(content="", tool_calls=[call]),
                ToolMessage(content=canonical_json(result),
                            name="fetch_evidence_receipt", tool_call_id="read-1")]
    assert _replay_checkpoint_read_receipts(store, context, messages) == []


def test_incomplete_label_read_binds_only_its_exact_window_after_replay():
    store, context = _store()
    source = next(row for row in store.rows() if row["tool_name"] == "pharmacy_label_lookup")
    body = json.loads(source["result_json"])
    body["safety_sections"]["warnings_precautions"] = "part one " + "x" * 100
    source = store.record("pharmacy_label_lookup", {"drug_name": "synthetic-long"}, body)
    result = _fetch_v1(store, context,
                       receipt_handle(source) + ":section:warnings_precautions",
                       0, 10, "")
    assert json.loads(result)["continuation_offset"] is not None
    read = next(row for row in store.rows() if row["tool_name"] == "fetch_evidence_receipt")
    context["_receipt_store"] = store
    claim = {"claim_id": "ph_partial", "claim": "synthetic",
             "evidence_handle": receipt_handle(read)}
    assert bind_one(claim, store.rows(), context) is None
    assert claim["source_core_summary"] == "part one x"
    assert "source_snapshot_scope" not in claim


def _minimal_assessment(context_hash="a" * 64):
    """Structurally complete synthetic review, not a clinical validation."""
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import FACT_PARAMETERS
    return {
        "source_context_sha256": context_hash,
        "medication_reconciliation": [],
        "option_reviews": [{"source_option_id": "option-1", "status": "unresolved",
                            "assessment": "Synthetic routing fixture", "limitations": "Not clinically reviewed"}],
        "eligibility_and_safety": [], "monitoring_and_reassessment": [],
        "fact_checks": [{"parameter": name, "status": "missing", "assessment": "No synthetic fact supplied"}
                        for name in sorted(FACT_PARAMETERS)],
        "evidence_obligations": [], "findings": [], "limitations": "Synthetic only",
        "evidence_support_matrix": [{
            "clinical_question": "Synthetic coverage question", "option_ids": ["option-1"],
            "evidence_ids": ["ph_01"], "support": "uncertain",
            "patient_applicability": "Not assessed", "limitations_and_next_step": "No clinical conclusion",
        }],
    }


def _pharmacy_record(binding=True):
    return {"agent": PHARMACY_AGENT, "output_id": f"synthetic/{PHARMACY_AGENT}/0",
            "source_revision": 0, "status": "success", "extraction_method": "tool_calls",
            "output": {"reasoning": "synthetic", "pharmacy_assessment": {}},
            "binding_findings": ([{"claim_id": "ph_01", "reason": "unknown_or_ambiguous_run_handle",
                                  "recovery": "Read an actual receipt", "source_handle": "invalid"}]
                                 if binding else [])}


def _state():
    return {"patient_input": "synthetic patient", "run_contract_context": {"pharmacy_review_v1": True},
            "sa_outputs": [_pharmacy_record()], "sa_revision_tasks": {},
            "workflow_validation": {"findings": [{
                "finding_id": "fact-1", "owner": PHARMACY_AGENT, "kind": "patient_fact",
                "location": "fact_checks.neutrophils", "description": "Non-exact quote",
                "repair_instruction": "Use an exact patient-record substring",
            }]}}


def test_current_pharmacy_binding_and_workflow_receipt_findings_deduplicate():
    state = _state()
    state["workflow_validation"] = {"findings": [{
        "finding_id": "wv_receipt", "owner": PHARMACY_AGENT,
        "kind": "missing_evidence", "location": "pharmacy_citations.ph_01",
        "description": "外部药学声明没有有效真实工具回执",
        "repair_instruction": "Read an actual receipt",
    }]}
    request = _current_pharmacy_repair_request(state)
    assert "1 unresolved structural, receipt or patient-fact finding(s)" in request["reason"]


def test_pharmacy_durable_receipt_conflict_cannot_fall_through_to_generation(
        monkeypatch, tmp_path):
    import core.v9_orchestrator_graph as graph
    from core.evidence_policy import evidence_context
    from core.evidence_receipts import DurableReceiptError

    context = _context()
    monkeypatch.setattr(graph, "current_review", lambda *args: None)
    monkeypatch.setattr(graph, "pharmacy_source_context", lambda *args, **kwargs: {
        "source_context_sha256": "a" * 64, "source_option_ids": []})
    monkeypatch.setattr(graph, "ReceiptStore", lambda *args, **kwargs: (_ for _ in ()).throw(
        DurableReceiptError("conflicting_durable_receipt")))
    monkeypatch.setattr(graph, "call_specialist", lambda *args: (_ for _ in ()).throw(
        AssertionError("A receipt identity conflict must stop before generation")))
    with evidence_context(context), pytest.raises(DurableReceiptError, match="conflicting"):
        graph.node_pharmacy_review({
            "patient_input": "synthetic", "sa_outputs": [_pharmacy_record()],
            "evidence_receipts": [], "run_contract_context": context,
            "sa_revision_tasks": {}, "workflow_validation": {"findings": []},
        }, {"configurable": {"thread_id": "synthetic", "trace_run_dir": str(tmp_path)}})


def test_incomplete_report_audit_does_not_starve_pharmacy_source_repair():
    import core.v9_orchestrator_graph as graph
    state = {
        **_state(), "final_report": json.dumps({"claim_citations": []}),
        "audit_result": {"audit_execution_status": "incomplete"},
        "run_contract_context": {"pharmacy_review_v1": True,
                                 "evidence_handoff_version": "1.0.0"},
        "sa_revision_count": 0,
    }
    requests = graph._source_repair_requests(state)
    assert [row["finding_id"] for row in requests] == ["pharmacy_current_findings"]
    assert graph._infer_failure_stage(state) == "clinical_source_repair"
    assert graph.route_after_gate_1(state) == "node_prepare_quality_repair"
    prepared = graph.node_prepare_quality_repair(state)
    routed = {**state, **prepared,
              "sa_revision_tasks": graph.prepare_tasks(
                  {**state, **prepared}, graph._latest_sa_outputs(state["sa_outputs"]))}
    assert graph.dispatch_sa_revisions(routed)[0].arg["agent_name"] == PHARMACY_AGENT


def test_incomplete_report_audit_does_not_repair_stale_other_sa_findings():
    import core.v9_orchestrator_graph as graph
    from tests.unit.test_holistic_audit_contract import valid_finding
    state = {
        "final_report": json.dumps({"claim_citations": []}),
        "audit_result": {"audit_execution_status": "incomplete",
                         "clinical_findings": [valid_finding()]},
        "run_contract_context": {"pharmacy_review_v1": True,
                                 "evidence_handoff_version": "1.0.0"},
        "sa_outputs": [], "sa_revision_tasks": {}, "workflow_validation": {"findings": []},
        "gate_1_passed": False,
    }
    assert graph._source_repair_requests(state) == []
    assert graph._infer_failure_stage(state) == "gate_1"
    assert graph.route_after_gate_1(state) == "node_orchestrator_failure_arbitration"


def test_observed_pharmacy_defect_enters_bounded_revision_and_exact_review_path():
    state = _state()
    decision = node_orchestrator_sa_preflight_review(state)
    assert decision["sa_revision_requests"][0]["agent"] == PHARMACY_AGENT
    instruction = decision["sa_revision_requests"][0]["instruction"]
    for expected in ("list_run_receipts", "whole-section coverage", "fact_checks", "option_review",
                     "evidence_support_matrix", "verbatim", "partial_content", "withdraw",
                     "not_applicable", "blocked_by_policy"):
        assert expected in instruction
    state.update(decision)
    assert route_after_orchestrator_sa_preflight_review(state) == "node_prepare_sa_revisions"
    state["sa_revision_tasks"] = prepare_tasks(state, state["sa_outputs"])
    send = dispatch_sa_revisions(state)[0]
    assert send.arg["agent_name"] == PHARMACY_AGENT
    assert send.arg["is_revision"] is True
    assert send.arg["source_revision"] == 1
    assert send.arg["prior_output"], "Pharmacy must see its submitted clinical output for repair"
    task_ids = {task["finding_id"] for task in send.arg["revision_tasks"]}
    assert task_ids == {"binding_ph_01", "fact-1"}
    from core.revision_review import submitted_tasks
    state["sa_revision_tasks"] = {
        key: {**task, "status": "awaiting_clinical_review", "checked_output_id": "new",
              "checked_revision": 1}
        for key, task in state["sa_revision_tasks"].items()
    }
    assert len(submitted_tasks(state)) == 2
    assert _current_pharmacy_repair_request(state) is None
    # Routing uses the observed current findings even while review is awaited;
    # the actual SA dispatch still cannot treat an awaited Output as rejected.
    assert _current_pharmacy_repair_request(state, pending_request=True) is not None


def test_workflow_validation_routes_disappeared_old_finding_to_deterministic_review(monkeypatch):
    import core.v9_orchestrator_graph as graph
    record = _pharmacy_record(binding=False)
    key = PHARMACY_AGENT + ":identity"
    state = {
        **_state(), "sa_outputs": [record],
        "sa_revision_tasks": {key: {
            "owner": PHARMACY_AGENT, "finding_id": "identity", "status": "unresolved",
            "description": "Old identity defect", "required_action": "Reconcile identity",
            "acceptance_checks": [], "closure_policy": "mechanical_absence",
            "baseline_revision": 0, "checked_revision": 0,
            "checked_output_id": record["output_id"],
        }},
    }
    monkeypatch.setattr(graph, "_current_pharmacy_findings", lambda state: {
        "status": "clear", "clinical_approval": True, "findings": []})
    result = graph.node_workflow_validation(state)
    task = result["sa_revision_tasks"][key]
    assert task["status"] == "awaiting_clinical_review"
    assert task["current_workflow_finding_present"] is False
    assert graph.route_after_workflow_validation({**state, **result}) == "node_submitted_revision_review"


def test_awaiting_review_survives_workflow_validation_without_new_generation():
    state = _state()
    state["sa_outputs"] = [_pharmacy_record(binding=False)]
    state["sa_revision_tasks"] = {"task": {
        "owner": PHARMACY_AGENT, "finding_id": "task", "status": "awaiting_clinical_review",
        "description": "Submitted exact generation", "required_action": "Review exact Output",
    }}
    graph_module = __import__("core.v9_orchestrator_graph", fromlist=["node_workflow_validation"])
    result = graph_module.node_workflow_validation(state)
    state.update(result)
    assert graph_module.route_after_orchestrator_sa_preflight_review(state) == "node_prepare_sa_revisions"
    # The pending-request projection is only for routing. It never reopens the
    # awaiting task or substitutes mechanical admission for clinical closure.
    assert graph_module._current_pharmacy_repair_request(state) is None
    assert graph_module.open_tasks(state["sa_revision_tasks"], PHARMACY_AGENT)[0]["status"] == "awaiting_clinical_review"
    assert graph_module.dispatch_sa_revisions(state) == "node_submitted_revision_review"


def test_stale_workflow_projection_cannot_reopen_a_reviewed_resolved_finding():
    from core.v9_orchestrator_graph import _current_pharmacy_repair_request
    state = _state()
    state["sa_outputs"] = [_pharmacy_record(binding=False)]
    state["sa_revision_tasks"] = {PHARMACY_AGENT + ":fact-1": {
        "description": "Old patient fact defect", "required_action": "Correct the quote",
        "target_field": "fact_checks.neutrophils", "acceptance_checks": [],
        "checked_output_id": state["sa_outputs"][0]["output_id"],
        "clinical_review": {"status": "resolved", "rationale": "Exact Output reviewed"},
    }}
    assert _current_pharmacy_repair_request(state, pending_request=True) is None
    refreshed = {**state, "workflow_validation": {"status": "clear", "findings": []}}
    assert _current_pharmacy_repair_request(refreshed, pending_request=True) is None


def test_quality_repair_cannot_overwrite_an_awaiting_exact_output_review():
    import core.v9_orchestrator_graph as graph
    state = _state()
    state["sa_revision_tasks"] = {"task": {
        "owner": PHARMACY_AGENT, "finding_id": "task", "status": "awaiting_clinical_review",
        "checked_output_id": "synthetic/oncology-pharmacy-specialist/0",
        "description": "Submitted exact generation", "required_action": "Review exact Output",
    }}
    state["sa_revision_requests"] = [{"agent": PHARMACY_AGENT, "reason": "Later report finding"}]
    assert graph.dispatch_sa_revisions(state) == "node_submitted_revision_review"


def test_pharmacy_checkpoint_recovery_binds_original_claim_ids_without_new_llm(monkeypatch, tmp_path):
    import core.v9_orchestrator_graph as graph
    from core.evidence_policy import evidence_context
    store, context = _store()
    source = next(row for row in store.rows() if row["tool_name"] == "pharmacy_label_lookup")
    messages = _read_messages(store, context)
    read = next(row for row in store.rows() if row["tool_name"] == "fetch_evidence_receipt")
    # The original graph process crashed after the tool read but before its
    # receipt/result reducer was committed. Keep the exact output and citation.
    source_receipts = [source]
    checkpoint = SimpleNamespace(checkpoint={"channel_values": {"messages": messages}})
    monkeypatch.setattr("core.trace_recorder.get_sa_checkpointer",
                        lambda *args: SimpleNamespace(get_tuple=lambda config: checkpoint))
    contexts = []
    new_read = store.record("fetch_evidence_receipt", {
        "receipt_id": source["receipt_id"], "offset": 0,
        "max_chars": 6000, "section": "warnings_precautions", "selector": "section:warnings_precautions",
    }, {"status": "success", "text": "new revision read"})

    def capture(state, config=None):
        contexts.append(state)
        return {"sa_outputs": [], "evidence_receipts": [new_read]}

    monkeypatch.setattr(graph, "call_specialist", capture)
    monkeypatch.setattr(graph, "pharmacy_source_context", lambda outputs, patient, **projection: {
        "source_context_sha256": "a" * 64, "source_option_ids": ["option-1"],
    })
    record = _pharmacy_record()
    record["review_context_sha256"] = "a" * 64
    record["output"]["pharmacy_citations"] = [{
        "claim_id": "ph_01", "claim": "Synthetic label warning",
        "citation": "Synthetic label", "source_core_summary": "Synthetic label warning",
        "evidence_level": "Drug label", "evidence_handle": receipt_handle(read),
    }, {
        "claim_id": "ph_02", "claim": "Unresolved synthetic label claim",
        "citation": "Unread synthetic label", "source_core_summary": "Unread label claim",
        "evidence_level": "Drug label",
        "evidence_handle": "Eunavailable:section:warnings_precautions",
    }]
    with evidence_context(context):
        result = graph.node_pharmacy_review({
            "patient_input": "synthetic", "sa_outputs": [record],
            "evidence_receipts": source_receipts, "run_contract_context": context,
            "sa_revision_tasks": {}, "workflow_validation": {"findings": []},
        }, {"configurable": {"thread_id": "synthetic", "trace_run_dir": str(tmp_path)}})
    assert [row["receipt_id"] for row in result["evidence_receipts"]] == [
        read["receipt_id"], new_read["receipt_id"],
    ]
    assert len({row["receipt_id"] for row in result["evidence_receipts"]}) == 2
    assert len(contexts) == 1
    assert contexts[0]["evidence_receipts"][-1]["receipt_id"] == read["receipt_id"]
    assert contexts[0]["is_revision"] is True
    assert result["sa_revision_requests"], "Recovered receipts do not approve remaining clinical findings"


def test_checkpoint_recovery_completes_exact_review_graph_without_second_generation(monkeypatch, tmp_path):
    """Exercise the actual conditional edges and append/merge state reducers."""
    import core.v9_orchestrator_graph as graph
    from core.evidence_policy import evidence_context
    from core.revision_tracking import evaluate_tasks
    from core.revision_review import submitted_tasks
    from core.v9_state import MDTState
    from langgraph.graph import END, START, StateGraph

    store, context = _store()
    source = next(row for row in store.rows() if row["tool_name"] == "pharmacy_label_lookup")
    messages = _read_messages(store, context)
    read = next(row for row in store.rows() if row["tool_name"] == "fetch_evidence_receipt")
    checkpoint = SimpleNamespace(checkpoint={"channel_values": {"messages": messages}})
    monkeypatch.setattr("core.trace_recorder.get_sa_checkpointer",
                        lambda *args: SimpleNamespace(get_tuple=lambda config: checkpoint))
    # The initial clinical-output admission failure is unrelated to the exact
    # read being tested. Admit only this complete synthetic review for the
    # routing graph; this is not an independent clinical approval.
    monkeypatch.setattr(graph, "_valid_clinical_output", lambda record: bool(record))
    # The synthetic reviewer below supplies clinical closure for this complete
    # structural fixture. Its workflow validator projection must use that same
    # fixture rather than retaining the deliberately incomplete initial output.
    monkeypatch.setattr(graph, "validate_review", lambda patient, outputs, receipts, run_context:
                        {"status": "clear", "findings": []})
    monkeypatch.setattr(graph, "pharmacy_source_context", lambda outputs, patient, **projection: {
        "source_context_sha256": "a" * 64, "source_option_ids": ["option-1"],
    })
    monkeypatch.setattr(graph, "current_review", lambda outputs, patient: next((
        {"source_context_sha256": "a" * 64, "source_sa_output_id": row["output_id"]}
        for row in outputs if row.get("agent") == PHARMACY_AGENT
        and row.get("source_revision") == 1), None))
    original = _pharmacy_record()
    original["review_context_sha256"] = "a" * 64
    original["binding_findings"] = [{
        "claim_id": "ph_02", "reason": "unknown_or_ambiguous_run_handle",
        "recovery": "Read an actual receipt", "source_handle": "Eunavailable",
    }]
    original["output"]["pharmacy_citations"] = [{
        "claim_id": "ph_01", "claim": "Synthetic label warning",
        "citation": "Synthetic label", "source_core_summary": "Synthetic label warning",
        "evidence_level": "Drug label", "evidence_handle": receipt_handle(read),
    }, {
        "claim_id": "ph_02", "claim": "Unresolved synthetic label claim",
        "citation": "Unread synthetic label", "source_core_summary": "Unread label claim",
        "evidence_level": "Drug label",
        "evidence_handle": "Eunavailable:section:warnings_precautions",
    }]
    generations = []
    new_read = store.record("fetch_evidence_receipt", {
        "receipt_id": source["receipt_id"], "offset": 0,
        "max_chars": 6000, "section": "warnings_precautions", "selector": "section:warnings_precautions",
    }, {"status": "success", "text": "new revision read"})

    def submit(state, config=None):
        generations.append(state)
        submitted = _pharmacy_record(binding=False)
        submitted.update(source_revision=1, output_id=f"synthetic/{PHARMACY_AGENT}/1")
        submitted["output"]["pharmacy_assessment"] = _minimal_assessment()
        submitted["output"]["pharmacy_citations"] = [dict(original["output"]["pharmacy_citations"][0])]
        submitted["output"]["pharmacy_assessment"]["limitations"] = (
            "ph_02 withdrawn because the synthetic unread source did not support the prior claim; "
            "remaining limitation: no readable evidence; next action: reassess only after a direct read."
        )
        submitted["review_context_sha256"] = "a" * 64
        assert state["revision_tasks"], "The pre-submission repair ledger must reach the SA"
        return {"sa_outputs": [submitted], "evidence_receipts": [new_read]}

    monkeypatch.setattr(graph, "call_specialist", submit)

    def validate(state):
        return {"workflow_validation": {"status": "clear", "findings": []},
                "sa_revision_tasks": evaluate_tasks(
                    state.get("sa_revision_tasks"), graph._latest_sa_outputs(state["sa_outputs"])),
                "sa_revision_requests": []}

    reviewed_outputs = []

    def review(state):
        tasks = submitted_tasks(state)
        reviewed_outputs.append([task["checked_output_id"] for task in tasks])
        resolutions = [{
            "owner": task["owner"], "finding_id": task["finding_id"],
            "status": "resolved", "rationale": "Synthetic exact-output clinical review",
            "checked_output_id": task["checked_output_id"],
            "checked_revision": task["checked_revision"],
        } for task in tasks]
        ledger = {key: {**task, "status": "resolved", "clinical_review": next(
            row for row in resolutions
            if row["owner"] == task["owner"] and row["finding_id"] == task["finding_id"])}
            for key, task in state["sa_revision_tasks"].items()}
        return {"sa_revision_tasks": ledger, "audit_result": {"submitted_revision_review": {
            "status": "complete",
            "reviewed_submission_identities": [{key: task.get(key) for key in (
                "owner", "finding_id", "checked_output_id", "checked_revision")}
                for task in tasks],
            "expected_task_identities": [(task["owner"], task["finding_id"]) for task in tasks],
            "revision_resolutions": resolutions, "errors": [],
        }}}

    builder = StateGraph(MDTState)
    builder.add_node("pharmacy", graph.node_pharmacy_review)
    builder.add_node("workflow", validate)
    builder.add_node("preflight", graph.node_orchestrator_sa_preflight_review)
    builder.add_node("prepare", graph.node_prepare_sa_revisions)
    builder.add_node("quality", graph.node_prepare_quality_repair)
    builder.add_node("submit", graph.call_specialist)
    builder.add_node("aggregate", lambda state: None)
    builder.add_node("completion", graph.node_sa_completion_gate)
    builder.add_node("review", review)
    builder.add_node("finish", lambda state: {"messages": []})
    builder.add_edge(START, "pharmacy")
    builder.add_edge("pharmacy", "workflow")
    builder.add_conditional_edges("workflow", graph.route_after_workflow_validation,
                                  {"node_orchestrator_sa_preflight_review": "preflight",
                                   "node_submitted_revision_review": "review"})
    builder.add_conditional_edges("preflight", graph.route_after_orchestrator_sa_preflight_review,
                                  {"node_prepare_sa_revisions": "prepare",
                                   "node_cross_validate": "finish",
                                   "node_conflict_calculate": "finish", END: END})
    builder.add_conditional_edges("prepare", graph.dispatch_sa_revisions,
                                  {"call_specialist_revision": "submit",
                                   "node_submitted_revision_review": "review", END: END})
    builder.add_edge("quality", "prepare")
    builder.add_edge("submit", "aggregate")
    builder.add_edge("aggregate", "completion")
    builder.add_conditional_edges("completion", graph.route_after_sa_completion,
                                  ["review", "pharmacy"])
    builder.add_conditional_edges("review", graph.route_after_submitted_revision_review,
                                  {"node_pharmacy_review": "pharmacy",
                                   "node_prepare_quality_repair": "quality", END: END})
    app = builder.compile()
    config = {"configurable": {"thread_id": "synthetic", "trace_run_dir": str(tmp_path)}}
    with evidence_context(context):
        result = app.invoke({
            "patient_input": "synthetic", "sa_outputs": [original],
            "evidence_receipts": [source], "run_contract_context": context,
            "sa_revision_tasks": {}, "workflow_validation": {"findings": []},
            "sa_revision_count": 0,
        }, config)
    assert len(generations) == 1, "Recovered output must cause exactly one bounded submission"
    assert generations[0]["prior_output"]["pharmacy_citations"][0]["claim_id"] == "ph_01"
    assert len(reviewed_outputs) == 1, "The exact Output must be reviewed exactly once"
    assert set(reviewed_outputs[0]) == {f"synthetic/{PHARMACY_AGENT}/1"}
    assert len(generations) == 1, "Review and cache reuse must not purchase another generation"
    assert graph._latest_sa_outputs(result["sa_outputs"])[0]["source_revision"] == 1
    assert all(task["status"] == "resolved" for task in result["sa_revision_tasks"].values())
    receipt_ids = [row["receipt_id"] for row in result["evidence_receipts"]]
    assert len(receipt_ids) == len(set(receipt_ids)) == 3
    assert {read["receipt_id"], new_read["receipt_id"]} <= set(receipt_ids)


def test_awaiting_review_survives_context_reuse_without_new_generation():
    state = _state()
    state["workflow_validation"] = {"findings": []}
    state["sa_outputs"] = [_pharmacy_record(binding=False)]
    state["sa_revision_tasks"] = {"task": {
        "owner": PHARMACY_AGENT, "finding_id": "task", "status": "awaiting_clinical_review",
        "description": "Submitted", "required_action": "Review exact Output",
    }}
    assert _current_pharmacy_repair_request(state) is None


def test_matrix_coverage_is_one_current_mechanical_task_not_global_task_noise():
    import core.v9_orchestrator_graph as graph
    from core.revision_tracking import evaluate_tasks
    record = _pharmacy_record(binding=False)
    record["output"]["pharmacy_assessment"] = {
        "option_reviews": [{"source_option_id": "option-1"}],
        "evidence_support_matrix": [],
        "limitations": (
            "ph_01 withdrawn because the synthetic source was unsupported; "
            "remaining limitation: reassess only with direct evidence."
        ),
    }
    def request():
        return {"agent": PHARMACY_AGENT, "finding_id": "binding_ph_01",
                "reason": "Bind this claim", "instruction": "Read the receipt",
                "acceptance_checks": [{"kind": "bound_claims", "path": "", "claim_ids": ["ph_01"]}]}
    state = {
        **_state(), "sa_outputs": [record],
        "sa_revision_requests": [request()],
        "workflow_validation": {"findings": []},
        "sa_revision_tasks": {},
    }
    prepared = prepare_tasks(state, [record])
    assert [c["kind"] for c in prepared[f"{PHARMACY_AGENT}:binding_ph_01"]["acceptance_checks"]] == ["bound_claims"]
    assert all(c["kind"] != "matrix_option_coverage"
               for task in prepared.values() for c in task["acceptance_checks"])
    evaluated = evaluate_tasks(prepared, [{**record, "source_revision": 1, "output_id": "new"}])
    assert evaluated[f"{PHARMACY_AGENT}:binding_ph_01"]["status"] == "awaiting_clinical_review"
    # Migration of a legacy ledger removes only the known incorrect global
    # derivation; the citation's own acceptance check and identity survive.
    stale = prepared[f"{PHARMACY_AGENT}:binding_ph_01"]
    stale["acceptance_checks"].append({
        "kind": "matrix_option_coverage",
        "path": "pharmacy_assessment.evidence_support_matrix", "claim_ids": [],
    })
    migrated = prepare_tasks({
        **state, "sa_revision_tasks": {f"{PHARMACY_AGENT}:binding_ph_01": stale},
    }, [record])
    assert [c["kind"] for c in migrated[f"{PHARMACY_AGENT}:binding_ph_01"]["acceptance_checks"]] == ["bound_claims"]


def test_matrix_gap_is_an_unresolved_current_mechanical_task():
    from core.revision_tracking import evaluate_tasks
    record = _pharmacy_record(binding=False)
    record["output"]["pharmacy_assessment"] = {
        "option_reviews": [{"source_option_id": "option-1"}],
        "evidence_support_matrix": [],
    }
    matrix_finding = {
        "finding_id": "matrix", "owner": PHARMACY_AGENT, "kind": "missing_evidence",
        "location": "evidence_support_matrix",
        "description": "A current option has no matrix row",
        "repair_instruction": "Cover every current option/component",
    }
    state = {
        **_state(), "sa_outputs": [record],
        "sa_revision_requests": [{"agent": PHARMACY_AGENT, "finding_id": "matrix",
                                  "target_field": "pharmacy_assessment.evidence_support_matrix",
                                  "reason": "Missing current matrix coverage"}],
        # The actual workflow validator observes the defect. Task preparation
        # creates its specific check from the request target, not global noise.
        "workflow_validation": {"findings": []},
        "sa_revision_tasks": {},
    }
    evaluated = evaluate_tasks(prepare_tasks(state, [record]), [{**record, "source_revision": 1, "output_id": "new"}])
    matrix = evaluated[f"{PHARMACY_AGENT}:matrix"]
    assert [c["kind"] for c in matrix["acceptance_checks"]] == ["matrix_option_coverage"]
    assert matrix["status"] == "unresolved"
    assert matrix["mechanical_failures"], "A genuine matrix gap must never be hidden for review admission"
    observed = prepare_tasks({**state, "workflow_validation": {"findings": [matrix_finding]}}, [record])
    assert observed[f"{PHARMACY_AGENT}:matrix"]["target_field"] == "pharmacy_assessment.evidence_support_matrix"


@pytest.mark.parametrize("checkpoint_available", [True, False])
def test_recovered_current_receipts_replace_stale_workflow_projection(
        monkeypatch, tmp_path, checkpoint_available):
    import core.v9_orchestrator_graph as graph
    from core.evidence_policy import evidence_context
    store, context = _store()
    source = next(row for row in store.rows() if row["tool_name"] == "pharmacy_label_lookup")
    messages = _read_messages(store, context)
    read = next(row for row in store.rows() if row["tool_name"] == "fetch_evidence_receipt")
    checkpoint = (SimpleNamespace(checkpoint={"channel_values": {"messages": messages}})
                  if checkpoint_available else None)
    if not checkpoint_available:
        from core.evidence_receipts import ReceiptStore, persistent_receipt_db_path
        durable = ReceiptStore(context, f"synthetic/{PHARMACY_AGENT}", db_path=(
            persistent_receipt_db_path(tmp_path, "synthetic", "synthetic")))
        durable._write_durable(source)
        durable._write_durable(read)
    monkeypatch.setattr("core.trace_recorder.get_sa_checkpointer",
                        lambda *args: SimpleNamespace(get_tuple=lambda config: checkpoint))
    record = _pharmacy_record()
    record["output"]["pharmacy_assessment"] = _minimal_assessment()
    record["review_context_sha256"] = "a" * 64
    record["output"]["pharmacy_citations"] = [{
        "claim_id": "ph_01", "claim": "Synthetic label warning",
        "citation": "Synthetic label", "evidence_level": "Drug label",
        "evidence_handle": receipt_handle(read),
    }]
    observed = []

    def reject_generation(state, config=None):
        raise AssertionError("A recovered receipt must rebind before deciding to regenerate")

    monkeypatch.setattr(graph, "call_specialist", reject_generation)

    def validate(patient, outputs, receipts, run_context):
        observed.append([row["receipt_id"] for row in receipts])
        return {"status": "clear", "findings": []}

    monkeypatch.setattr(graph, "validate_review", validate)
    monkeypatch.setattr(graph, "pharmacy_source_context", lambda outputs, patient, **projection: {
        "source_context_sha256": "a" * 64, "source_option_ids": ["option-1"],
    })
    with patch("core.trace_recorder.get_sa_checkpointer",
               return_value=SimpleNamespace(get_tuple=lambda config: checkpoint)), \
            patch.object(graph, "current_review", return_value={"unchanged": True}):
        result = graph.node_pharmacy_review({
            "patient_input": "synthetic", "sa_outputs": [record],
            "evidence_receipts": [source], "run_contract_context": context,
            "sa_revision_tasks": {}, "workflow_validation": {"findings": [{
                "finding_id": "stale", "owner": PHARMACY_AGENT,
                "location": "pharmacy_citations.ph_01", "description": "Old receipt projection",
                "repair_instruction": "Old instruction",
            }]},
        }, {"configurable": {"thread_id": "synthetic", "trace_run_dir": str(tmp_path)}})
    assert read["receipt_id"] in observed[0]
    assert result["workflow_validation"]["findings"] == []
    assert result["sa_revision_requests"] == []
    rebound = next(row for row in result["sa_outputs"] if row["agent"] == PHARMACY_AGENT)
    assert rebound["binding_findings"] == []


@pytest.mark.parametrize("read_already_persisted", [False, True])
@pytest.mark.parametrize("stale_request", [False, True])
def test_recovered_current_submission_replaces_stale_repair_with_exact_review(
        monkeypatch, tmp_path, read_already_persisted, stale_request):
    import core.v9_orchestrator_graph as graph
    from core.evidence_policy import evidence_context
    from core.revision_tracking import apply_audit_resolutions, prepare_tasks
    store, context = _store()
    source = next(row for row in store.rows() if row["tool_name"] == "pharmacy_label_lookup")
    messages = _read_messages(store, context)
    read = next(row for row in store.rows() if row["tool_name"] == "fetch_evidence_receipt")
    checkpoint = SimpleNamespace(checkpoint={"channel_values": {"messages": messages}})
    monkeypatch.setattr("core.trace_recorder.get_sa_checkpointer",
                        lambda *args: SimpleNamespace(get_tuple=lambda config: checkpoint))
    record = _pharmacy_record()
    record["output"]["pharmacy_assessment"] = _minimal_assessment()
    record["review_context_sha256"] = "a" * 64
    record["output"]["pharmacy_citations"] = [{
        "claim_id": "ph_01", "claim": "Synthetic label warning",
        "citation": "Synthetic label", "evidence_level": "Drug label",
        "evidence_handle": receipt_handle(read),
    }]
    monkeypatch.setattr(graph, "current_review", lambda outputs, patient: {"unchanged": True})
    monkeypatch.setattr(graph, "pharmacy_source_context", lambda outputs, patient, **projection: {
        "source_context_sha256": "a" * 64, "source_option_ids": ["option-1"]})
    monkeypatch.setattr(graph, "validate_review", lambda *args: {"status": "clear", "findings": []})
    monkeypatch.setattr(graph, "call_specialist", lambda *args: (_ for _ in ()).throw(
        AssertionError("A mechanically admitted current Output must be reviewed, not regenerated")))
    request = {"agent": PHARMACY_AGENT, "finding_id": "pharmacy_current_findings"}
    ledger = prepare_tasks({"sa_outputs": [record], "workflow_validation": {"findings": []},
                            "sa_revision_requests": [request]}, [record])
    with evidence_context(context):
        result = graph.node_pharmacy_review({
            "patient_input": "synthetic", "sa_outputs": [record],
            "evidence_receipts": [source, read] if read_already_persisted else [source],
            "run_contract_context": context, "sa_revision_tasks": ledger,
            "sa_revision_requests": [request] if stale_request else [],
            "workflow_validation": {"findings": []},
        }, {"configurable": {"thread_id": "synthetic", "trace_run_dir": str(tmp_path)}})
    task = result["sa_revision_tasks"][f"{PHARMACY_AGENT}:binding_ph_01"]
    assert task["status"] == "awaiting_clinical_review"
    assert task["checked_output_id"] == record["output_id"]
    assert task["checked_revision"] == 0
    assert not task["mechanical_failures"]
    assert result["sa_revision_requests"] == []
    assert result["workflow_validation"]["findings"] == []
    assert graph.route_after_workflow_validation({**result, "sa_outputs": [record]}) == "node_submitted_revision_review"
    assert len(result["evidence_receipts"]) == (0 if read_already_persisted else 1)

    resolved_tasks = apply_audit_resolutions(result["sa_revision_tasks"], [{
        "owner": PHARMACY_AGENT, "finding_id": "binding_ph_01", "status": "resolved",
        "rationale": "Synthetic independent exact-output review",
    }])
    with evidence_context(context):
        reused = graph.node_pharmacy_review({
            "patient_input": "synthetic", "sa_outputs": [record, *result["sa_outputs"]],
            "evidence_receipts": [source, read], "run_contract_context": context,
            "sa_revision_tasks": resolved_tasks, "sa_revision_requests": [],
            "workflow_validation": {"findings": []},
        }, {"configurable": {"thread_id": "synthetic", "trace_run_dir": str(tmp_path)}})
    assert reused["sa_revision_tasks"][f"{PHARMACY_AGENT}:binding_ph_01"]["status"] == "resolved"
    assert reused["sa_revision_requests"] == []
    assert reused.get("evidence_receipts", []) == []

def test_current_matrix_gap_still_authorizes_bounded_repair_after_receipt_recovery(monkeypatch, tmp_path):
    import core.v9_orchestrator_graph as graph
    from core.evidence_policy import evidence_context
    store, context = _store()
    source = next(row for row in store.rows() if row["tool_name"] == "pharmacy_label_lookup")
    messages = _read_messages(store, context)
    checkpoint = SimpleNamespace(checkpoint={"channel_values": {"messages": messages}})
    monkeypatch.setattr("core.trace_recorder.get_sa_checkpointer",
                        lambda *args: SimpleNamespace(get_tuple=lambda config: checkpoint))
    record = _pharmacy_record(binding=False)
    record["output"]["pharmacy_assessment"] = {
        "source_context_sha256": "a" * 64, "option_reviews": [],
        "evidence_support_matrix": [],
    }
    monkeypatch.setattr(graph, "current_review", lambda outputs, patient: None)
    submissions = []

    def submit(state, config=None):
        submissions.append(state)
        return {"sa_outputs": [], "evidence_receipts": []}

    monkeypatch.setattr(graph, "call_specialist", submit)
    matrix_finding = {
        "finding_id": "matrix", "owner": PHARMACY_AGENT, "kind": "missing_evidence",
        "location": "pharmacy_assessment.evidence_support_matrix",
        "description": "Current option/component missing",
        "repair_instruction": "Cover every current option/component",
    }
    monkeypatch.setattr(graph, "validate_review", lambda *args: {
        "status": "issues", "findings": [matrix_finding]})
    with evidence_context(context):
        result = graph.node_pharmacy_review({
            "patient_input": "synthetic", "sa_outputs": [record],
            "evidence_receipts": [source], "run_contract_context": context,
            "sa_revision_tasks": {}, "workflow_validation": {"findings": []},
        }, {"configurable": {"thread_id": "synthetic", "trace_run_dir": str(tmp_path)}})
    assert len(submissions) == 1
    matrix = result["sa_revision_tasks"][f"{PHARMACY_AGENT}:matrix"]
    assert [check["kind"] for check in matrix["acceptance_checks"]] == ["matrix_option_coverage"]
    assert result["sa_revision_requests"][0]["agent"] == PHARMACY_AGENT


def test_current_matrix_gap_without_receipt_recovery_still_authorizes_repair(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from core.evidence_policy import evidence_context
    store, context = _store()
    record = _pharmacy_record(binding=False)
    record["output"]["pharmacy_assessment"] = _minimal_assessment()
    monkeypatch.setattr(graph, "current_review", lambda outputs, patient: {"unchanged": True})
    monkeypatch.setattr(graph, "pharmacy_source_context", lambda outputs, patient, **projection: {
        "source_context_sha256": "a" * 64, "source_option_ids": ["option-1"]})
    matrix_finding = {
        "finding_id": "matrix", "owner": PHARMACY_AGENT, "kind": "missing_evidence",
        "location": "pharmacy_assessment.evidence_support_matrix",
        "description": "Current option/component missing",
        "repair_instruction": "Cover every current option/component",
    }
    monkeypatch.setattr(graph, "validate_review", lambda *args: {
        "status": "issues", "findings": [matrix_finding]})
    submissions = []

    def submit(state, config=None):
        submissions.append(state)
        return {"sa_outputs": [], "evidence_receipts": []}

    monkeypatch.setattr(graph, "call_specialist", submit)
    with evidence_context(context):
        result = graph.node_pharmacy_review({
            "patient_input": "synthetic", "sa_outputs": [record],
            "evidence_receipts": [], "run_contract_context": context,
            "sa_revision_tasks": {}, "sa_revision_requests": [],
            "workflow_validation": {"findings": []},
        })
    assert len(submissions) == 1
    assert [task["finding_id"] for task in submissions[0]["revision_tasks"]] == ["matrix"]
    matrix = result["sa_revision_tasks"][f"{PHARMACY_AGENT}:matrix"]
    assert matrix["status"] == "pending"
    assert matrix["baseline_output_id"] == record["output_id"]
    assert result["sa_revision_requests"][0]["agent"] == PHARMACY_AGENT


def test_new_generation_workflow_gap_reopens_only_the_old_generation_verdict():
    import core.v9_orchestrator_graph as graph
    from core.revision_tracking import evaluate_tasks, prepare_tasks
    record = _pharmacy_record(binding=False)
    record.update(output_id=f"synthetic/{PHARMACY_AGENT}/1", source_revision=1)
    record["output"]["pharmacy_assessment"] = _minimal_assessment()
    finding = {
        "finding_id": "matrix", "owner": PHARMACY_AGENT, "kind": "missing_evidence",
        "location": "pharmacy_assessment.evidence_support_matrix",
        "description": "Current option/component missing",
        "repair_instruction": "Cover every current option/component",
    }
    old_review = {"status": "resolved", "rationale": "Reviewed rev0",
                  "checked_output_id": f"synthetic/{PHARMACY_AGENT}/0", "checked_revision": 0}
    state = {
        "patient_input": "synthetic", "sa_outputs": [record],
        "run_contract_context": {"pharmacy_review_v1": True},
        "workflow_validation": {"status": "issues", "findings": [finding]},
        "sa_revision_tasks": {f"{PHARMACY_AGENT}:matrix": {
            "owner": PHARMACY_AGENT, "finding_id": "matrix", "status": "resolved",
            "target_field": "pharmacy_assessment.evidence_support_matrix",
            "checked_output_id": old_review["checked_output_id"], "checked_revision": 0,
            "clinical_review": old_review,
        }},
    }
    request = graph._current_pharmacy_repair_request(state, pending_request=True)
    assert request is not None
    prepared = prepare_tasks({**state, "sa_revision_requests": [request]}, [record])
    task = prepared[f"{PHARMACY_AGENT}:matrix"]
    assert task["status"] == "pending"
    assert task["baseline_output_id"] == record["output_id"]
    assert task["baseline_revision"] == 1
    assert task["superseded_clinical_reviews"] == [old_review]
    repaired = {**record, "output_id": f"synthetic/{PHARMACY_AGENT}/2", "source_revision": 2}
    evaluated = evaluate_tasks(prepared, [repaired])
    assert evaluated[f"{PHARMACY_AGENT}:matrix"]["status"] == "awaiting_clinical_review"
    assert evaluated[f"{PHARMACY_AGENT}:matrix"]["checked_revision"] == 2


def test_new_generation_binding_gap_creates_a_new_exact_review_submission():
    import core.v9_orchestrator_graph as graph
    from core.revision_tracking import evaluate_tasks, prepare_tasks
    record = _pharmacy_record()
    record.update(output_id=f"synthetic/{PHARMACY_AGENT}/1", source_revision=1)
    record["output"]["pharmacy_assessment"] = _minimal_assessment()
    old_review = {"status": "resolved", "rationale": "Reviewed rev0",
                  "checked_output_id": f"synthetic/{PHARMACY_AGENT}/0", "checked_revision": 0}
    state = {
        "patient_input": "synthetic", "sa_outputs": [record],
        "run_contract_context": {"pharmacy_review_v1": True},
        "workflow_validation": {"findings": []},
        "sa_revision_tasks": {f"{PHARMACY_AGENT}:binding_ph_01": {
            "owner": PHARMACY_AGENT, "finding_id": "binding_ph_01", "status": "resolved",
            "target_field": "ph_01", "checked_output_id": old_review["checked_output_id"],
            "checked_revision": 0, "clinical_review": old_review,
        }},
    }
    request = graph._current_pharmacy_repair_request(state, pending_request=True)
    assert request is not None
    prepared = prepare_tasks({**state, "sa_revision_requests": [request]}, [record])
    task = prepared[f"{PHARMACY_AGENT}:binding_ph_01"]
    assert task["status"] == "pending"
    assert task["baseline_output_id"] == record["output_id"]
    assert task["baseline_revision"] == 1
    assert task["superseded_clinical_reviews"] == [old_review]
    repaired = {**record, "output_id": f"synthetic/{PHARMACY_AGENT}/2",
                "source_revision": 2, "binding_findings": [], "output": {
                    **record["output"], "pharmacy_citations": [{
                        "claim_id": "ph_01", "evidence_handle": "executed-read",
                    }]}}
    evaluated = evaluate_tasks(prepared, [repaired])
    assert evaluated[f"{PHARMACY_AGENT}:binding_ph_01"]["status"] == "awaiting_clinical_review"
    assert evaluated[f"{PHARMACY_AGENT}:binding_ph_01"]["checked_revision"] == 2


def test_current_reviewed_workflow_findings_cannot_regenerate_pharmacy():
    from core.v9_orchestrator_graph import _current_pharmacy_repair_request
    record = _pharmacy_record(binding=False)
    key = f"{PHARMACY_AGENT}:wv_replayed"
    state = _state()
    state["sa_outputs"] = [record]
    state["workflow_validation"] = {"findings": [{
        "finding_id": "wv_replayed", "owner": PHARMACY_AGENT,
        "location": "fact_checks.current_medications",
        "description": "Mechanically replayed finding",
        "repair_instruction": "Recheck exact patient quote",
    }]}
    state["sa_revision_tasks"] = {key: {
        "owner": PHARMACY_AGENT, "finding_id": "wv_replayed", "status": "resolved",
        "checked_output_id": record["output_id"], "checked_revision": 0,
        "clinical_review": {"status": "resolved", "checked_output_id": record["output_id"],
                            "checked_revision": 0},
    }}
    assert _current_pharmacy_repair_request(state) is None
    assert _current_pharmacy_repair_request(state, pending_request=True) is None
    state["sa_revision_tasks"][key]["status"] = "unresolved"
    state["sa_revision_tasks"][key]["clinical_review"]["status"] = "unresolved"
    assert _current_pharmacy_repair_request(state) is not None
    state["sa_revision_tasks"][key].update(status="resolved", closure_policy="mechanical_absence")
    state["sa_revision_tasks"][key]["clinical_review"]["status"] = "resolved"
    state["workflow_validation"]["findings"][0]["closure_policy"] = "mechanical_absence"
    assert _current_pharmacy_repair_request(state) is not None
    assert _current_pharmacy_repair_request(state, pending_request=True) is not None


def test_current_binding_findings_require_repair_despite_old_review():
    from core.v9_orchestrator_graph import _current_pharmacy_repair_request
    record = _pharmacy_record()
    key = f"{PHARMACY_AGENT}:binding_ph_01"
    state = _state()
    state["sa_outputs"] = [record]
    state["workflow_validation"] = {"findings": []}
    state["sa_revision_tasks"] = {key: {
        "owner": PHARMACY_AGENT, "finding_id": "binding_ph_01", "status": "resolved",
        "checked_output_id": record["output_id"], "checked_revision": 0,
        "clinical_review": {"status": "resolved", "checked_output_id": record["output_id"],
                            "checked_revision": 0},
    }}
    assert _current_pharmacy_repair_request(state) is not None
    assert _current_pharmacy_repair_request(state, pending_request=True) is not None


def test_legacy_same_output_binding_verdict_reopens_current_mechanical_finding(monkeypatch):
    import core.v9_orchestrator_graph as graph
    record = _pharmacy_record()
    record["output"]["pharmacy_assessment"] = _minimal_assessment()
    output_id = record["output_id"]
    ledger = {f"{PHARMACY_AGENT}:binding_ph_01": {
        "owner": PHARMACY_AGENT, "finding_id": "binding_ph_01", "status": "resolved",
        "target_field": "ph_01", "checked_output_id": output_id,
        "clinical_review": {"status": "resolved", "rationale": "Legacy exact Output review",
                            "checked_output_id": output_id},
    }}
    monkeypatch.setattr(graph, "current_review", lambda outputs, patient: {"unchanged": True})
    monkeypatch.setattr(graph, "pharmacy_source_context", lambda outputs, patient, **projection: {
        "source_context_sha256": "a" * 64, "source_option_ids": ["option-1"]})
    monkeypatch.setattr(graph, "validate_review", lambda *args: {"status": "clear", "findings": []})
    submissions = []

    def submit(state, config=None):
        submissions.append(state)
        return {"sa_outputs": [{**record, "output_id": "synthetic/pharmacy/1",
                                "source_revision": 1, "binding_findings": []}]}

    monkeypatch.setattr(graph, "call_specialist", submit)
    result = graph.node_pharmacy_review({
        "patient_input": "synthetic", "sa_outputs": [record],
        "evidence_receipts": [], "run_contract_context": {"pharmacy_review_v1": True},
        "sa_revision_tasks": ledger, "sa_revision_requests": [],
        "workflow_validation": {"findings": []},
    })
    key = f"{PHARMACY_AGENT}:binding_ph_01"
    assert len(submissions) == 1
    assert submissions[0]["revision_tasks"][0]["current_workflow_finding_present"] is True
    assert result["sa_revision_tasks"][key]["status"] == "unresolved"
    assert result["sa_revision_tasks"][key]["closure_policy"] == "mechanical_absence"
    assert result["sa_revision_requests"][0]["finding_id"] == "pharmacy_current_findings"
    assert result["sa_revision_count"] == 1
    assert result["sa_base_revision_count"] == 1
    assert result["sa_reviewed_revision_count"] == 0


def test_direct_pharmacy_revision_cannot_bypass_exhausted_budget(monkeypatch):
    import core.v9_orchestrator_graph as graph
    record = _pharmacy_record()
    record["output"]["pharmacy_assessment"] = _minimal_assessment()
    key = f"{PHARMACY_AGENT}:binding_ph_01"
    ledger = {key: {
        "owner": PHARMACY_AGENT, "finding_id": "binding_ph_01", "status": "resolved",
        "target_field": "ph_01", "checked_output_id": record["output_id"], "checked_revision": 0,
        "clinical_review": {"status": "resolved", "rationale": "Legacy exact Output review",
                            "checked_output_id": record["output_id"], "checked_revision": 0},
    }}
    monkeypatch.setattr(graph, "current_review", lambda *args: {"unchanged": True})
    monkeypatch.setattr(graph, "pharmacy_source_context", lambda *args, **kwargs: {
        "source_context_sha256": "a" * 64, "source_option_ids": ["option-1"]})
    monkeypatch.setattr(graph, "call_specialist", lambda *args: (_ for _ in ()).throw(
        AssertionError("Exhausted budgets must not purchase a direct pharmacy generation")))
    result = graph.node_pharmacy_review({
        "patient_input": "synthetic", "sa_outputs": [record], "evidence_receipts": [],
        "run_contract_context": {"pharmacy_review_v1": True},
        "sa_revision_tasks": ledger, "sa_revision_requests": [],
        "workflow_validation": {"findings": []},
        "sa_revision_count": 3, "sa_base_revision_count": graph.SA_REVISION_BUDGET,
        "sa_reviewed_revision_count": graph.SA_REVIEWED_REVISION_BUDGET,
        "sa_preflight_revision_count": graph.SA_PREFLIGHT_REVISION_BUDGET,
    })
    assert "sa_outputs" not in result
    assert "sa_revision_count" not in result
    assert result["sa_revision_tasks"][key]["status"] == "unresolved"
    assert result["sa_revision_requests"][0]["finding_id"] == "pharmacy_current_findings"


def test_exhausted_nonlocal_pharmacy_finding_routes_to_arbitration():
    import core.v9_orchestrator_graph as graph
    record = _pharmacy_record(binding=False)
    key = f"{PHARMACY_AGENT}:wv_matrix"
    state = {
        "patient_input": "synthetic", "sa_outputs": [record],
        "run_contract_context": {"pharmacy_review_v1": True},
        "workflow_validation": {"findings": [{
            "owner": PHARMACY_AGENT, "finding_id": "wv_matrix",
            "location": "pharmacy_assessment.evidence_support_matrix",
            "description": "Current option coverage is incomplete",
            "repair_instruction": "Cover every current option",
            "closure_policy": "mechanical_absence",
        }]},
        "sa_revision_tasks": {key: {
            "owner": PHARMACY_AGENT, "finding_id": "wv_matrix", "status": "unresolved",
            "target_field": "pharmacy_assessment.evidence_support_matrix",
            "description": "Current option coverage is incomplete",
            "required_action": "Cover every current option", "acceptance_checks": [],
            "closure_policy": "mechanical_absence",
        }},
        "sa_revision_requests": [], "sa_revision_count": 3,
        "sa_base_revision_count": graph.SA_REVISION_BUDGET,
        "sa_reviewed_revision_count": graph.SA_REVIEWED_REVISION_BUDGET,
        "sa_preflight_revision_count": graph.SA_PREFLIGHT_REVISION_BUDGET,
    }
    assert graph.route_after_workflow_validation(state) == "node_orchestrator_failure_arbitration"


def test_pharmacy_reuse_refreshes_current_ledger_before_review(monkeypatch):
    import core.v9_orchestrator_graph as graph
    contexts = []
    monkeypatch.setattr(graph, "call_specialist", lambda state, config=None:
        contexts.append(state) or {"sa_outputs": []})
    monkeypatch.setattr(graph, "pharmacy_source_context", lambda outputs, patient, **projection: {
        "source_context_sha256": "a" * 64, "source_option_ids": ["option-1"],
    })
    monkeypatch.setattr(graph, "current_review", lambda outputs, patient: {"unchanged": True})
    state = {"patient_input": "synthetic", "sa_outputs": [_pharmacy_record()],
             "evidence_receipts": [], "run_contract_context": {"pharmacy_review_v1": True},
             "sa_revision_tasks": {}, "workflow_validation": {"findings": []}}
    graph.node_pharmacy_review(state)
    assert len(contexts) == 1 and contexts[0]["is_revision"] is True
    assert contexts[0]["review_upstream_outputs"] == state["sa_outputs"]
    assert contexts[0]["review_source_options"] == []


def test_unclosed_pharmacy_task_forces_real_submission_not_context_reuse(monkeypatch):
    import core.v9_orchestrator_graph as graph
    contexts = []

    def capture(state, config=None):
        contexts.append(state)
        return {"sa_outputs": []}

    monkeypatch.setattr(graph, "call_specialist", capture)
    monkeypatch.setattr(graph, "pharmacy_source_context", lambda outputs, patient, **projection: {
        "source_context_sha256": "a" * 64, "source_option_ids": ["option-1"],
    })
    monkeypatch.setattr(graph, "current_review", lambda outputs, patient: {"unchanged": True})
    result = graph.node_pharmacy_review({
        "patient_input": "synthetic", "sa_outputs": [_pharmacy_record(binding=False)],
        "evidence_receipts": [], "run_contract_context": {"pharmacy_review_v1": True},
        "sa_revision_tasks": {"task": {
            "owner": PHARMACY_AGENT, "finding_id": "task", "status": "unresolved",
            "description": "Exact patient quote missing", "required_action": "Use original substring",
        }},
        "workflow_validation": {"findings": []},
    })
    assert len(contexts) == 1
    assert contexts[0]["source_revision"] == 1
    assert result["sa_revision_requests"][0]["agent"] == PHARMACY_AGENT


@pytest.mark.parametrize("defect", ["ph_collision", "negated_see", "drug_hold"])
def test_invalid_current_pharmacy_review_is_never_reused(monkeypatch, defect):
    import core.v9_orchestrator_graph as graph
    from core.evidence_policy import evidence_context
    from skills_sa.oncology_pharmacy_sa.tests.fixtures import records, pharmacy_output
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import source_context, validate_review

    context = _context()
    rows = records()
    p = pharmacy_output(rows)
    p["pharmacy_assessment"]["evidence_support_matrix"] = [{
        "clinical_question": "synthetic", "option_ids": ["o1"], "component_names": [],
        "evidence_ids": [], "support": "not_applicable", "patient_applicability": "synthetic",
        "limitations_and_next_step": "synthetic",
    }]
    receipts = []
    if defect == "ph_collision":
        rows[0]["output"]["oncology_citations"] = [{"claim_id": "ph_missing"}]
        p = pharmacy_output(rows)
        p["pharmacy_assessment"]["evidence_support_matrix"] = [{
            "clinical_question": "synthetic", "option_ids": ["o1"], "component_names": [],
            "evidence_ids": [], "support": "not_applicable", "patient_applicability": "synthetic",
            "limitations_and_next_step": "synthetic",
        }]
        p["pharmacy_assessment"]["eligibility_and_safety"] = [{
            "condition_id": "c1", "option_ids": ["o1"], "parameter": "synthetic",
            "rule_statement": "synthetic", "rule_evidence_ids": ["ph_missing"],
            "patient_fact": {"statement": "unknown", "value": "unknown"},
            "prerequisite_action": "check", "toxicity_adjustment_or_support": "monitor",
        }]
    elif defect == "negated_see":
        rows[0]["output"]["oncology_citations"] = [{"claim_id": "cl_real"}]
        p = pharmacy_output(rows)
        p["pharmacy_assessment"]["evidence_support_matrix"] = [{
            "clinical_question": "synthetic", "option_ids": ["o1"], "component_names": [],
            "evidence_ids": [], "support": "not_applicable", "patient_applicability": "synthetic",
            "limitations_and_next_step": "synthetic",
        }]
        p["pharmacy_assessment"]["eligibility_and_safety"] = [{
            "condition_id": "c1", "option_ids": ["o1"], "parameter": "synthetic",
            "rule_statement": "Do not see cl_real in the submitted evidence.", "rule_evidence_ids": [],
            "patient_fact": {"statement": "unknown", "value": "unknown"},
            "prerequisite_action": "check", "toxicity_adjustment_or_support": "monitor",
        }]
    else:
        row = ReceiptStore(context, "synthetic/pharmacy").record(
            "pharmacy_label_lookup", {"drug_name": "carboplatin"}, json.dumps({
                "status": "success", "retrieval_status": "content_available",
                "identity": {"canonical_name": "carboplatin", "active_ingredients": ["CARBOPLATIN"]}}))
        receipts = [row]
        rows[0]["output"]["systemic_assessment"]["systemic_options"][0].update(
            action="hold", components=[{
                "drug_name": "暂缓系统治疗（o1）", "component_kind": "non_drug_placeholder",
                "route": None, "status": "held",
            }])
        p = pharmacy_output(rows)
        p["pharmacy_assessment"]["evidence_support_matrix"] = [{
            "clinical_question": "synthetic", "option_ids": ["o1"], "component_names": [],
            "evidence_ids": [], "support": "not_applicable", "patient_applicability": "synthetic",
            "limitations_and_next_step": "synthetic",
        }]
        p["pharmacy_assessment"]["evidence_obligations"] = [{
            "obligation_id": "e", "option_ids": ["o1"], "drug_or_regimen": "pemetrexed",
            "purpose": "monitoring", "status": "fulfilled", "receipt_ids": [row["receipt_id"]],
            "explanation": "specific drug must not use non-drug exemption",
        }]
    rows[-1]["output"] = p
    rows[-1]["review_context_sha256"] = source_context(rows)["source_context_sha256"]
    validation = validate_review("", rows, receipts, context)
    assert validation["status"] == "issues"
    calls = []
    monkeypatch.setattr(graph, "call_specialist", lambda state, config=None:
        calls.append(state) or {"sa_outputs": []})
    with evidence_context(context):
        result = graph.node_pharmacy_review({
            "patient_input": "", "sa_outputs": rows, "evidence_receipts": receipts,
            "run_contract_context": context, "sa_revision_tasks": {},
            "workflow_validation": validation, "sa_revision_requests": [],
            "sa_revision_count": 0,
        })
    assert len(calls) == 1
    assert not any("current review reused" in str(message.content)
                   for message in result.get("messages", []))


@pytest.mark.parametrize("mutation", ["missing", "duplicate"])
def test_invalid_upstream_option_routes_to_primary_without_pharmacy_regeneration(monkeypatch, mutation):
    import core.v9_orchestrator_graph as graph
    from core.evidence_policy import evidence_context
    from skills_sa.oncology_pharmacy_sa.tests.fixtures import records, pharmacy_output
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import source_context

    context = _context()
    rows = records()
    options = rows[0]["output"]["systemic_assessment"]["systemic_options"]
    if mutation == "missing":
        del options[0]["option_id"]
    else:
        options.append(dict(options[0]))
    p = pharmacy_output(rows)
    p["pharmacy_assessment"]["evidence_support_matrix"] = [{
        "clinical_question": "synthetic", "option_ids": ["o1"], "component_names": [],
        "evidence_ids": [], "support": "not_applicable", "patient_applicability": "synthetic",
        "limitations_and_next_step": "synthetic",
    }]
    if mutation == "duplicate":
        p["pharmacy_assessment"]["option_reviews"] = p["pharmacy_assessment"]["option_reviews"][:1]
    p["pharmacy_assessment"]["eligibility_and_safety"] = [{
        "condition_id": "missing_support", "option_ids": [], "parameter": "synthetic",
        "rule_statement": "This rule deliberately has no linked evidence.", "rule_evidence_ids": [],
        "patient_fact": {"statement": "unknown", "value": "unknown"},
        "prerequisite_action": "Repair evidence linkage", "toxicity_adjustment_or_support": "monitor",
    }]
    rows[-1]["output"] = p
    rows[-1]["review_context_sha256"] = source_context(rows)["source_context_sha256"]
    monkeypatch.setattr(graph, "call_specialist", lambda *args, **kwargs:
        pytest.fail("invalid primary option identity must not trigger pharmacy regeneration"))
    state = {
        "patient_input": "", "sa_outputs": rows, "evidence_receipts": [],
        "run_contract_context": context, "sa_revision_tasks": {},
        "workflow_validation": {"status": "clear", "findings": []},
        "sa_revision_requests": [], "sa_revision_count": 0,
    }
    with evidence_context(context):
        result = graph.node_pharmacy_review(state)
        assert result["sa_revision_requests"][0]["agent"] == "primary-oncology-specialist"
        assert any(task["owner"] == "primary-oncology-specialist"
                   for task in result["sa_revision_tasks"].values())
        workflow = graph.node_workflow_validation({**state, **result})
    assert any(request["agent"] == "primary-oncology-specialist"
               for request in workflow["sa_revision_requests"])
    assert any(request["agent"] == PHARMACY_AGENT
               for request in workflow["sa_revision_requests"])
    tasks = prepare_tasks({**state, **result, **workflow}, rows)
    assert any(task["owner"] == "primary-oncology-specialist"
               and task["status"] in {"pending", "unresolved"}
               for task in tasks.values())

    class EmptyReview:
        def with_structured_output(self, schema):
            assert schema is graph.SAEvidenceReviewDecision
            return self

        def invoke(self, messages):
            return graph.SAEvidenceReviewDecision(
                rationale="No additional clinical revision is needed.", revision_requests=[])

    monkeypatch.setattr(graph, "get_brain_client_langchain", lambda: EmptyReview())
    preflight = graph.node_orchestrator_sa_preflight_review({
        **state, **result, **workflow, "sa_revision_tasks": tasks})
    requests = preflight["sa_revision_requests"]
    assert len(requests) == 1
    assert requests[0]["agent"] == "primary-oncology-specialist"
    assert requests[0]["severity"] == "hard"
    routed = {**state, **result, **workflow, **preflight}
    assert graph.route_after_orchestrator_sa_preflight_review(routed) == "node_prepare_sa_revisions"
    routed.update(graph.node_prepare_sa_revisions(routed))
    sends = graph.dispatch_sa_revisions(routed)
    assert len(sends) == 1
    assert sends[0].arg["agent_name"] == "primary-oncology-specialist"
    assert "review_context_sha256" not in sends[0].arg


def test_pharmacy_revision_waits_for_same_batch_upstream_revision():
    import core.v9_orchestrator_graph as graph
    from skills_sa.oncology_pharmacy_sa.tests.fixtures import records

    pharmacy_request = {
        "agent": PHARMACY_AGENT, "finding_id": "wv_ph_identity",
        "reason": "Repair pharmacy after the new source context arrives",
        "instruction": "Review the current upstream generation", "severity": "clinical_audit",
        "target_field": "pharmacy_assessment", "acceptance_checks": [],
    }
    primary_request = {
        "agent": "primary-oncology-specialist", "finding_id": "source_identity",
        "reason": "Repair source identity first", "instruction": "Submit the corrected source Output",
        "severity": "hard", "target_field": "systemic_assessment", "acceptance_checks": [],
    }
    state = {
        "patient_input": "synthetic", "run_contract_context": _context(),
        "sa_outputs": records(), "sa_revision_tasks": {},
        "sa_revision_requests": [primary_request, pharmacy_request],
        "workflow_validation": {"findings": []}, "sa_revision_count": 0,
    }
    state.update(graph.node_prepare_sa_revisions(state))
    sends = graph.dispatch_sa_revisions(state)
    assert [send.arg["agent_name"] for send in sends] == ["primary-oncology-specialist"]
    remainder = graph._resumable_sa_revision_requests(state)
    assert pharmacy_request in remainder
    revision_count = state["sa_revision_count"]
    resumed = graph.node_prepare_sa_revisions(state)
    assert resumed.get("sa_revision_count", revision_count) == revision_count
    assert pharmacy_request in resumed["sa_revision_requests"]


def test_preflight_empty_model_response_cannot_erase_an_incoming_hard_request(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from skills_sa.oncology_pharmacy_sa.tests.fixtures import records

    class EmptyReview:
        def with_structured_output(self, schema):
            return self

        def invoke(self, messages):
            return graph.SAEvidenceReviewDecision(
                rationale="Scanner findings need no clinical revision.", revision_requests=[])

    monkeypatch.setattr(graph, "get_brain_client_langchain", lambda: EmptyReview())
    hard = {"agent": "primary-oncology-specialist", "finding_id": "confirmed_structure",
            "reason": "Executor-confirmed structure defect", "instruction": "Repair the field",
            "severity": "hard"}
    result = graph.node_orchestrator_sa_preflight_review({
        "patient_input": "synthetic", "run_contract_context": _context(),
        "sa_outputs": records(), "sa_revision_requests": [hard],
        "sa_revision_tasks": {}, "workflow_validation": {"findings": []},
        "sa_revision_count": 0,
    })
    assert result["sa_revision_requests"] == [hard]
    assert graph.route_after_orchestrator_sa_preflight_review({
        "sa_revision_requests": result["sa_revision_requests"], "sa_revision_count": 0,
        "sa_revision_tasks": {}, "sa_outputs": [],
    }) == "node_prepare_sa_revisions"


def test_preflight_hard_requests_win_identity_collisions_but_allow_new_clinical_requests():
    import core.v9_orchestrator_graph as graph

    hard = {"agent": "primary-oncology-specialist", "finding_id": "option_identity",
            "reason": "confirmed malformed option", "severity": "hard"}
    merged = graph._merge_preflight_revision_requests(
        {"sa_revision_requests": [hard, dict(hard)]},
        [{**hard, "reason": "model override", "severity": "orchestrator_review"},
         {"agent": "imaging-specialist", "finding_id": "clinical_gap",
          "reason": "additional supported repair", "severity": "orchestrator_review"}])
    assert merged == [hard, {
        "agent": "imaging-specialist", "finding_id": "clinical_gap",
        "reason": "additional supported repair", "severity": "orchestrator_review"}]

    anonymous = [{"agent": "primary-oncology-specialist", "reason": reason,
                  "instruction": instruction, "severity": "orchestrator_review"}
                 for reason, instruction in (("REASON_A", "ACTION_A"), ("REASON_B", "ACTION_B"))]
    merged = graph._merge_preflight_revision_requests({"sa_revision_requests": []}, anonymous)
    assert [request["reason"] for request in merged] == ["REASON_A", "REASON_B"]
    tasks = prepare_tasks({"sa_revision_requests": merged}, [])
    assert len(tasks) == 2
    assert {task["description"] for task in tasks.values()} == {"REASON_A", "REASON_B"}


@pytest.mark.parametrize("upstream_verdict", ["resolved", "unresolved"])
def test_deferred_pharmacy_authorization_survives_real_aggregate_join(upstream_verdict):
    import core.v9_orchestrator_graph as graph
    from skills_sa.oncology_pharmacy_sa.tests.fixtures import records
    pharmacy_request = {
        "agent": PHARMACY_AGENT, "finding_id": "wv_ph_identity",
        "reason": "Repair pharmacy after the new source context arrives",
        "instruction": "Review the current upstream generation", "severity": "clinical_audit",
        "target_field": "pharmacy_assessment", "acceptance_checks": [],
    }
    primary_request = {
        "agent": "primary-oncology-specialist", "finding_id": "source_identity",
        "reason": "Repair source identity first", "instruction": "Submit the corrected source Output",
        "severity": "hard", "target_field": "systemic_assessment", "acceptance_checks": [],
    }
    state = {
        "patient_input": "synthetic", "run_contract_context": _context(),
        "sa_outputs": records(), "sa_revision_tasks": {},
        "sa_revision_requests": [primary_request, pharmacy_request],
        "workflow_validation": {"findings": []}, "sa_revision_count": 1,
        "sa_base_revision_count": 1,
    }
    state.update(graph.node_prepare_sa_revisions(state))
    sends = graph.dispatch_sa_revisions(state)
    assert [send.arg["agent_name"] for send in sends] == ["primary-oncology-specialist"]
    revision_count = state["sa_revision_count"]
    primary = next(row for row in graph._latest_sa_outputs(state["sa_outputs"])
                   if row["agent"] == "primary-oncology-specialist")
    primary_revision = sends[0].arg["source_revision"]
    state["sa_outputs"] = [*state["sa_outputs"], {
        **primary, "source_revision": primary_revision,
        "output_id": primary["output_id"].rsplit("/", 1)[0] + "/" + str(primary_revision),
    }]
    state.update(graph.aggregate_sa_revisions(state))
    assert state["sa_revision_dispatch"] is not None
    state.update(graph.node_sa_completion_gate(state))
    assert graph._resumable_sa_revision_requests(state) == [pharmacy_request]
    from core.revision_tracking import apply_audit_resolutions
    state["sa_revision_tasks"] = apply_audit_resolutions(
        state["sa_revision_tasks"], [{
            "owner": task["owner"], "finding_id": task["finding_id"],
            "status": upstream_verdict, "rationale": "Exact upstream generation reviewed",
        } for task in state["sa_revision_tasks"].values()
        if isinstance(task, dict) and task.get("status") == "awaiting_clinical_review"])
    state["sa_revision_tasks"]["oncology-pharmacy-specialist:binding_ph_1"] = {
        "owner": PHARMACY_AGENT, "finding_id": "binding_ph_1", "target_field": "ph_1",
        "status": "unresolved", "attempts": 0, "baseline_revision": 0,
        "acceptance_checks": [], "description": "Independent local evidence repair",
        "required_action": "Repair the exact evidence identity",
    }
    state["audit_result"] = {"submitted_revision_review": {"status": "complete"}}
    if upstream_verdict == "unresolved":
        assert graph.route_after_submitted_revision_review(state) == "node_prepare_quality_repair"
        state.update(graph.node_prepare_quality_repair(state))
        state.update(graph.node_prepare_sa_revisions(state))
        assert state["sa_revision_count"] == revision_count + 1
        assert pharmacy_request in graph._resumable_sa_revision_requests(state)
        repaired_sends = graph.dispatch_sa_revisions(state)
        assert [send.arg["agent_name"] for send in repaired_sends] == ["primary-oncology-specialist"]
        primary = next(row for row in graph._latest_sa_outputs(state["sa_outputs"])
                       if row["agent"] == "primary-oncology-specialist")
        second_revision = repaired_sends[0].arg["source_revision"]
        state["sa_outputs"] = [*state["sa_outputs"], {
            **primary, "source_revision": second_revision,
            "output_id": primary["output_id"].rsplit("/", 1)[0] + "/" + str(second_revision),
        }]
        state.update(graph.aggregate_sa_revisions(state))
        state.update(graph.node_sa_completion_gate(state))
        state["sa_revision_tasks"] = apply_audit_resolutions(
            state["sa_revision_tasks"], [{
                "owner": task["owner"], "finding_id": task["finding_id"],
                "status": "resolved", "rationale": "Corrected upstream generation reviewed",
            } for task in state["sa_revision_tasks"].values()
            if isinstance(task, dict) and task.get("status") == "awaiting_clinical_review"])
        assert graph.route_after_submitted_revision_review(state) == "node_prepare_sa_revisions"
        state.update(graph.node_prepare_sa_revisions(state))
        assert state["sa_revision_count"] == revision_count + 1
        assert state["sa_revision_requests"] == [pharmacy_request]
        resumed_sends = graph.dispatch_sa_revisions(state)
        assert [send.arg["agent_name"] for send in resumed_sends] == [PHARMACY_AGENT]
        return
    assert graph.route_after_submitted_revision_review(state) == "node_prepare_sa_revisions"
    state.update(graph.node_prepare_sa_revisions(state))
    assert state["sa_revision_count"] == revision_count
    assert state["sa_revision_requests"] == [pharmacy_request]
    resumed_sends = graph.dispatch_sa_revisions(state)
    assert [send.arg["agent_name"] for send in resumed_sends] == [PHARMACY_AGENT]


def test_local_patch_output_does_not_consume_deferred_full_pharmacy_revision():
    import core.v9_orchestrator_graph as graph
    from skills_sa.oncology_pharmacy_sa.tests.fixtures import records
    request = {"agent": PHARMACY_AGENT, "finding_id": "wv_ph_identity",
               "reason": "Refresh pharmacy against the reviewed upstream Output",
               "instruction": "Submit a full current pharmacy revision"}
    pharmacy = next(row for row in graph._latest_sa_outputs(records())
                    if row["agent"] == PHARMACY_AGENT)
    local_output_id = pharmacy["output_id"].rsplit("/", 1)[0] + "/1"
    local = {**pharmacy, "source_revision": 1, "output_id": local_output_id,
             "local_evidence_patch": {"finding_id": "binding_ph_1", "kind": "evidence_handle"}}
    state = {
        "patient_input": "synthetic", "run_contract_context": _context(),
        "sa_outputs": [local], "sa_revision_count": 2, "sa_base_revision_count": 2,
        "sa_reviewed_revision_count": 0, "sa_preflight_revision_count": 0,
        "sa_revision_dispatch": {
            "authorized": True, "revision_count": 2, "base_revision_count": 2,
            "reviewed_revision_count": 0, "preflight_revision_count": 0,
            "request_sha256": graph._sa_revision_requests_digest([request]),
            "requests": [request],
        },
        "sa_revision_tasks": {"oncology-pharmacy-specialist:wv_ph_identity": {
            "owner": PHARMACY_AGENT, "finding_id": "wv_ph_identity",
            "status": "awaiting_clinical_review", "baseline_revision": 0,
            "checked_revision": 1, "checked_output_id": local_output_id,
        }},
    }
    assert graph._resumable_sa_revision_requests(state) == [request]

    from core.revision_tracking import apply_audit_resolutions
    state["sa_revision_tasks"] = apply_audit_resolutions(
        state["sa_revision_tasks"], [{
            "owner": PHARMACY_AGENT, "finding_id": "wv_ph_identity",
            "status": "resolved", "rationale": "The local evidence patch is sufficient for this finding",
        }])
    assert state["sa_revision_tasks"][
        "oncology-pharmacy-specialist:wv_ph_identity"]["status"] == "resolved"
    assert graph._resumable_sa_revision_requests(state) == [request]
    state.update(graph.aggregate_sa_revisions(state))
    assert state["sa_revision_dispatch"]["requests"] == [request]
    state["audit_result"] = {"submitted_revision_review": {"status": "complete"}}
    assert graph.route_after_submitted_revision_review(state) == "node_prepare_sa_revisions"
    state.update(graph.node_prepare_sa_revisions(state))
    assert state["sa_revision_requests"] == [request]
    sends = graph.dispatch_sa_revisions(state)
    assert [send.arg["agent_name"] for send in sends] == [PHARMACY_AGENT]
    assert [task["status"] for task in sends[0].arg["revision_tasks"]] == ["pending"]
    assert "Submit a full current pharmacy revision" in sends[0].arg["revision_reason"]

    full_revision = sends[0].arg["source_revision"]
    full = {**local, "source_revision": full_revision,
            "output_id": local_output_id.rsplit("/", 1)[0] + "/" + str(full_revision)}
    full.pop("local_evidence_patch", None)
    state["sa_outputs"] = [*state["sa_outputs"], full]
    state.update(graph.aggregate_sa_revisions(state))
    state.update(graph.node_sa_completion_gate(state))
    assert graph._resumable_sa_revision_requests(state) == []
    task = state["sa_revision_tasks"]["oncology-pharmacy-specialist:wv_ph_identity"]
    assert task["status"] == "awaiting_clinical_review"
    assert task["checked_output_id"] == full["output_id"]
    assert task["checked_revision"] == full_revision
    assert task["baseline_output_id"] == local_output_id
    assert task["superseded_clinical_reviews"][-1]["checked_output_id"] == local_output_id
    from core.revision_review import submitted_tasks
    assert [row["finding_id"] for row in submitted_tasks(state)] == ["wv_ph_identity"]


@pytest.mark.parametrize("rejected_request_location", ["current", "old_marker"])
@pytest.mark.parametrize("pharmacy_remainder_live", [True, False])
def test_second_negative_arbitration_cannot_release_deferred_pharmacy(
        rejected_request_location, pharmacy_remainder_live):
    import core.v9_orchestrator_graph as graph
    from skills_sa.oncology_pharmacy_sa.tests.fixtures import records

    pharmacy_request = {
        "agent": PHARMACY_AGENT, "finding_id": "wv_ph_identity",
        "reason": "Repair pharmacy after the new source context arrives",
        "instruction": "Review the current upstream generation", "severity": "clinical_audit",
        "target_field": "pharmacy_assessment", "acceptance_checks": [],
    }
    primary_request = {
        "agent": "primary-oncology-specialist", "finding_id": "source_identity",
        "reason": "Repair source identity first", "instruction": "Submit the corrected source Output",
        "severity": "clinical_audit", "target_field": "systemic_assessment", "acceptance_checks": [],
    }
    latest = graph._latest_sa_outputs(records())
    primary = next(row for row in latest if row["agent"] == "primary-oncology-specialist")
    state = {
        "patient_input": "synthetic", "run_contract_context": _context(),
        "sa_outputs": records(),
        "sa_revision_requests": ([primary_request]
                                 if rejected_request_location == "current" else []),
        "sa_revision_tasks": {
            "primary-oncology-specialist:source_identity": {
                "owner": "primary-oncology-specialist", "finding_id": "source_identity",
                "status": "unresolved", "baseline_revision": primary["source_revision"] - 1,
                "checked_revision": primary["source_revision"],
                "checked_output_id": primary["output_id"],
                "clinical_review": {"status": "unresolved", "rationale": "Second negative review"},
                "description": primary_request["reason"],
                "required_action": primary_request["instruction"],
                "target_field": primary_request["target_field"], "acceptance_checks": [],
            },
            "oncology-pharmacy-specialist:wv_ph_identity": {
                "owner": PHARMACY_AGENT, "finding_id": "wv_ph_identity",
                "status": "pending", "baseline_revision": 0,
                "description": pharmacy_request["reason"],
                "required_action": pharmacy_request["instruction"],
                "target_field": pharmacy_request["target_field"], "acceptance_checks": [],
            },
            "oncology-pharmacy-specialist:binding_ph_1": {
                "owner": PHARMACY_AGENT, "finding_id": "binding_ph_1", "target_field": "ph_1",
                "status": "unresolved", "attempts": 0, "baseline_revision": 0,
                "acceptance_checks": [], "description": "Independent local evidence repair",
                "required_action": "Repair the exact evidence identity",
            },
        },
        "sa_revision_count": 3, "sa_base_revision_count": 2,
        "sa_reviewed_revision_count": 1, "sa_preflight_revision_count": 0,
        "sa_schema_recovery_count": 1,
        "sa_revision_dispatch": {
            "authorized": True, "revision_count": 3, "base_revision_count": 2,
            "reviewed_revision_count": 1, "preflight_revision_count": 0,
            "requests": ([primary_request, pharmacy_request]
                         if rejected_request_location == "old_marker" else [pharmacy_request]),
        },
        "failure_arbitration_decision": {
            "action": "revise_sa", "failure_stage": "clinical_source_repair",
        },
    }
    state["sa_revision_dispatch"]["request_sha256"] = graph._sa_revision_requests_digest(
        state["sa_revision_dispatch"]["requests"])
    if not pharmacy_remainder_live:
        pharmacy = next(row for row in latest if row["agent"] == PHARMACY_AGENT)
        pharmacy_key = f"{PHARMACY_AGENT}:wv_ph_identity"
        state["sa_revision_tasks"][pharmacy_key] = {
            **state["sa_revision_tasks"][pharmacy_key],
            "status": "resolved", "checked_output_id": pharmacy["output_id"],
            "checked_revision": pharmacy["source_revision"],
        }
    assert graph._has_rejected_upstream_revision(state)
    assert not graph._sa_revision_budget_allows(state)
    assert graph._resumable_sa_revision_requests(state) == (
        [pharmacy_request] if pharmacy_remainder_live else [])
    if rejected_request_location == "current":
        assert graph.route_after_failure_arbitration(state) == "node_prepare_sa_revisions"

    prepared = graph.node_prepare_sa_revisions(state)
    assert prepared["sa_revision_requests"] == []
    assert prepared["sa_revision_dispatch"]["requests"] == state["sa_revision_dispatch"]["requests"]
    assert prepared.get("sa_revision_count", state["sa_revision_count"]) == 3
    assert prepared.get("sa_reviewed_revision_count", 1) == 1
    assert graph.dispatch_sa_revisions({**state, **prepared}) == "node_local_pharmacy_evidence_patch"

    recovered = graph.node_prepare_sa_revisions({
        **state, **prepared,
        "pharmacy_execution_recovery": {"extra_revision_budget": 1},
    })
    assert [row["finding_id"] for row in recovered["sa_revision_requests"]] == (
        ["source_identity", "wv_ph_identity"] if pharmacy_remainder_live
        else ["source_identity"])
    sends = graph.dispatch_sa_revisions({**state, **prepared, **recovered})
    assert [send.arg["agent_name"] for send in sends] == ["primary-oncology-specialist"]


@pytest.mark.parametrize("mode", ["stable_v1", "legacy"])
def test_partial_upstream_authorization_keeps_unauthorized_request_blocking_pharmacy(mode):
    import core.v9_orchestrator_graph as graph
    from core.revision_tracking import apply_audit_resolutions
    from skills_sa.oncology_pharmacy_sa.tests.fixtures import records

    pharmacy_request = {
        "agent": PHARMACY_AGENT, "finding_id": "wv_ph_identity",
        "reason": "Repair pharmacy after upstream", "instruction": "Review current upstream",
        "severity": "clinical_audit", "target_field": "pharmacy_assessment",
        "acceptance_checks": [],
    }
    primary_request = {
        "agent": "primary-oncology-specialist", "finding_id": "source_identity",
        "reason": "Repair rejected source", "instruction": "Submit corrected source",
        "severity": "clinical_audit", "target_field": "systemic_assessment",
        "acceptance_checks": [],
    }
    imaging_request = {
        "agent": "imaging-specialist", "finding_id": "image_identity",
        "reason": "Repair imaging", "instruction": "Submit corrected imaging",
        "severity": "hard", "target_field": "imaging_assessment", "acceptance_checks": [],
    }
    latest = graph._latest_sa_outputs(records())
    primary = next(row for row in latest if row["agent"] == "primary-oncology-specialist")
    state = {
        "patient_input": "synthetic",
        "run_contract_context": {**_context(), "pharmacy_execution_mode": mode},
        "sa_outputs": records(),
        "sa_revision_requests": [primary_request, imaging_request],
        "sa_revision_tasks": {
            "primary-oncology-specialist:source_identity": {
                "owner": "primary-oncology-specialist", "finding_id": "source_identity",
                "status": "unresolved", "baseline_revision": primary["source_revision"] - 1,
                "checked_revision": primary["source_revision"],
                "checked_output_id": primary["output_id"],
                "clinical_review": {"status": "unresolved", "rationale": "Rejected source"},
                "description": primary_request["reason"],
                "required_action": primary_request["instruction"],
                "target_field": primary_request["target_field"], "acceptance_checks": [],
            },
            "imaging-specialist:image_identity": {
                "owner": "imaging-specialist", "finding_id": "image_identity",
                "status": "pending", "baseline_revision": 0,
                "description": imaging_request["reason"],
                "required_action": imaging_request["instruction"],
                "target_field": imaging_request["target_field"], "acceptance_checks": [],
            },
            f"{PHARMACY_AGENT}:wv_ph_identity": {
                "owner": PHARMACY_AGENT, "finding_id": "wv_ph_identity",
                "status": "pending", "baseline_revision": 0,
                "description": pharmacy_request["reason"],
                "required_action": pharmacy_request["instruction"],
                "target_field": pharmacy_request["target_field"], "acceptance_checks": [],
            },
            f"{PHARMACY_AGENT}:binding_ph_1": {
                "owner": PHARMACY_AGENT, "finding_id": "binding_ph_1", "target_field": "ph_1",
                "status": "unresolved", "attempts": 0, "baseline_revision": 0,
                "acceptance_checks": [], "description": "Independent local evidence repair",
                "required_action": "Repair the exact evidence identity",
            },
        },
        "workflow_validation": {"status": "clear", "findings": []},
        "sa_revision_count": 3, "sa_base_revision_count": 2,
        "sa_reviewed_revision_count": 0, "sa_preflight_revision_count": 0,
        "sa_schema_recovery_count": 1,
        "sa_revision_dispatch": {
            "authorized": True, "revision_count": 3, "base_revision_count": 2,
            "reviewed_revision_count": 0, "preflight_revision_count": 0,
            "requests": [pharmacy_request],
            "request_sha256": graph._sa_revision_requests_digest([pharmacy_request]),
        },
        "audit_result": {"submitted_revision_review": {"status": "complete"}},
    }

    prepared = graph.node_prepare_sa_revisions(state)
    assert [row["finding_id"] for row in prepared["sa_revision_requests"]] == [
        "source_identity", "wv_ph_identity"]
    assert [row["finding_id"] for row in
            prepared["sa_revision_dispatch"]["blocked_upstream_requests"]] == [
                "image_identity"]
    state.update(prepared)
    sends = graph.dispatch_sa_revisions(state)
    assert [send.arg["agent_name"] for send in sends] == ["primary-oncology-specialist"]

    primary_revision = sends[0].arg["source_revision"]
    revised_primary = {
        **primary, "source_revision": primary_revision,
        "output_id": primary["output_id"].rsplit("/", 1)[0] + "/" + str(primary_revision),
    }
    state["sa_outputs"] = [*state["sa_outputs"], revised_primary]
    state.update(graph.aggregate_sa_revisions(state))
    primary_key = "primary-oncology-specialist:source_identity"
    state["sa_revision_tasks"][primary_key] = {
        **state["sa_revision_tasks"][primary_key],
        "status": "awaiting_clinical_review",
        "checked_output_id": revised_primary["output_id"],
        "checked_revision": primary_revision,
        "current_workflow_finding_present": False,
    }
    state["sa_revision_tasks"] = apply_audit_resolutions(
        state["sa_revision_tasks"], [{
            "owner": "primary-oncology-specialist", "finding_id": "source_identity",
            "status": "resolved", "rationale": "Exact corrected Output reviewed",
        }])

    still_blocked = graph.node_prepare_sa_revisions(state)
    assert still_blocked["sa_revision_requests"] == []
    assert [row["finding_id"] for row in
            still_blocked["sa_revision_dispatch"]["blocked_upstream_requests"]] == [
                "image_identity"]
    expected_route = (graph.END if mode == "stable_v1"
                      else "node_local_pharmacy_evidence_patch")
    assert graph.dispatch_sa_revisions({**state, **still_blocked}) == expected_route

    recovered = graph.node_prepare_sa_revisions({
        **state, **still_blocked,
        "pharmacy_execution_recovery": {"extra_revision_budget": 1},
    })
    assert [row["finding_id"] for row in recovered["sa_revision_requests"]] == [
        "image_identity", "wv_ph_identity"]
    recovered_sends = graph.dispatch_sa_revisions({**state, **still_blocked, **recovered})
    assert [send.arg["agent_name"] for send in recovered_sends] == ["imaging-specialist"]


@pytest.mark.parametrize("mode", ["stable_v1", "legacy"])
def test_same_owner_partial_authorization_blocks_whole_generation(mode):
    import core.v9_orchestrator_graph as graph
    from skills_sa.oncology_pharmacy_sa.tests.fixtures import records

    pharmacy_request = {
        "agent": PHARMACY_AGENT, "finding_id": "wv_ph_identity",
        "reason": "Repair pharmacy after upstream", "instruction": "Review current upstream",
        "severity": "clinical_audit", "target_field": "pharmacy_assessment",
        "acceptance_checks": [],
    }
    reviewed_request = {
        "agent": "primary-oncology-specialist", "finding_id": "reviewed_source",
        "reason": "Repair rejected source", "instruction": "Submit corrected source",
        "severity": "clinical_audit", "target_field": "systemic_assessment",
        "acceptance_checks": [],
    }
    pending_request = {
        "agent": "primary-oncology-specialist", "finding_id": "ordinary_pending",
        "reason": "Repair ordinary source", "instruction": "Submit ordinary correction",
        "severity": "hard", "target_field": "source_fact", "acceptance_checks": [],
    }
    primary = next(row for row in graph._latest_sa_outputs(records())
                   if row["agent"] == "primary-oncology-specialist")
    state = {
        "patient_input": "synthetic",
        "run_contract_context": {**_context(), "pharmacy_execution_mode": mode},
        "sa_outputs": records(),
        "sa_revision_requests": [reviewed_request, pending_request],
        "sa_revision_tasks": {
            "primary-oncology-specialist:reviewed_source": {
                "owner": "primary-oncology-specialist", "finding_id": "reviewed_source",
                "status": "unresolved", "baseline_revision": primary["source_revision"] - 1,
                "checked_revision": primary["source_revision"],
                "checked_output_id": primary["output_id"],
                "clinical_review": {"status": "unresolved", "rationale": "Rejected source"},
                "description": reviewed_request["reason"],
                "required_action": reviewed_request["instruction"],
                "target_field": reviewed_request["target_field"], "acceptance_checks": [],
            },
            "primary-oncology-specialist:ordinary_pending": {
                "owner": "primary-oncology-specialist", "finding_id": "ordinary_pending",
                "status": "pending", "baseline_revision": 0,
                "description": pending_request["reason"],
                "required_action": pending_request["instruction"],
                "target_field": pending_request["target_field"], "acceptance_checks": [],
            },
            f"{PHARMACY_AGENT}:wv_ph_identity": {
                "owner": PHARMACY_AGENT, "finding_id": "wv_ph_identity",
                "status": "pending", "baseline_revision": 0,
                "description": pharmacy_request["reason"],
                "required_action": pharmacy_request["instruction"],
                "target_field": pharmacy_request["target_field"], "acceptance_checks": [],
            },
        },
        "workflow_validation": {"status": "clear", "findings": []},
        "sa_revision_count": 3, "sa_base_revision_count": 2,
        "sa_reviewed_revision_count": 0, "sa_preflight_revision_count": 0,
        "sa_schema_recovery_count": 1,
        "sa_revision_dispatch": {
            "authorized": True, "revision_count": 3, "base_revision_count": 2,
            "reviewed_revision_count": 0, "preflight_revision_count": 0,
            "requests": [pharmacy_request],
            "request_sha256": graph._sa_revision_requests_digest([pharmacy_request]),
        },
        "audit_result": {"submitted_revision_review": {"status": "complete"}},
    }

    blocked = graph.node_prepare_sa_revisions(state)
    assert blocked["sa_revision_requests"] == []
    assert {row["finding_id"] for row in
            blocked["sa_revision_dispatch"]["blocked_upstream_requests"]} == {
                "reviewed_source", "ordinary_pending"}
    assert blocked.get("sa_revision_count", 3) == 3
    assert blocked.get("sa_reviewed_revision_count", 0) == 0
    assert graph.dispatch_sa_revisions({**state, **blocked}) == graph.END

    recovered = graph.node_prepare_sa_revisions({
        **state, **blocked,
        "pharmacy_execution_recovery": {"extra_revision_budget": 1},
    })
    assert [row["finding_id"] for row in recovered["sa_revision_requests"]] == [
        "reviewed_source", "ordinary_pending", "wv_ph_identity"]
    sends = graph.dispatch_sa_revisions({**state, **blocked, **recovered})
    assert [send.arg["agent_name"] for send in sends] == ["primary-oncology-specialist"]
    assert {task["finding_id"] for task in sends[0].arg["revision_tasks"]} == {
        "reviewed_source", "ordinary_pending"}


@pytest.mark.parametrize("marker_kind", ["missing", "none"])
def test_ledger_only_rejected_recovers_without_dispatch_marker(marker_kind):
    import core.v9_orchestrator_graph as graph
    from skills_sa.oncology_pharmacy_sa.tests.fixtures import records

    primary = next(row for row in graph._latest_sa_outputs(records())
                   if row["agent"] == "primary-oncology-specialist")
    state = {
        "patient_input": "synthetic", "run_contract_context": _context(),
        "sa_outputs": records(), "sa_revision_requests": [],
        "sa_revision_tasks": {
            "primary-oncology-specialist:ledger_only": {
                "owner": "primary-oncology-specialist", "finding_id": "ledger_only",
                "status": "unresolved", "baseline_revision": primary["source_revision"] - 1,
                "checked_revision": primary["source_revision"],
                "checked_output_id": primary["output_id"],
                "clinical_review": {"status": "unresolved", "rationale": "Rejected source"},
                "description": "Ledger-only rejected request",
                "required_action": "Rebuild and repair the rejected source",
                "target_field": "systemic_assessment", "acceptance_checks": [],
            },
        },
        "workflow_validation": {"status": "clear", "findings": []},
        "sa_revision_count": 3, "sa_base_revision_count": 2,
        "sa_reviewed_revision_count": 1, "sa_preflight_revision_count": 0,
        "sa_schema_recovery_count": 1,
    }
    if marker_kind == "none":
        state["sa_revision_dispatch"] = None

    blocked = graph.node_prepare_sa_revisions(state)
    assert blocked["sa_revision_requests"] == []
    assert [row["finding_id"] for row in
            blocked["sa_revision_dispatch"]["blocked_upstream_requests"]] == ["ledger_only"]
    assert blocked.get("sa_revision_count", 3) == 3
    assert graph.dispatch_sa_revisions({**state, **blocked}) == graph.END

    recovered = graph.node_prepare_sa_revisions({
        **state, **blocked,
        "pharmacy_execution_recovery": {"extra_revision_budget": 1},
    })
    assert [row["finding_id"] for row in recovered["sa_revision_requests"]] == ["ledger_only"]
    sends = graph.dispatch_sa_revisions({**state, **blocked, **recovered})
    assert [send.arg["agent_name"] for send in sends] == ["primary-oncology-specialist"]
    assert sends[0].arg["revision_tasks"][0]["required_action"] == \
        "Rebuild and repair the rejected source"


def _stable(state):
    return {**state, "run_contract_context": {
        **(state.get("run_contract_context") or {}),
        "pharmacy_review_v1": True, "pharmacy_execution_mode": "stable_v1",
    }}


def test_validated_pharmacy_contract_defaults_to_stable_execution():
    from core.evidence_policy import validate_context
    context = validate_context({"pharmacy_review_v1": True})
    assert context["pharmacy_execution_mode"] == "stable_v1"


@pytest.mark.parametrize("corrected", [False, True], ids=["initial_patch", "corrected_patch"])
def test_stable_revision_canonicalizes_only_the_authorized_patch(
        monkeypatch, tmp_path, corrected):
    import core.v9_orchestrator_graph as graph
    from copy import deepcopy
    from core.evidence_policy import evidence_context
    from tests.unit.test_local_pharmacy_patch import fixture
    import core.trace_recorder as trace_recorder

    context, store, _, record = fixture()
    context["pharmacy_execution_mode"] = "stable_v1"
    original = "阿帕替尼250mg/日+卡瑞丽珠单抗200mg d1+白紫300mg d1 q3w"
    normalized = "阿帕替尼250mg/日+卡瑞利珠单抗200mg d1+白紫300mg d1 q3w"

    def patient_claim(claim_id):
        return {
            "claim_id": claim_id, "claim": "五线治疗用药记录。",
            "citation": "现病史五线段", "source_core_summary": normalized,
            "evidence_level": "N/A", "claim_type": "patient_observation",
            "citation_type": "patient_record", "verification_method": "patient_record",
            "tool_name": None,
        }

    record["output"]["pharmacy_citations"] = [patient_claim("ph_1"), patient_claim("ph_old")]
    facts = record["output"]["pharmacy_assessment"]["fact_checks"]
    current_fact = next(row for row in facts if row["parameter"] == "current_medications")
    current_fact["source_quote"] = normalized
    old_fact = next(row for row in facts if row["parameter"] == "neutrophils")
    old_fact.update(status="uncertain", source_quote=normalized)
    patch = {
        "revision_note": "Repair only ph_1 and current_medications.",
        "fact_checks": [deepcopy(current_fact)],
        "pharmacy_citations": [deepcopy(record["output"]["pharmacy_citations"][0])],
    }

    class StructuredAgent:
        def get_state(self, config):
            return SimpleNamespace(values={})

        def stream(self, payload, **kwargs):
            yield {"messages": [], "structured_response": patch}

    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: StructuredAgent())
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": None, "system_prompt": "Submit the authorized patch"})
    monkeypatch.setattr(trace_recorder, "get_sa_checkpointer", lambda *args: object())
    trace_recorder._SA_CHECKPOINTER_CACHE.clear()
    original_apply = graph.apply_stable_pharmacy_revision
    apply_calls = 0

    def apply_with_initial_failure(*args, **kwargs):
        nonlocal apply_calls
        apply_calls += 1
        if corrected and apply_calls == 1:
            raise ValueError("synthetic rejected patch")
        return original_apply(*args, **kwargs)

    monkeypatch.setattr(graph, "apply_stable_pharmacy_revision", apply_with_initial_failure)
    if corrected:
        monkeypatch.setattr(
            graph, "_run_bounded_stable_contract_repair",
            lambda *args, **kwargs: deepcopy(patch))
    with evidence_context(context):
        result = graph.call_specialist({
            "agent_name": PHARMACY_AGENT, "patient_input": original,
            "evidence_receipts": store.rows(), "run_contract_context": context,
            "review_context_sha256": "a" * 64, "review_option_ids": [],
            "review_upstream_outputs": [], "review_source_options": [],
            "is_revision": True, "source_revision": 1,
            "prior_output": record["output"],
            "revision_tasks": [
                {"finding_id": "wv_authorized", "target_field": "ph_1"},
                {"finding_id": "wv_fact", "target_field": "fact_checks.current_medications"},
            ],
        }, {"configurable": {"thread_id": "synthetic", "trace_run_dir": str(tmp_path)}})

    output = result["sa_outputs"][0]["output"]
    assert result["sa_outputs"][0]["status"] == "success"
    assert apply_calls == (2 if corrected else 1)
    assert next(row for row in output["pharmacy_citations"]
                if row["claim_id"] == "ph_1")["source_core_summary"] == original
    assert next(row for row in output["pharmacy_citations"]
                if row["claim_id"] == "ph_old")["source_core_summary"] == normalized
    output_facts = output["pharmacy_assessment"]["fact_checks"]
    assert next(row for row in output_facts
                if row["parameter"] == "current_medications")["source_quote"] == original
    assert next(row for row in output_facts
                if row["parameter"] == "neutrophils")["source_quote"] == normalized


def test_stable_preflight_uses_one_full_revision_instead_of_local_patch():
    import core.v9_orchestrator_graph as graph
    state = _stable(_state())
    state["workflow_validation"] = {"findings": []}
    request = graph._current_pharmacy_repair_request(state, pending_request=True)
    state["sa_revision_tasks"] = prepare_tasks(
        {**state, "sa_revision_requests": [request]}, state["sa_outputs"])
    state["sa_revision_requests"] = []

    decision = graph.node_orchestrator_sa_preflight_review(state)
    state.update(decision)
    assert [row["agent"] for row in state["sa_revision_requests"]] == [PHARMACY_AGENT]
    assert graph.route_after_orchestrator_sa_preflight_review(state) == "node_prepare_sa_revisions"
    state.update(graph.node_prepare_sa_revisions(state))
    sends = graph.dispatch_sa_revisions(state)
    assert len(sends) == 1
    assert sends[0].arg["agent_name"] == PHARMACY_AGENT
    assert sends[0].arg["source_revision"] == 1
    assert sends[0].arg["review_source_options"] == []
    assert sends[0].arg["review_upstream_outputs"] == state["sa_outputs"]


def test_stable_negative_rev1_stops_without_second_send_or_local_patch(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from tests.unit.test_local_pharmacy_patch import fixture
    context, _, _, record = fixture()
    context["pharmacy_execution_mode"] = "stable_v1"
    record.update(source_revision=1, output_id="synthetic/pharmacy/1")
    key = f"{PHARMACY_AGENT}:binding_ph_1"
    task = {
        "owner": PHARMACY_AGENT, "finding_id": "binding_ph_1", "target_field": "ph_1",
        "status": "unresolved", "baseline_output_id": record["output_id"],
        "baseline_revision": 0, "checked_output_id": record["output_id"], "checked_revision": 1,
        "clinical_review": {"status": "unresolved", "rationale": "Exact source remains unread",
                            "checked_output_id": record["output_id"], "checked_revision": 1},
        "description": "Evidence identity remains invalid",
        "required_action": "Repair the evidence binding or withdraw the claim",
        "acceptance_checks": [{"kind": "bound_claims", "path": "", "claim_ids": ["ph_1"]}],
    }
    state = {
        "patient_input": "synthetic", "run_contract_context": context,
        "sa_outputs": [record], "sa_revision_tasks": {key: task},
        "workflow_validation": {"findings": []},
        "audit_result": {"submitted_revision_review": {"status": "complete"}},
        "sa_revision_count": 1, "sa_base_revision_count": 1,
    }
    assert graph.route_after_submitted_revision_review(state) == "node_orchestrator_failure_arbitration"
    state.update(graph.node_prepare_quality_repair(state))
    prepared = graph.node_prepare_sa_revisions(state)
    state.update(prepared)
    assert state["sa_revision_requests"] == []
    assert graph.dispatch_sa_revisions(state) == graph.END

    monkeypatch.setattr(graph, "get_brain_client_langchain", lambda: pytest.fail(
        "an exhausted stable pharmacy path must stop deterministically"))
    result = graph.node_orchestrator_failure_arbitration({
        **state, "final_report": None,
        "report_execution_receipt": {"status": "incomplete"},
    })
    assert result["failure_arbitration_decision"]["action"] == "stop"
    assert graph.route_after_failure_arbitration({**state, **result}) == graph.END


def test_stable_rev1_only_reviewed_recovery_can_buy_one_more_revision():
    import core.v9_orchestrator_graph as graph
    from core.checkpoint_recovery import PHARMACY_REVISION_RECOVERY
    from tests.unit.test_local_pharmacy_patch import fixture
    context, _, _, record = fixture()
    context["pharmacy_execution_mode"] = "stable_v1"
    record.update(source_revision=1, output_id="synthetic/pharmacy/1")
    key = f"{PHARMACY_AGENT}:binding_ph_1"
    task = {
        "owner": PHARMACY_AGENT, "finding_id": "binding_ph_1", "target_field": "ph_1",
        "status": "unresolved", "baseline_output_id": record["output_id"],
        "baseline_revision": 0, "checked_output_id": record["output_id"], "checked_revision": 1,
        "clinical_review": {"status": "unresolved", "rationale": "Exact source remains unread",
                            "checked_output_id": record["output_id"], "checked_revision": 1},
        "description": "Evidence identity remains invalid",
        "required_action": "Repair the evidence binding or withdraw the claim",
        "acceptance_checks": [{"kind": "bound_claims", "path": "", "claim_ids": ["ph_1"]}],
        "closure_policy": "mechanical_absence", "current_workflow_finding_present": True,
    }
    request = {
        "agent": PHARMACY_AGENT, "finding_id": "pharmacy_current_findings",
        "reason": "Reviewed recovery repairs the current finding", "severity": "clinical_audit",
    }
    state = _stable({
        "patient_input": "synthetic", "run_contract_context": context,
        "sa_outputs": [record], "sa_revision_tasks": {key: task},
        "sa_revision_requests": [request], "workflow_validation": {"findings": []},
        "sa_revision_count": 0, "sa_base_revision_count": 1,
    })
    pending = prepare_tasks(state, [record])
    row = pending[key]
    assert row["status"] == "pending"
    state.update({
        "sa_revision_tasks": pending,
        "pharmacy_execution_recovery": {
            "version": "1.0.0", "kind": PHARMACY_REVISION_RECOVERY,
            "reviewed_repair_commit": "a" * 40, "reviewed_repair_sha256": "b" * 40,
            "source_output_identities": [{
                "owner": PHARMACY_AGENT, "output_id": record["output_id"], "source_revision": 1,
            }],
            "pending_task_identities": [{field: row.get(field) for field in (
                "owner", "finding_id", "checked_output_id", "checked_revision",
                "baseline_output_id", "baseline_revision", "attempts",
            )}],
            "attempt": 1, "max_attempts": 1, "status": "pending",
            "clinical_approval": False, "extra_revision_budget": 1,
            "prior_sa_revision_count": 1,
        },
    })
    state.update(graph.node_prepare_sa_revisions(state))
    assert state["pharmacy_execution_recovery"]["status"] == "consumed"
    sends = graph.dispatch_sa_revisions(state)
    assert len(sends) == 1 and sends[0].arg["source_revision"] == 2

    state["sa_outputs"] = [*state["sa_outputs"], {
        **record, "source_revision": 2, "output_id": "synthetic/pharmacy/2",
    }]
    assert graph._stable_pharmacy_revision_exhausted(state) is True
    assert graph.dispatch_sa_revisions(state) == graph.END


def test_stable_rev1_awaiting_output_still_gets_independent_review():
    import core.v9_orchestrator_graph as graph
    record = _pharmacy_record()
    record.update(source_revision=1, output_id="synthetic/pharmacy/1")
    state = _stable({
        "patient_input": "synthetic", "sa_outputs": [record],
        "sa_revision_requests": [{"agent": PHARMACY_AGENT, "finding_id": "stale"}],
        "sa_revision_tasks": {"task": {
            "owner": PHARMACY_AGENT, "finding_id": "task", "status": "awaiting_clinical_review",
            "checked_output_id": record["output_id"], "checked_revision": 1,
            "description": "Submitted exact generation", "required_action": "Review exact Output",
            "acceptance_checks": [],
        }},
    })
    assert graph.dispatch_sa_revisions(state) == "node_submitted_revision_review"


def test_stable_rev0_formal_failure_retains_its_only_revision_after_upstream_repairs(monkeypatch):
    import core.v9_orchestrator_graph as graph
    record = {
        "agent": PHARMACY_AGENT, "status": "failed", "source_revision": 0,
        "output_id": "synthetic/pharmacy/0", "extraction_method": "error",
        "error_type": "PharmacyContractValidationError",
        "error_message": "external_interaction_medication_not_reconciled:P-04",
        "schema_recovery_available": False, "formal_repair_attempted": True, "output": {},
    }
    state = _stable({
        "patient_input": "synthetic", "sa_outputs": [record], "sa_revision_tasks": {},
        "sa_revision_requests": [], "sa_revision_count": 2,
        "sa_base_revision_count": graph.SA_REVISION_BUDGET,
        "sa_reviewed_revision_count": 0, "sa_schema_recovery_count": 0,
        "final_report": None, "report_execution_receipt": {"status": "incomplete"},
        "stage_1_agents": [], "stage_2_agents": [PHARMACY_AGENT],
    })
    monkeypatch.setattr(graph, "get_brain_client_langchain", lambda: pytest.fail(
        "a formal pharmacy error must use its deterministic revision path"))

    result = graph.node_orchestrator_failure_arbitration(state)
    assert result["failure_arbitration_decision"]["action"] == "revise_sa"
    assert [row["agent"] for row in result["sa_revision_requests"]] == [PHARMACY_AGENT]

    state.update(result)
    state.update(graph.node_prepare_sa_revisions(state))
    sends = graph.dispatch_sa_revisions(state)
    assert len(sends) == 1
    assert sends[0].arg["agent_name"] == PHARMACY_AGENT
    assert sends[0].arg["source_revision"] == 1


def test_stable_pharmacy_special_authorization_defers_behind_blocked_upstream(monkeypatch):
    import core.v9_orchestrator_graph as graph
    primary = {
        "agent": "primary-oncology-specialist", "status": "failed", "source_revision": 0,
        "output_id": "synthetic/primary/0", "extraction_method": "error",
        "error_type": "SystemicContractValidationError", "error_message": "invalid source",
        "schema_recovery_available": False, "formal_repair_attempted": True, "output": {},
    }
    pharmacy = {
        "agent": PHARMACY_AGENT, "status": "failed", "source_revision": 0,
        "output_id": "synthetic/pharmacy/0", "extraction_method": "error",
        "error_type": "PharmacyContractValidationError", "error_message": "invalid pharmacy",
        "schema_recovery_available": False, "formal_repair_attempted": True, "output": {},
    }
    state = _stable({
        "patient_input": "synthetic", "sa_outputs": [primary, pharmacy], "sa_revision_tasks": {},
        "sa_revision_requests": [], "sa_revision_count": 2,
        "sa_base_revision_count": graph.SA_REVISION_BUDGET,
        "sa_reviewed_revision_count": 0, "sa_schema_recovery_count": 0,
        "final_report": None, "report_execution_receipt": {"status": "incomplete"},
        "stage_1_agents": [], "stage_2_agents": [PHARMACY_AGENT],
    })
    monkeypatch.setattr(graph, "get_brain_client_langchain", lambda: pytest.fail(
        "mixed formal errors must remain on deterministic routing"))

    state.update(graph.node_orchestrator_failure_arbitration(state))

    assert state["failure_arbitration_decision"]["action"] == "stop"
    assert state["sa_revision_requests"] == []
    assert state["sa_revision_count"] == 2
    assert state["sa_base_revision_count"] == graph.SA_REVISION_BUDGET
    assert graph.dispatch_sa_revisions(state) == graph.END


def test_stable_rev1_formal_failure_cannot_buy_schema_recovery(monkeypatch):
    import core.v9_orchestrator_graph as graph
    record = {
        "agent": PHARMACY_AGENT, "status": "failed", "source_revision": 1,
        "output_id": "synthetic/pharmacy/1", "extraction_method": "error",
        "error_type": "PharmacyContractValidationError", "error_message": "invalid evidence ID",
        "schema_recovery_available": True, "formal_repair_attempted": False, "output": {},
    }
    state = _stable({
        "patient_input": "synthetic", "sa_outputs": [record], "sa_revision_tasks": {},
        "sa_revision_requests": [], "sa_revision_count": 1, "sa_base_revision_count": 1,
        "sa_schema_recovery_count": 0, "final_report": None,
        "report_execution_receipt": {"status": "incomplete"},
        "stage_1_agents": [], "stage_2_agents": [PHARMACY_AGENT],
    })
    monkeypatch.setattr(graph, "get_brain_client_langchain", lambda: pytest.fail(
        "stable schema exhaustion must not purchase clinical arbitration"))
    result = graph.node_orchestrator_failure_arbitration(state)
    assert result["failure_arbitration_decision"]["action"] == "stop"
    assert result["sa_revision_requests"] == []


def test_stable_pharmacy_cap_freezes_all_sa_generation():
    import core.v9_orchestrator_graph as graph
    record = _pharmacy_record()
    record.update(source_revision=1, output_id="synthetic/pharmacy/1")
    primary = {"agent": "primary-oncology-specialist", "source_revision": 0,
               "output_id": "synthetic/primary/0"}
    state = _stable({
        "sa_outputs": [record, primary], "sa_revision_tasks": {},
        "sa_revision_requests": [
            {"agent": PHARMACY_AGENT, "finding_id": "pharmacy_current_findings"},
            {"agent": "primary-oncology-specialist", "finding_id": "source_identity"},
        ],
    })
    requests, _ = graph._authorized_sa_revision_requests(state)
    assert requests == []
    assert not graph._sa_revision_budget_allows(state)
    assert not graph._bounded_schema_recovery_allows(state)
    assert not graph._sa_revision_dispatch_allows(state)


def _stable_fixture_records(*, revision=1):
    from skills_sa.oncology_pharmacy_sa.tests.fixtures import records
    rows = records()
    pharmacy = next(row for row in rows if row["agent"] == PHARMACY_AGENT)
    pharmacy["source_revision"] = revision
    pharmacy["output_id"] = f"test/pharmacy/{revision}"
    return rows


def _stable_only_context():
    return {"pharmacy_review_v1": True, "pharmacy_execution_mode": "stable_v1",
            "evidence_policy": "standard"}


@pytest.mark.parametrize("formal_failed", [False, True])
def test_stable_rev1_direct_node_cannot_use_upstream_authorization(monkeypatch, formal_failed):
    import core.v9_orchestrator_graph as graph
    from core.evidence_policy import evidence_context

    rows = _stable_fixture_records()
    pharmacy = next(row for row in rows if row["agent"] == PHARMACY_AGENT)
    if formal_failed:
        pharmacy.update(status="failed", extraction_method="error",
                        structured_response_present=False,
                        error_type="PharmacyContractValidationError")
    primary_request = {
        "agent": "primary-oncology-specialist", "finding_id": "source_identity",
        "reason": "Repair the current upstream Output", "instruction": "Submit corrected source",
        "severity": "hard", "target_field": "systemic_assessment", "acceptance_checks": [],
    }
    pharmacy_request = {
        "agent": PHARMACY_AGENT, "finding_id": "pharmacy_current_findings",
        "reason": "The one pharmacy revision was already used", "instruction": "Do not regenerate",
        "severity": "clinical_audit", "target_field": "pharmacy_assessment", "acceptance_checks": [],
    }
    requests = [primary_request, pharmacy_request]
    state = {
        "patient_input": "", "run_contract_context": _stable_only_context(),
        "sa_outputs": rows, "evidence_receipts": [], "sa_revision_tasks": {},
        "workflow_validation": {"status": "clear", "findings": []},
        "sa_revision_requests": requests, "sa_revision_count": 1,
        "sa_base_revision_count": 1,
    }
    # Make the old pharmacy review stale without creating a new pharmacy authorization.
    rows[0]["output"]["systemic_assessment"]["systemic_options"][0]["title"] = "changed upstream"
    monkeypatch.setattr(graph, "call_specialist", lambda *args, **kwargs: pytest.fail(
        "stable rev1 must not use an upstream or mixed authorization for pharmacy rev2"))
    with evidence_context(state["run_contract_context"]):
        result = graph.node_pharmacy_review(state)
    assert "sa_outputs" not in result
    assert result["sa_revision_requests"] == [{**primary_request, "request_origin": "graph"}]


def test_stable_rev1_direct_node_with_only_upstream_request_does_not_generate(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from core.evidence_policy import evidence_context

    rows = _stable_fixture_records()
    rows[0]["output"]["systemic_assessment"]["systemic_options"][0]["title"] = "changed upstream"
    request = {"agent": "primary-oncology-specialist", "finding_id": "source_identity",
               "reason": "Repair upstream", "instruction": "Submit corrected source",
               "severity": "hard"}
    state = {"patient_input": "", "run_contract_context": _stable_only_context(),
             "sa_outputs": rows, "evidence_receipts": [], "sa_revision_tasks": {},
             "workflow_validation": {"status": "clear", "findings": []},
             "sa_revision_requests": [request], "sa_revision_count": 1,
             "sa_base_revision_count": 1}
    monkeypatch.setattr(graph, "call_specialist", lambda *args, **kwargs: pytest.fail(
        "an upstream-only request cannot authorize direct pharmacy generation"))
    with evidence_context(state["run_contract_context"]):
        result = graph.node_pharmacy_review(state)
    assert "sa_outputs" not in result
    assert result["sa_revision_requests"] == [{**request, "request_origin": "graph"}]


def test_stable_stop_recomputes_stale_review_instead_of_saved_clear_status():
    import core.v9_orchestrator_graph as graph
    rows = _stable_fixture_records()
    rows[0]["output"]["systemic_assessment"]["systemic_options"][0]["title"] = "changed upstream"
    state = {"patient_input": "", "run_contract_context": _stable_only_context(),
             "sa_outputs": rows, "evidence_receipts": [], "sa_revision_tasks": {},
             "workflow_validation": {"status": "clear", "findings": []},
             "sa_revision_requests": []}
    assert graph._stable_pharmacy_stop_required(state) is True
    assert graph.route_after_orchestrator_sa_preflight_review(
        state) == "node_orchestrator_failure_arbitration"


def test_stable_current_rev1_without_open_findings_does_not_false_stop():
    import core.v9_orchestrator_graph as graph
    state = {"patient_input": "", "run_contract_context": _stable_only_context(),
             "sa_outputs": _stable_fixture_records(), "evidence_receipts": [],
             "sa_revision_tasks": {}, "workflow_validation": {"status": "clear", "findings": []},
             "sa_revision_requests": []}
    assert graph._stable_pharmacy_stop_required(state) is False


def test_completed_pharmacy_binding_failure_uses_source_stop_without_extra_model(monkeypatch):
    import core.v9_orchestrator_graph as graph
    state = {
        "patient_input": "", "run_contract_context": _stable_only_context(),
        "sa_outputs": _stable_fixture_records(), "evidence_receipts": [],
        "sa_completion_passed": True, "sa_completion_errors": [],
        "sa_revision_count": 2, "sa_base_revision_count": 2,
        "final_report": None, "sa_revision_requests": [],
        "sa_revision_tasks": {PHARMACY_AGENT + ":binding_ph_09": {
            "owner": PHARMACY_AGENT, "finding_id": "binding_ph_09",
            "status": "unresolved", "target_field": "ph_09",
            "description": "No executed evidence binding", "required_action": "Repair or withdraw",
            "closure_policy": "mechanical_absence", "acceptance_checks": [
                {"kind": "bound_claims", "path": "", "claim_ids": ["ph_09"]}],
        }},
    }
    monkeypatch.setattr(graph, "get_brain_client_langchain", lambda: pytest.fail(
        "a stable exhausted source must not purchase another model arbitration"))
    assert graph._infer_failure_stage(state) == "clinical_source_repair"
    result = graph.node_orchestrator_failure_arbitration(state)
    decision = result["failure_arbitration_decision"]
    assert decision["action"] == "stop"
    assert decision["failure_stage"] == "clinical_source_repair"
    assert "Stable pharmacy" in decision["rationale"]
    assert "SA execution is incomplete" not in decision["rationale"]
    assert result["sa_revision_requests"] == []
    assert graph.route_after_failure_arbitration({**state, **result}) == graph.END


def test_failed_stable_revision_stop_is_not_masked_by_generic_sa_reason(monkeypatch):
    import core.v9_orchestrator_graph as graph

    rows = _stable_fixture_records()
    pharmacy = next(row for row in rows if row["agent"] == PHARMACY_AGENT)
    pharmacy.update(status="failed", extraction_method="error",
                    structured_response_present=False,
                    error_type="AssertionError", error_message="factory failed")
    state = {
        "patient_input": "", "run_contract_context": _stable_only_context(),
        "sa_outputs": rows, "evidence_receipts": [],
        "sa_completion_passed": True, "sa_completion_errors": [],
        "sa_revision_count": 1, "sa_base_revision_count": 1,
        "final_report": None, "sa_revision_requests": [],
        "sa_revision_tasks": {PHARMACY_AGENT + ":execution": {
            "owner": PHARMACY_AGENT, "finding_id": "execution", "status": "unresolved",
            "target_field": "pharmacy_assessment", "description": "Factory failed",
            "required_action": "Return a current pharmacy Output",
            "closure_policy": "mechanical_absence", "acceptance_checks": [],
        }},
    }
    monkeypatch.setattr(graph, "get_brain_client_langchain", lambda: pytest.fail(
        "an exhausted stable revision must not purchase model arbitration"))
    assert graph._infer_failure_stage(state) == "sa_completion"
    result = graph.node_orchestrator_failure_arbitration(state)
    decision = result["failure_arbitration_decision"]
    assert decision["action"] == "stop"
    assert "Stable pharmacy" in decision["rationale"]
    assert "SA execution is incomplete" not in decision["rationale"]
    assert graph.route_after_failure_arbitration({**state, **result}) == graph.END


def test_stable_arbitration_prompt_directs_report_repair_instead_of_frozen_sa(monkeypatch):
    import core.v9_orchestrator_graph as graph

    class Review:
        def __init__(self):
            self.prompt = ""

        def with_structured_output(self, schema):
            return self

        def invoke(self, messages):
            self.prompt = messages[0].content
            return graph.FailureArbitrationDecision(
                failure_stage="gate_1", action="revise_report",
                rationale="Narrow the existing report claims",
                report_revision_instruction="Remove unsupported clauses")

    review = Review()
    monkeypatch.setattr(graph, "get_brain_client_langchain", lambda: review)
    state = {
        "patient_input": "", "run_contract_context": _stable_only_context(),
        "sa_outputs": _stable_fixture_records(), "evidence_receipts": [],
        "sa_revision_tasks": {}, "workflow_validation": {"status": "clear", "findings": []},
        "sa_revision_requests": [], "final_report": json.dumps({"claim_citations": []}),
        "report_execution_receipt": {"status": "complete"},
        "audit_result": {"audit_execution_status": "complete", "clinical_findings": []},
        "gate_1_passed": False,
    }
    result = graph.node_orchestrator_failure_arbitration(state)

    assert "STABLE PHARMACY REV1 FREEZE" in review.prompt
    assert "Do NOT choose revise_sa" in review.prompt
    assert "Persistent pending/unresolved source tasks are not warning-admissible" in review.prompt
    assert "never purchase an unclosable revise_report or warning route" in review.prompt
    assert "continue_with_warnings only when a clinically safe and useful report" not in review.prompt
    assert result["failure_arbitration_decision"]["action"] == "revise_report"
    assert graph.route_after_failure_arbitration({**state, **result}) == "node_orchestrator_review"


def test_stable_persistent_source_task_cannot_continue_with_warnings(monkeypatch):
    import core.v9_orchestrator_graph as graph

    class Review:
        def __init__(self):
            self.calls = 0

        def with_structured_output(self, schema):
            return self

        def invoke(self, messages):
            self.calls += 1
            return graph.FailureArbitrationDecision(
                failure_stage="clinical_source_repair", action="continue_with_warnings",
                rationale="Synthetic attempt to admit a persistent source task",
                warning_disclosure="Unresolved source quotation remains disclosed")

    review = Review()
    monkeypatch.setattr(graph, "get_brain_client_langchain", lambda: review)
    state = {
        "patient_input": "", "run_contract_context": _stable_only_context(),
        "sa_outputs": _stable_fixture_records(), "evidence_receipts": [],
        "sa_revision_tasks": {"primary-oncology-specialist:source_quote": {
            "owner": "primary-oncology-specialist", "finding_id": "source_quote",
            "status": "unresolved", "target_field": "oncology_citations",
            "description": "Source quotation remains invalid",
            "required_action": "Repair the source quotation", "acceptance_checks": [],
        }},
        "workflow_validation": {"status": "clear", "findings": []},
        "sa_revision_requests": [], "sa_revision_count": 2, "sa_base_revision_count": 2,
        "final_report": json.dumps({"claim_citations": []}),
        "report_execution_receipt": {"status": "complete"},
        "audit_result": {"audit_execution_status": "complete", "clinical_findings": []},
        "gate_1_passed": False,
    }

    result = graph.node_orchestrator_failure_arbitration(state)

    assert review.calls == 1
    assert result["failure_arbitration_decision"]["action"] == "stop"
    assert "not warning-admissible" in result["failure_arbitration_decision"]["rationale"]
    assert graph.route_after_failure_arbitration({**state, **result}) == graph.END
    legacy_warning = {
        **state,
        "failure_arbitration_decision": {
            "failure_stage": "clinical_source_repair", "action": "continue_with_warnings"},
        "failure_arbitration_stage_counts": {"clinical_source_repair": 1},
    }
    assert graph.route_after_failure_arbitration(legacy_warning) == graph.END


def test_legacy_requests_do_not_exhaust_current_source_repair_budget(monkeypatch):
    import core.v9_orchestrator_graph as graph

    class Review:
        def with_structured_output(self, schema):
            return self

        def invoke(self, messages):
            return graph.FailureArbitrationDecision(
                failure_stage="clinical_source_repair", action="continue_with_warnings",
                rationale="Source repair remains authorized",
                warning_disclosure="Current limitation remains disclosed")

    monkeypatch.setattr(graph, "get_brain_client_langchain", lambda: Review())
    state = {
        "patient_input": "", "run_contract_context": _context(),
        "sa_outputs": _stable_fixture_records(), "evidence_receipts": [],
        "sa_revision_tasks": {"primary-oncology-specialist:source_quote": {
            "owner": "primary-oncology-specialist", "finding_id": "source_quote",
            "status": "unresolved", "target_field": "oncology_citations",
            "description": "Source quotation remains invalid",
            "required_action": "Repair the source quotation", "acceptance_checks": [],
        }},
        "workflow_validation": {"status": "clear", "findings": []},
        "sa_revision_requests": [{
            "agent": "primary-oncology-specialist", "finding_id": "old_preflight",
            "severity": "orchestrator_review", "instruction": "Old exhausted preflight request",
        }],
        "sa_revision_count": 0, "sa_base_revision_count": 0,
        "sa_reviewed_revision_count": 0, "sa_preflight_revision_count": 1,
        "final_report": json.dumps({"claim_citations": []}),
        "report_execution_receipt": {"status": "complete"},
        "audit_result": {"audit_execution_status": "complete", "clinical_findings": []},
        "gate_1_passed": False,
    }

    result = graph.node_orchestrator_failure_arbitration(state)

    assert result["failure_arbitration_decision"]["action"] == "continue_with_warnings"
    legacy_warning = {
        **state,
        "failure_arbitration_decision": {
            "failure_stage": "clinical_source_repair", "action": "continue_with_warnings"},
        "failure_arbitration_stage_counts": {"clinical_source_repair": 1},
    }
    assert graph.route_after_failure_arbitration(legacy_warning) == "node_orchestrator_review"
    assert graph.route_after_gate_1(state) == "node_prepare_quality_repair"
    state["sa_base_revision_count"] = graph.SA_REVISION_BUDGET
    assert graph.route_after_gate_1(state) == "node_orchestrator_failure_arbitration"


def test_stable_mixed_dispatch_cannot_run_upstream_with_old_authorized_marker():
    import core.v9_orchestrator_graph as graph
    rows = _stable_fixture_records()
    requests = [
        {"agent": PHARMACY_AGENT, "finding_id": "pharmacy_current_findings",
         "reason": "Exhausted pharmacy", "instruction": "Do not regenerate"},
        {"agent": "primary-oncology-specialist", "finding_id": "source_identity",
         "reason": "Repair upstream", "instruction": "Submit corrected source", "severity": "hard"},
    ]
    state = {"patient_input": "", "run_contract_context": _stable_only_context(),
             "sa_outputs": rows, "sa_revision_tasks": {}, "sa_revision_requests": requests,
             "sa_revision_count": 1, "sa_base_revision_count": 1,
             "sa_reviewed_revision_count": 0, "sa_preflight_revision_count": 0,
             "sa_revision_dispatch": {
                 "authorized": True, "revision_count": 1, "base_revision_count": 1,
                 "reviewed_revision_count": 0, "preflight_revision_count": 0,
                 "requests": requests, "request_sha256": graph._sa_revision_requests_digest(requests),
             }}
    assert graph.current_review(graph._latest_sa_outputs(rows), "") is not None
    assert graph._stable_pharmacy_stop_required(state) is False
    assert graph.dispatch_sa_revisions(state) == graph.END


def _rejected_primary_task():
    return {"owner": "primary-oncology-specialist", "finding_id": "source_identity",
            "status": "unresolved", "baseline_revision": 0, "checked_revision": 1,
            "checked_output_id": "test/primary/1", "target_field": "systemic_assessment",
            "clinical_review": {"status": "unresolved", "rationale": "Current source still defective"},
            "description": "Repair the rejected upstream Output",
            "required_action": "Submit a corrected upstream Output", "acceptance_checks": []}


def test_stable_exhausted_pharmacy_stops_instead_of_buying_unclosable_upstream_revision(monkeypatch):
    import core.v9_orchestrator_graph as graph
    rows = _stable_fixture_records()
    pharmacy = next(row for row in rows if row["agent"] == PHARMACY_AGENT)
    pharmacy["binding_findings"] = [{"claim_id": "ph_stale", "reason": "invalid current binding",
                                    "recovery": "bounded stop after rev1"}]
    pharmacy_task = {"owner": PHARMACY_AGENT, "finding_id": "binding_ph_stale",
                     "status": "unresolved", "baseline_revision": 0, "checked_revision": 1,
                     "checked_output_id": pharmacy["output_id"], "target_field": "ph_stale",
                     "description": "Pharmacy remains defective after its one revision",
                     "required_action": "No further generation", "acceptance_checks": []}
    state = {"patient_input": "", "run_contract_context": _stable_only_context(),
             "sa_outputs": rows, "evidence_receipts": [],
             "sa_revision_tasks": {
                 "primary-oncology-specialist:source_identity": _rejected_primary_task(),
                 f"{PHARMACY_AGENT}:binding_ph_stale": pharmacy_task,
             }, "workflow_validation": {"status": "clear", "findings": []},
             "sa_revision_requests": [], "sa_revision_count": 1, "sa_base_revision_count": 1,
             "final_report": json.dumps({"claim_citations": []}),
             "report_execution_receipt": {"status": "complete"},
             "audit_result": {"audit_execution_status": "complete", "clinical_findings": []}}
    monkeypatch.setattr(graph, "get_brain_client_langchain", lambda: pytest.fail(
        "an unclosable stable source snapshot must stop without clinical arbitration"))
    result = graph.node_orchestrator_failure_arbitration(state)
    assert result["failure_arbitration_decision"]["action"] == "stop"
    assert result["sa_revision_requests"] == []
    assert graph.route_after_failure_arbitration({**state, **result}) == graph.END


def test_stable_fresh_rejected_upstream_is_recorded_without_generation():
    import core.v9_orchestrator_graph as graph
    state = {"patient_input": "", "run_contract_context": _stable_only_context(),
             "sa_outputs": _stable_fixture_records(), "evidence_receipts": [],
             "sa_revision_tasks": {"primary-oncology-specialist:source_identity":
                                   _rejected_primary_task()},
             "workflow_validation": {"status": "clear", "findings": []},
             "sa_revision_requests": [], "sa_revision_count": 1, "sa_base_revision_count": 1,
             "final_report": json.dumps({"claim_citations": []}),
             "audit_result": {"audit_execution_status": "complete", "clinical_findings": [],
                              "submitted_revision_review": {"status": "complete"}}}
    requests = graph._source_repair_requests(state)
    assert [row["agent"] for row in requests] == ["primary-oncology-specialist"]
    prepared = graph.node_prepare_quality_repair(state)
    assert [row["agent"] for row in prepared["sa_revision_requests"]] == [
        "primary-oncology-specialist"]
    routed = {**state, **prepared}
    assert not graph._sa_revision_budget_allows(routed)
    assert graph.dispatch_sa_revisions(routed) == graph.END


def test_stable_preflight_route_never_selects_local_patch():
    import core.v9_orchestrator_graph as graph
    from tests.unit.test_local_pharmacy_patch import fixture
    _, _, _, record = fixture()
    task = {"owner": PHARMACY_AGENT, "finding_id": "binding_ph_1", "target_field": "ph_1",
            "status": "unresolved", "baseline_revision": 0, "acceptance_checks": []}
    state = _stable({"patient_input": "synthetic", "sa_outputs": [record],
                     "sa_revision_tasks": {f"{PHARMACY_AGENT}:binding_ph_1": task},
                     "sa_revision_requests": [], "workflow_validation": {"findings": []}})
    assert graph.route_after_orchestrator_sa_preflight_review(
        state) == "node_orchestrator_failure_arbitration"


def test_stable_direct_local_patch_is_fail_closed_without_model_or_revision(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from core.evidence_policy import evidence_context
    from tests.unit.test_local_pharmacy_patch import fixture
    context, store, _, record = fixture()
    context["pharmacy_execution_mode"] = "stable_v1"
    task = {"owner": PHARMACY_AGENT, "finding_id": "binding_ph_1", "target_field": "ph_1",
            "status": "unresolved", "baseline_revision": 0,
            "checked_revision": record["source_revision"],
            "checked_output_id": record["output_id"],
            "clinical_review": {"status": "unresolved", "rationale": "Exact output remains defective"},
            "acceptance_checks": [
                {"kind": "bound_claims", "path": "", "claim_ids": ["ph_1"]}]}
    state = {"patient_input": "synthetic", "run_contract_context": context,
             "sa_outputs": [record], "evidence_receipts": store.rows(),
             "sa_revision_tasks": {f"{PHARMACY_AGENT}:binding_ph_1": task},
             "sa_revision_requests": [], "workflow_validation": {"findings": []}}
    monkeypatch.setattr(graph, "get_subagent_client_langchain", lambda: pytest.fail(
        "stable local patch must not invoke a model"))
    with evidence_context(context):
        result = graph.node_local_pharmacy_evidence_patch(state)
        assert "sa_outputs" not in result
        validated = graph.node_workflow_validation({**state, **result})
    assert graph.route_after_workflow_validation(
        {**state, **result, **validated}) == "node_orchestrator_failure_arbitration"


def test_stable_route_uses_saved_handoff_context_without_ambient_context():
    import core.v9_orchestrator_graph as graph
    from core.evidence_policy import evidence_context
    context = {**_stable_only_context(), "evidence_handoff_version": "1.0.0",
               "receipt_run_id": "synthetic"}
    state = {"patient_input": "", "run_contract_context": context,
             "sa_outputs": _stable_fixture_records(), "evidence_receipts": [],
             "sa_revision_tasks": {}, "workflow_validation": {"status": "clear", "findings": []},
             "sa_revision_requests": []}
    with evidence_context({}):
        assert graph._stable_pharmacy_stop_required(state) is True
        assert graph.route_after_orchestrator_sa_preflight_review(
            state) == "node_orchestrator_failure_arbitration"


def test_stable_rev0_mixed_direct_defers_pharmacy_and_preserves_upstream(monkeypatch):
    import core.v9_orchestrator_graph as graph
    rows = _stable_fixture_records(revision=0)
    rows[0]["output"]["systemic_assessment"]["systemic_options"][0]["title"] = "changed upstream"
    primary = {"agent": "primary-oncology-specialist", "finding_id": "source_identity",
               "reason": "Repair upstream first", "instruction": "Submit corrected source",
               "severity": "hard"}
    pharmacy = {"agent": PHARMACY_AGENT, "finding_id": "pharmacy_current_findings",
                "reason": "Review the corrected upstream after its repair",
                "instruction": "Defer until upstream is current", "severity": "clinical_audit"}
    state = {"patient_input": "", "run_contract_context": _stable_only_context(),
             "sa_outputs": rows, "evidence_receipts": [], "sa_revision_tasks": {},
             "workflow_validation": {"status": "clear", "findings": []},
             "sa_revision_requests": [primary, pharmacy], "sa_revision_count": 0,
             "sa_base_revision_count": 0}
    monkeypatch.setattr(graph, "call_specialist", lambda *args, **kwargs: pytest.fail(
        "rev0 mixed direct routing must not consume the sole pharmacy revision"))
    result = graph.node_pharmacy_review(state)
    assert "sa_outputs" not in result
    assert result["sa_revision_requests"] == [{**primary, "request_origin": "graph"}]
    assert state["sa_revision_count"] == 0


def test_stable_current_review_reuse_preserves_upstream_request(monkeypatch):
    import core.v9_orchestrator_graph as graph
    primary = {"agent": "primary-oncology-specialist", "finding_id": "source_identity",
               "reason": "Repair upstream", "instruction": "Submit corrected source",
               "severity": "hard"}
    state = {"patient_input": "", "run_contract_context": _stable_only_context(),
             "sa_outputs": _stable_fixture_records(), "evidence_receipts": [],
             "sa_revision_tasks": {}, "workflow_validation": {"status": "clear", "findings": []},
             "sa_revision_requests": [primary], "sa_revision_count": 1,
             "sa_base_revision_count": 1}
    monkeypatch.setattr(graph, "call_specialist", lambda *args, **kwargs: pytest.fail(
        "current pharmacy review should be reused, not regenerated"))
    result = graph.node_pharmacy_review(state)
    assert "sa_outputs" not in result
    assert result["sa_revision_requests"] == [{**primary, "request_origin": "graph"}]


@pytest.mark.parametrize("pharmacy_revision", [0, 1])
def test_stable_direct_upstream_requests_obey_rev1_freeze_without_marker(
        monkeypatch, pharmacy_revision):
    import core.v9_orchestrator_graph as graph

    rows = _stable_fixture_records(revision=pharmacy_revision)
    if pharmacy_revision == 0:
        rows[0]["output"]["systemic_assessment"]["systemic_options"][0]["title"] = "changed upstream"
    primary = {
        "agent": "primary-oncology-specialist", "finding_id": "source_identity",
        "reason": "Repair the rejected upstream Output", "instruction": "Submit corrected source",
        "severity": "clinical_audit", "target_field": "systemic_assessment",
        "acceptance_checks": [],
    }
    imaging = {
        "agent": "imaging-specialist", "finding_id": "image_fact",
        "reason": "Repair the upstream image fact", "instruction": "Submit the corrected fact",
        "severity": "hard", "target_field": "imaging_assessment", "acceptance_checks": [],
    }
    pharmacy = {
        "agent": PHARMACY_AGENT, "finding_id": "pharmacy_current_findings",
        "reason": "Review corrected upstream later", "instruction": "Defer this revision",
        "severity": "clinical_audit", "target_field": "pharmacy_assessment",
        "acceptance_checks": [],
    }
    state = {
        "patient_input": "", "run_contract_context": _stable_only_context(),
        "sa_outputs": rows, "evidence_receipts": [], "sa_revision_tasks": {},
        "workflow_validation": {"status": "clear", "findings": []},
        "sa_revision_requests": [primary, imaging, *([pharmacy] if pharmacy_revision == 0 else [])],
        "sa_revision_count": pharmacy_revision, "sa_base_revision_count": pharmacy_revision,
    }

    class EmptyReview:
        def with_structured_output(self, schema):
            return self

        def invoke(self, messages):
            return graph.SAEvidenceReviewDecision(
                rationale="Withdraw every soft request", revision_requests=[])

    monkeypatch.setattr(graph, "get_brain_client_langchain", lambda: EmptyReview())
    monkeypatch.setattr(graph, "call_specialist", lambda *args, **kwargs: pytest.fail(
        "dispatch construction must not execute pharmacy or any other specialist"))

    direct = graph.node_pharmacy_review(state)
    assert [row["agent"] for row in direct["sa_revision_requests"]] == [
        "primary-oncology-specialist", "imaging-specialist"]
    assert all(row["request_origin"] == "graph" for row in direct["sa_revision_requests"])
    workflow = graph.node_workflow_validation({**state, **direct})
    preflight = graph.node_orchestrator_sa_preflight_review({
        **state, **direct, **workflow})
    routed = {**state, **direct, **workflow, **preflight}
    upstream = [row for row in preflight["sa_revision_requests"]
                if row["agent"] != PHARMACY_AGENT]
    assert [(row["agent"], row["finding_id"]) for row in upstream] == [
        ("primary-oncology-specialist", "source_identity"),
        ("imaging-specialist", "image_fact"),
    ]
    assert all(row["request_origin"] == "graph" for row in upstream)

    prepared = graph.node_prepare_sa_revisions(routed)
    marker = prepared["sa_revision_dispatch"]
    assert marker["request_sha256"] == graph._sa_revision_requests_digest(
        marker["requests"], marker["target_source_revisions"])
    dispatched = {**routed, **prepared}
    if pharmacy_revision == 1:
        assert prepared["sa_revision_count"] == 1
        assert prepared["sa_revision_requests"] == []
        assert marker["authorized"] is False
        assert graph.dispatch_sa_revisions(dispatched) == graph.END
        return

    assert prepared["sa_revision_count"] == 1
    assert any(row["agent"] == PHARMACY_AGENT for row in marker["requests"])
    sends = graph.dispatch_sa_revisions(dispatched)
    assert [send.arg["agent_name"] for send in sends] == [
        "primary-oncology-specialist", "imaging-specialist"]
    assert all(send.arg["source_revision"] == 1 for send in sends)

    repeated = graph.node_prepare_sa_revisions(dispatched)
    assert repeated.get("sa_revision_count", dispatched["sa_revision_count"]) == 1
    repeated_sends = graph.dispatch_sa_revisions({**dispatched, **repeated})
    assert [send.arg["agent_name"] for send in repeated_sends] == [
        "primary-oncology-specialist", "imaging-specialist"]


@pytest.mark.parametrize("invalid_options", ["missing", "duplicate", "invalid_container"])
def test_stable_source_identity_early_return_preserves_independent_upstream(monkeypatch, invalid_options):
    import core.v9_orchestrator_graph as graph

    rows = _stable_fixture_records(revision=0)
    options = rows[0]["output"]["systemic_assessment"]["systemic_options"]
    if invalid_options == "missing":
        options[0].pop("option_id")
    elif invalid_options == "duplicate":
        options.append({**options[0], "title": "duplicate identity"})
    else:
        rows[0]["output"]["systemic_assessment"]["systemic_options"] = {"invalid": True}
    imaging = {
        "agent": "imaging-specialist", "finding_id": "image_fact",
        "reason": "Independent image repair", "instruction": "Correct the image fact",
        "severity": "clinical_audit", "target_field": "imaging_assessment",
        "acceptance_checks": [],
    }
    pharmacy = {
        "agent": PHARMACY_AGENT, "finding_id": "pharmacy_current_findings",
        "reason": "Defer pharmacy", "instruction": "Wait for corrected sources",
        "severity": "clinical_audit", "target_field": "pharmacy_assessment",
        "acceptance_checks": [],
    }
    state = {
        "patient_input": "", "run_contract_context": _stable_only_context(),
        "sa_outputs": rows, "evidence_receipts": [], "sa_revision_tasks": {},
        "workflow_validation": {"status": "clear", "findings": []},
        "sa_revision_requests": [imaging, pharmacy], "sa_revision_count": 0,
        "sa_base_revision_count": 0,
    }
    validation = graph._current_pharmacy_findings(state)
    deterministic = graph._workflow_source_repair_requests(validation)
    assert len(deterministic) == 1
    stale_primary = {
        **deterministic[0], "reason": "stale instruction", "instruction": "stale instruction",
        "severity": "clinical_audit",
    }
    state["sa_revision_requests"].insert(0, stale_primary)
    monkeypatch.setattr(graph, "call_specialist", lambda *args, **kwargs: pytest.fail(
        "source identity errors must not generate pharmacy during upstream repair"))

    direct = graph.node_pharmacy_review(state)
    assert [(row["agent"], row["finding_id"]) for row in direct["sa_revision_requests"]] == [
        ("primary-oncology-specialist", deterministic[0]["finding_id"]),
        ("imaging-specialist", "image_fact"),
    ]
    assert direct["sa_revision_requests"][0]["instruction"] == deterministic[0]["instruction"]
    assert direct["sa_revision_requests"][0]["reason"] == deterministic[0]["reason"]
    assert all(row["request_origin"] == "graph" for row in direct["sa_revision_requests"])
    assert any(task["owner"] == "imaging-specialist"
               for task in direct["sa_revision_tasks"].values())

    workflow = graph.node_workflow_validation({**state, **direct})
    preflight = graph.node_orchestrator_sa_preflight_review({**state, **direct, **workflow})
    routed = {**state, **direct, **workflow, **preflight}
    assert any(row["agent"] == "imaging-specialist" for row in preflight["sa_revision_requests"])
    prepared = graph.node_prepare_sa_revisions(routed)
    sends = graph.dispatch_sa_revisions({**routed, **prepared})
    assert [send.arg["agent_name"] for send in sends] == [
        "primary-oncology-specialist", "imaging-specialist"]
    assert prepared["sa_revision_count"] == 1
    assert all(row["agent"] != PHARMACY_AGENT
               for row in prepared["sa_revision_dispatch"]["requests"])


def test_stable_resolved_upstream_request_cannot_regenerate_after_review(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from core.revision_tracking import apply_audit_resolutions
    from core.revision_review import submitted_review_is_current
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import source_context

    rows = _stable_fixture_records(revision=0)
    request = {
        "agent": "primary-oncology-specialist", "finding_id": "source_identity",
        "reason": "Repair upstream once", "instruction": "Submit corrected source",
        "severity": "clinical_audit", "target_field": "systemic_assessment",
        "acceptance_checks": [],
    }
    state = {
        "patient_input": "", "run_contract_context": _stable_only_context(),
        "sa_outputs": rows, "evidence_receipts": [], "sa_revision_tasks": {},
        "workflow_validation": {"status": "clear", "findings": []},
        "sa_revision_requests": [request], "sa_revision_count": 0,
        "sa_base_revision_count": 0,
    }
    prepared = graph.node_prepare_sa_revisions(state)
    state.update(prepared)
    sends = graph.dispatch_sa_revisions(state)
    assert [send.arg["agent_name"] for send in sends] == ["primary-oncology-specialist"]
    primary = next(row for row in graph._latest_sa_outputs(state["sa_outputs"])
                   if row["agent"] == "primary-oncology-specialist")
    revision = sends[0].arg["source_revision"]
    primary = {
        **primary, "source_revision": revision,
        "output_id": primary["output_id"].rsplit("/", 1)[0] + "/" + str(revision),
    }
    state["sa_outputs"] = [*state["sa_outputs"], primary]
    state.update(graph.aggregate_sa_revisions(state))
    state.update(graph.node_sa_completion_gate(state))
    state["sa_revision_tasks"] = apply_audit_resolutions(
        state["sa_revision_tasks"], [{
            "owner": request["agent"], "finding_id": request["finding_id"],
            "status": "resolved", "rationale": "Exact corrected Output reviewed",
        }])
    identity = {
        "owner": request["agent"], "finding_id": request["finding_id"],
        "checked_output_id": primary["output_id"], "checked_revision": revision,
    }
    state["audit_result"] = {"submitted_revision_review": {
        "status": "complete", "errors": [], "reviewed_submission_identities": [identity],
        "revision_resolutions": [{**identity, "status": "resolved",
                                  "rationale": "Exact corrected Output reviewed"}],
    }}

    pharmacy = next(row for row in graph._latest_sa_outputs(state["sa_outputs"])
                    if row["agent"] == PHARMACY_AGENT)
    pharmacy["source_revision"] = 1
    pharmacy["output_id"] = "test/pharmacy/1"
    source_hash = source_context(graph._latest_sa_outputs(state["sa_outputs"]), "")[
        "source_context_sha256"]
    pharmacy["review_context_sha256"] = source_hash
    pharmacy["output"]["pharmacy_assessment"]["source_context_sha256"] = source_hash
    state["sa_revision_requests"] = [{**request, "request_origin": "graph"}]
    state["sa_revision_dispatch"] = None
    state["sa_revision_count"] = 1
    state["sa_base_revision_count"] = 1
    assert submitted_review_is_current(state)
    assert graph.route_after_submitted_revision_review(state) == "node_pharmacy_review"

    class EmptyReview:
        def with_structured_output(self, schema):
            return self

        def invoke(self, messages):
            return graph.SAEvidenceReviewDecision(
                rationale="The closed upstream request needs no revision", revision_requests=[])

    monkeypatch.setattr(graph, "get_brain_client_langchain", lambda: EmptyReview())
    monkeypatch.setattr(graph, "call_specialist", lambda *args, **kwargs: pytest.fail(
        "a resolved exact upstream Output must not be generated again"))
    direct = graph.node_pharmacy_review(state)
    assert direct["sa_revision_requests"] == []
    workflow = graph.node_workflow_validation({**state, **direct})
    preflight = graph.node_orchestrator_sa_preflight_review({**state, **direct, **workflow})
    routed = {**state, **direct, **workflow, **preflight}
    assert routed["sa_revision_requests"] == []
    prepared = graph.node_prepare_sa_revisions(routed)
    assert prepared["sa_revision_count"] == 1
    assert prepared["sa_base_revision_count"] == 1
    assert graph.dispatch_sa_revisions({**routed, **prepared}) == graph.END
    assert routed["sa_revision_tasks"][
        "primary-oncology-specialist:source_identity"]["status"] == "resolved"


def test_same_output_fresh_mechanical_binding_remains_live_through_dispatch(monkeypatch):
    import core.v9_orchestrator_graph as graph

    rows = _stable_fixture_records(revision=0)
    primary = next(row for row in rows if row["agent"] == "primary-oncology-specialist")
    primary["binding_findings"] = [{
        "claim_id": "cl_fresh", "reason": "unknown_or_ambiguous_run_handle",
        "recovery": "Bind the actual current receipt", "source_handle": "invalid",
    }]
    request = {
        "agent": "primary-oncology-specialist", "finding_id": "binding_cl_fresh",
        "reason": "Fresh binding observation", "instruction": "Bind the actual current receipt",
        "severity": "hard", "target_field": "cl_fresh",
        "acceptance_checks": [{"kind": "bound_claims", "path": "", "claim_ids": ["cl_fresh"]}],
    }
    task = {
        "owner": request["agent"], "finding_id": request["finding_id"],
        "status": "resolved", "closure_policy": "mechanical_absence",
        "baseline_revision": 0, "checked_revision": 0,
        "checked_output_id": primary["output_id"], "target_field": "cl_fresh",
        "description": request["reason"], "required_action": request["instruction"],
        "acceptance_checks": request["acceptance_checks"],
        "clinical_review": {"status": "resolved", "rationale": "Previously absent",
                            "checked_output_id": primary["output_id"], "checked_revision": 0},
    }
    state = {
        "patient_input": "", "run_contract_context": _stable_only_context(),
        "sa_outputs": rows, "evidence_receipts": [],
        "sa_revision_tasks": {"primary-oncology-specialist:binding_cl_fresh": task},
        "workflow_validation": {"status": "clear", "findings": []},
        "sa_revision_requests": [request], "sa_revision_count": 0,
        "sa_base_revision_count": 0,
    }

    class EmptyReview:
        def with_structured_output(self, schema):
            return self

        def invoke(self, messages):
            return graph.SAEvidenceReviewDecision(
                rationale="No additional model-requested revision", revision_requests=[])

    monkeypatch.setattr(graph, "get_brain_client_langchain", lambda: EmptyReview())
    monkeypatch.setattr(graph, "call_specialist", lambda *args, **kwargs: pytest.fail(
        "dispatch construction must not execute a specialist"))
    direct = graph.node_pharmacy_review(state)
    assert [row["finding_id"] for row in direct["sa_revision_requests"]] == ["binding_cl_fresh"]
    reopened = direct["sa_revision_tasks"]["primary-oncology-specialist:binding_cl_fresh"]
    assert reopened["status"] == "unresolved"
    assert reopened["current_workflow_finding_present"] is True
    workflow = graph.node_workflow_validation({**state, **direct})
    preflight = graph.node_orchestrator_sa_preflight_review({**state, **direct, **workflow})
    routed = {**state, **direct, **workflow, **preflight}
    prepared = graph.node_prepare_sa_revisions(routed)
    sends = graph.dispatch_sa_revisions({**routed, **prepared})
    assert [send.arg["agent_name"] for send in sends] == ["primary-oncology-specialist"]
    assert prepared["sa_revision_count"] == 1


@pytest.mark.parametrize("mode", ["stable_v1", "legacy"])
def test_old_pharmacy_aggregate_cannot_close_fresh_member(mode):
    import core.v9_orchestrator_graph as graph
    from tests.unit.test_local_pharmacy_patch import fixture

    context, store, _, record = fixture()
    context["pharmacy_execution_mode"] = mode
    if mode == "stable_v1":
        record["source_revision"] = 0
        record["output_id"] = "synthetic/oncology-pharmacy-specialist/0"
    record["binding_findings"] = [{
        "claim_id": "ph_1", "reason": "unknown_or_ambiguous_run_handle",
        "recovery": "Bind the actual read receipt", "source_handle": "invalid",
    }]
    aggregate_key = f"{PHARMACY_AGENT}:pharmacy_current_findings"
    state = {
        "patient_input": "synthetic", "run_contract_context": context,
        "sa_outputs": [record], "evidence_receipts": store.rows(),
        "workflow_validation": {"status": "clear", "findings": []},
        "sa_revision_tasks": {aggregate_key: {
            "owner": PHARMACY_AGENT, "finding_id": "pharmacy_current_findings",
            "status": "resolved", "checked_output_id": record["output_id"],
            "checked_revision": record["source_revision"],
            "clinical_review": {"status": "resolved", "rationale": "Old aggregate only"},
        }},
        "sa_revision_requests": [], "sa_revision_count": 0, "sa_base_revision_count": 0,
    }
    request = graph._current_pharmacy_repair_request(state)
    assert request["finding_id"] == "pharmacy_current_findings"
    assert not graph._closed_current_revision_request(state, request)
    state["sa_revision_requests"] = [request]
    state["sa_revision_tasks"] = graph.prepare_tasks(state, [record])
    member = state["sa_revision_tasks"][f"{PHARMACY_AGENT}:binding_ph_1"]
    assert member["status"] == "pending"
    assert state["sa_revision_tasks"][aggregate_key] is None

    preflight = graph.node_orchestrator_sa_preflight_review(state)
    routed = {**state, **preflight}
    if mode == "legacy":
        assert routed["sa_revision_requests"] == []
        assert graph.route_after_orchestrator_sa_preflight_review(
            routed) == "node_local_pharmacy_evidence_patch"
        assert graph.dispatch_sa_revisions(routed) == "node_local_pharmacy_evidence_patch"
        return

    assert [row["finding_id"] for row in routed["sa_revision_requests"]] == [
        "pharmacy_current_findings"]
    prepared = graph.node_prepare_sa_revisions(routed)
    sends = graph.dispatch_sa_revisions({**routed, **prepared})
    assert [send.arg["agent_name"] for send in sends] == [PHARMACY_AGENT]
    assert sends[0].arg["source_revision"] == 1
    assert prepared["sa_revision_count"] == 1


def test_fresh_resolved_binding_still_reopens_to_legacy_local_patch():
    import core.v9_orchestrator_graph as graph
    from tests.unit.test_local_pharmacy_patch import fixture

    context, store, _, record = fixture()
    record["binding_findings"] = [{
        "claim_id": "ph_1", "reason": "unknown_or_ambiguous_run_handle",
        "recovery": "Bind the actual read receipt", "source_handle": "Eunknown",
    }]
    key = f"{PHARMACY_AGENT}:binding_ph_1"
    request = {
        "agent": PHARMACY_AGENT, "finding_id": "binding_ph_1",
        "reason": "Fresh same-output binding", "instruction": "Bind the actual read receipt",
        "severity": "hard", "target_field": "ph_1",
        "acceptance_checks": [{"kind": "bound_claims", "path": "", "claim_ids": ["ph_1"]}],
    }
    task = {
        "owner": PHARMACY_AGENT, "finding_id": "binding_ph_1",
        "status": "resolved", "closure_policy": "mechanical_absence",
        "baseline_revision": 2, "checked_revision": record["source_revision"],
        "checked_output_id": record["output_id"], "target_field": "ph_1",
        "description": request["reason"], "required_action": request["instruction"],
        "acceptance_checks": request["acceptance_checks"],
        "clinical_review": {"status": "resolved", "rationale": "Previously clear"},
    }
    state = {
        "patient_input": "synthetic", "run_contract_context": context,
        "sa_outputs": [record], "evidence_receipts": store.rows(),
        "sa_revision_tasks": {key: task}, "sa_revision_requests": [request],
        "workflow_validation": {"status": "clear", "findings": []},
        "sa_revision_count": 0, "sa_base_revision_count": 0,
    }
    assert not graph._closed_current_revision_request(state, request)
    workflow = graph.node_workflow_validation(state)
    assert workflow["sa_revision_tasks"][key]["status"] == "unresolved"
    preflight = graph.node_orchestrator_sa_preflight_review({**state, **workflow})
    routed = {**state, **workflow, **preflight}
    assert routed["sa_revision_requests"] == []
    assert graph.route_after_orchestrator_sa_preflight_review(
        routed) == "node_local_pharmacy_evidence_patch"
    assert graph.dispatch_sa_revisions(routed) == "node_local_pharmacy_evidence_patch"


@pytest.mark.parametrize("mode", ["stable_v1", "legacy"])
@pytest.mark.parametrize("include_imaging", [False, True])
def test_resume_preserves_fresh_mechanical_upstream_before_deferred_pharmacy(mode, include_imaging):
    import core.v9_orchestrator_graph as graph

    rows = _stable_fixture_records(revision=0)
    primary = next(row for row in rows if row["agent"] == "primary-oncology-specialist")
    primary["source_revision"] = 1
    primary["output_id"] = "test/primary/1"
    primary["binding_findings"] = [{
        "claim_id": "cl_defer", "reason": "unknown_or_ambiguous_run_handle",
        "recovery": "Bind the actual current receipt", "source_handle": "invalid",
    }]
    pharmacy = next(row for row in rows if row["agent"] == PHARMACY_AGENT)
    source_hash = graph.pharmacy_source_context(rows, "")["source_context_sha256"]
    pharmacy["review_context_sha256"] = source_hash
    pharmacy["output"]["pharmacy_assessment"]["source_context_sha256"] = source_hash
    primary_request = {
        "agent": "primary-oncology-specialist", "finding_id": "binding_cl_defer",
        "reason": "Fresh current binding", "instruction": "Bind the actual current receipt",
        "severity": "hard", "target_field": "cl_defer",
        "acceptance_checks": [{"kind": "bound_claims", "path": "", "claim_ids": ["cl_defer"]}],
    }
    pharmacy_request = {
        "agent": PHARMACY_AGENT, "finding_id": "pharmacy_current_findings",
        "reason": "Deferred pharmacy review", "instruction": "Review after upstream repair",
        "severity": "clinical_audit", "target_field": "pharmacy_assessment",
        "acceptance_checks": [],
    }
    requests = [primary_request, pharmacy_request]
    tasks = {
        "primary-oncology-specialist:binding_cl_defer": {
            "owner": "primary-oncology-specialist", "finding_id": "binding_cl_defer",
            "status": "resolved", "closure_policy": "mechanical_absence",
            "baseline_revision": 0, "checked_revision": 1,
            "checked_output_id": primary["output_id"], "target_field": "cl_defer",
            "description": primary_request["reason"],
            "required_action": primary_request["instruction"],
            "acceptance_checks": primary_request["acceptance_checks"],
            "clinical_review": {"status": "resolved", "rationale": "Previously clear"},
        },
        f"{PHARMACY_AGENT}:binding_ph_1": {
            "owner": PHARMACY_AGENT, "finding_id": "binding_ph_1",
            "status": "pending", "baseline_revision": 0, "target_field": "ph_1",
            "description": "Deferred member", "required_action": "Review after upstream",
            "acceptance_checks": [],
        },
    }
    if include_imaging:
        imaging_request = {
            "agent": "imaging-specialist", "finding_id": "image_fact",
            "reason": "Pending image repair", "instruction": "Correct the image fact",
            "severity": "hard", "target_field": "imaging_assessment",
            "acceptance_checks": [],
        }
        requests.insert(1, imaging_request)
        tasks["imaging-specialist:image_fact"] = {
            "owner": "imaging-specialist", "finding_id": "image_fact",
            "status": "pending", "baseline_revision": 0,
            "target_field": "imaging_assessment", "description": "Pending image repair",
            "required_action": "Correct the image fact", "acceptance_checks": [],
        }
    context = {"pharmacy_review_v1": True, "pharmacy_execution_mode": mode,
               "evidence_policy": "standard"}
    state = {
        "patient_input": "", "run_contract_context": context,
        "sa_outputs": rows, "evidence_receipts": [], "sa_revision_tasks": tasks,
        "workflow_validation": {"status": "clear", "findings": []},
        "sa_revision_requests": requests,
        "sa_revision_count": 1, "sa_base_revision_count": 1,
        "sa_reviewed_revision_count": 0, "sa_preflight_revision_count": 0,
        "sa_revision_dispatch": {
            "authorized": True, "revision_count": 1, "base_revision_count": 1,
            "reviewed_revision_count": 0, "preflight_revision_count": 0,
            "requests": requests, "request_sha256": graph._sa_revision_requests_digest(requests),
        },
        "audit_result": {"submitted_revision_review": {"status": "complete"}},
    }
    assert graph._resumable_sa_revision_requests(state) == requests
    assert graph.route_after_submitted_revision_review(state) == "node_prepare_sa_revisions"
    prepared = graph.node_prepare_sa_revisions(state)
    assert prepared["sa_revision_requests"] == requests
    assert prepared.get("sa_revision_count", state["sa_revision_count"]) == 1
    assert prepared.get("sa_base_revision_count", state["sa_base_revision_count"]) == 1
    marker = prepared["sa_revision_dispatch"]
    assert marker["request_sha256"] == graph._sa_revision_requests_digest(requests)
    assert prepared["sa_revision_tasks"][
        "primary-oncology-specialist:binding_cl_defer"]["status"] == "unresolved"
    sends = graph.dispatch_sa_revisions({**state, **prepared})
    expected = ["primary-oncology-specialist"]
    if include_imaging:
        expected.append("imaging-specialist")
    assert [send.arg["agent_name"] for send in sends] == expected
    assert sends[0].arg["source_revision"] == 2
    assert all(send.arg["agent_name"] != PHARMACY_AGENT for send in sends)


@pytest.mark.parametrize("mode", ["stable_v1", "legacy"])
def test_resume_authorizes_new_upstream_without_recharging_deferred_pharmacy(mode, monkeypatch):
    import core.v9_orchestrator_graph as graph
    from core.revision_tracking import apply_audit_resolutions

    monkeypatch.setattr(graph, "call_specialist", lambda *args, **kwargs: pytest.fail(
        "synthetic resume tests must never execute a specialist"))

    rows = _stable_fixture_records(revision=0)
    primary = next(row for row in rows if row["agent"] == "primary-oncology-specialist")
    primary["source_revision"] = 1
    primary["output_id"] = "test/primary/1"
    primary["binding_findings"] = [{
        "claim_id": "cl_post_marker", "reason": "unknown_or_ambiguous_run_handle",
        "recovery": "Bind the actual current receipt", "source_handle": "invalid",
    }]
    primary_request = {
        "agent": "primary-oncology-specialist", "finding_id": "binding_cl_post_marker",
        "reason": "Fresh post-marker binding", "instruction": "Bind the actual current receipt",
        "severity": "hard", "target_field": "cl_post_marker",
        "acceptance_checks": [{"kind": "bound_claims", "path": "", "claim_ids": ["cl_post_marker"]}],
    }
    pharmacy_request = {
        "agent": PHARMACY_AGENT, "finding_id": "pharmacy_current_findings",
        "reason": "Old deferred pharmacy authorization", "instruction": "Review after upstream",
        "severity": "clinical_audit", "target_field": "pharmacy_assessment",
        "acceptance_checks": [],
    }
    tasks = {
        "primary-oncology-specialist:binding_cl_post_marker": {
            "owner": "primary-oncology-specialist", "finding_id": "binding_cl_post_marker",
            "status": "resolved", "closure_policy": "mechanical_absence",
            "baseline_revision": 0, "checked_revision": 1,
            "checked_output_id": primary["output_id"], "target_field": "cl_post_marker",
            "description": primary_request["reason"],
            "required_action": primary_request["instruction"],
            "acceptance_checks": primary_request["acceptance_checks"],
            "clinical_review": {"status": "resolved", "rationale": "Previously clear"},
        },
        f"{PHARMACY_AGENT}:binding_ph_1": {
            "owner": PHARMACY_AGENT, "finding_id": "binding_ph_1",
            "status": "pending", "baseline_revision": 0, "target_field": "ph_1",
            "description": "Deferred member", "required_action": "Review after upstream",
            "acceptance_checks": [],
        },
    }
    context = {"pharmacy_review_v1": True, "pharmacy_execution_mode": mode,
               "evidence_policy": "standard"}
    state = {
        "patient_input": "", "run_contract_context": context,
        "sa_outputs": rows, "evidence_receipts": [], "sa_revision_tasks": tasks,
        "workflow_validation": {"status": "clear", "findings": []},
        "sa_revision_requests": [primary_request],
        "sa_revision_count": 1, "sa_base_revision_count": 1,
        "sa_reviewed_revision_count": 0, "sa_preflight_revision_count": 0,
        "sa_revision_dispatch": {
            "authorized": True, "revision_count": 1, "base_revision_count": 1,
            "reviewed_revision_count": 0, "preflight_revision_count": 0,
            "requests": [pharmacy_request],
            "request_sha256": graph._sa_revision_requests_digest([pharmacy_request]),
        },
        "audit_result": {"submitted_revision_review": {"status": "complete"}},
    }
    assert graph._resumable_sa_revision_requests(state) == [pharmacy_request]
    if mode == "stable_v1":
        direct = graph.node_pharmacy_review(state)
        assert [row["finding_id"] for row in direct["sa_revision_requests"]] == [
            "binding_cl_post_marker"]
        workflow = graph.node_workflow_validation({**state, **direct})
        preflight = graph.node_orchestrator_sa_preflight_review({**state, **direct, **workflow})
        routed = {**state, **direct, **workflow, **preflight}
        authorized_primary = direct["sa_revision_requests"][0]
    else:
        routed = dict(state)
        authorized_primary = primary_request
    assert graph._resumable_sa_revision_requests(routed) == [pharmacy_request]

    prepared = graph.node_prepare_sa_revisions(routed)
    assert prepared["sa_revision_count"] == 2
    assert prepared["sa_base_revision_count"] == 2
    expected_requests = [authorized_primary, pharmacy_request]
    assert prepared["sa_revision_requests"] == expected_requests
    marker = prepared["sa_revision_dispatch"]
    assert marker["requests"] == expected_requests
    assert marker["request_sha256"] == graph._sa_revision_requests_digest(
        expected_requests, marker["target_source_revisions"])
    state.update(prepared)
    sends = graph.dispatch_sa_revisions(state)
    assert [send.arg["agent_name"] for send in sends] == ["primary-oncology-specialist"]
    assert sends[0].arg["source_revision"] == 2

    revised_primary = {
        **primary, "source_revision": 2, "output_id": "test/primary/2",
        "binding_findings": [],
    }
    state["sa_outputs"] = [*state["sa_outputs"], revised_primary]
    state.update(graph.aggregate_sa_revisions(state))
    primary_key = "primary-oncology-specialist:binding_cl_post_marker"
    state["sa_revision_tasks"][primary_key] = {
        **state["sa_revision_tasks"][primary_key],
        "status": "awaiting_clinical_review",
        "checked_output_id": revised_primary["output_id"], "checked_revision": 2,
        "current_workflow_finding_present": False,
    }
    state["sa_revision_tasks"] = apply_audit_resolutions(
        state["sa_revision_tasks"], [{
            "owner": "primary-oncology-specialist", "finding_id": "binding_cl_post_marker",
            "status": "resolved", "rationale": "Exact corrected Output reviewed",
        }])
    assert graph._resumable_sa_revision_requests(state) == [pharmacy_request]
    resumed = graph.node_prepare_sa_revisions(state)
    assert resumed["sa_revision_requests"] == [pharmacy_request]
    assert resumed.get("sa_revision_count", state["sa_revision_count"]) == 2
    assert resumed.get("sa_base_revision_count", state["sa_base_revision_count"]) == 2
    assert resumed["sa_revision_dispatch"]["request_sha256"] == \
        graph._sa_revision_requests_digest(
            [pharmacy_request], resumed["sa_revision_dispatch"]["target_source_revisions"])
    pharmacy_sends = graph.dispatch_sa_revisions({**state, **resumed})
    assert [send.arg["agent_name"] for send in pharmacy_sends] == [PHARMACY_AGENT]
    assert pharmacy_sends[0].arg["source_revision"] == 1


@pytest.mark.parametrize("mode", ["stable_v1", "legacy"])
@pytest.mark.parametrize("task_status", ["pending", "resolved"])
def test_unauthorized_upstream_blocks_every_repeated_pharmacy_resume(mode, task_status):
    import core.v9_orchestrator_graph as graph

    rows = _stable_fixture_records(revision=0)
    primary = next(row for row in rows if row["agent"] == "primary-oncology-specialist")
    primary["source_revision"] = 1
    primary["output_id"] = "test/primary/1"
    primary["binding_findings"] = [{
        "claim_id": "cl_blocked", "reason": "unknown_or_ambiguous_run_handle",
        "recovery": "Bind the actual current receipt", "source_handle": "invalid",
    }]
    primary_request = {
        "agent": "primary-oncology-specialist", "finding_id": "binding_cl_blocked",
        "reason": "Fresh post-marker binding", "instruction": "Bind the actual current receipt",
        "severity": "hard", "target_field": "cl_blocked",
        "acceptance_checks": [{"kind": "bound_claims", "path": "", "claim_ids": ["cl_blocked"]}],
    }
    pharmacy_request = {
        "agent": PHARMACY_AGENT, "finding_id": "pharmacy_current_findings",
        "reason": "Old deferred pharmacy authorization", "instruction": "Review after upstream",
        "severity": "clinical_audit", "target_field": "pharmacy_assessment",
        "acceptance_checks": [],
    }
    primary_task = {
        "owner": "primary-oncology-specialist", "finding_id": "binding_cl_blocked",
        "status": task_status, "baseline_revision": 0, "target_field": "cl_blocked",
        "description": primary_request["reason"],
        "required_action": primary_request["instruction"],
        "acceptance_checks": primary_request["acceptance_checks"],
    }
    if task_status == "resolved":
        primary_task.update(
            closure_policy="mechanical_absence", checked_revision=1,
            checked_output_id=primary["output_id"],
            clinical_review={"status": "resolved", "rationale": "Previously clear"},
        )
    state = {
        "patient_input": "",
        "run_contract_context": {
            "pharmacy_review_v1": True, "pharmacy_execution_mode": mode,
            "evidence_policy": "standard",
        },
        "sa_outputs": rows, "evidence_receipts": [],
        "sa_revision_tasks": {
            "primary-oncology-specialist:binding_cl_blocked": primary_task,
            f"{PHARMACY_AGENT}:binding_ph_1": {
                "owner": PHARMACY_AGENT, "finding_id": "binding_ph_1",
                "status": "pending", "baseline_revision": 0, "target_field": "ph_1",
                "description": "Deferred member", "required_action": "Review after upstream",
                "acceptance_checks": [],
            },
        },
        "workflow_validation": {"status": "clear", "findings": []},
        "sa_revision_requests": [primary_request],
        "sa_revision_count": 2, "sa_base_revision_count": 2,
        "sa_reviewed_revision_count": 0, "sa_preflight_revision_count": 0,
        "sa_revision_dispatch": {
            "authorized": True, "revision_count": 2, "base_revision_count": 2,
            "reviewed_revision_count": 0, "preflight_revision_count": 0,
            "requests": [pharmacy_request],
            "request_sha256": graph._sa_revision_requests_digest([pharmacy_request]),
        },
        "audit_result": {"submitted_revision_review": {"status": "complete"}},
    }

    blocked_once = graph.node_prepare_sa_revisions(state)
    assert blocked_once["sa_revision_requests"] == []
    assert [row["finding_id"] for row in
            blocked_once["sa_revision_dispatch"]["blocked_upstream_requests"]] == [
                "binding_cl_blocked"]
    expected_route = (graph.END if mode == "stable_v1"
                      else "node_local_pharmacy_evidence_patch")
    assert graph.dispatch_sa_revisions({**state, **blocked_once}) == expected_route

    blocked_twice = graph.node_prepare_sa_revisions({**state, **blocked_once})
    assert blocked_twice["sa_revision_requests"] == []
    assert [row["finding_id"] for row in
            blocked_twice["sa_revision_dispatch"]["blocked_upstream_requests"]] == [
                "binding_cl_blocked"]
    assert graph.dispatch_sa_revisions(
        {**state, **blocked_once, **blocked_twice}) == expected_route
    assert blocked_twice.get("sa_revision_count", state["sa_revision_count"]) == 2
    assert blocked_twice.get("sa_base_revision_count", state["sa_base_revision_count"]) == 2

    pharmacy = next(row for row in graph._latest_sa_outputs(rows)
                    if row["agent"] == PHARMACY_AGENT)
    pharmacy_key = f"{PHARMACY_AGENT}:binding_ph_1"
    no_remainder_state = {
        **state, **blocked_twice,
        "sa_revision_tasks": {
            **state["sa_revision_tasks"],
            pharmacy_key: {
                **state["sa_revision_tasks"][pharmacy_key],
                "status": "resolved",
                "checked_output_id": pharmacy["output_id"],
                "checked_revision": pharmacy["source_revision"],
            },
        },
    }
    assert graph._resumable_sa_revision_requests(no_remainder_state) == []
    blocked_without_remainder = graph.node_prepare_sa_revisions(no_remainder_state)
    assert blocked_without_remainder["sa_revision_requests"] == []
    assert [row["finding_id"] for row in blocked_without_remainder[
        "sa_revision_dispatch"]["blocked_upstream_requests"]] == ["binding_cl_blocked"]

    recovered = graph.node_prepare_sa_revisions({
        **no_remainder_state, **blocked_without_remainder,
        "pharmacy_execution_recovery": {"extra_revision_budget": 1},
    })
    assert [row["finding_id"] for row in recovered["sa_revision_requests"]] == [
        "binding_cl_blocked"]
    sends = graph.dispatch_sa_revisions({
        **no_remainder_state, **blocked_without_remainder, **recovered})
    assert [send.arg["agent_name"] for send in sends] == ["primary-oncology-specialist"]
    assert recovered["sa_revision_count"] == 3
    assert recovered["sa_base_revision_count"] == 3



def _r22_rejected_candidate(patient):
    quotes = {
        "ph_01": '原文："于2023-2-15起行六线第1-3周期治疗，具体方案为阿帕替尼250mg qd+卡瑞利珠单抗200mg d1 q3w+替莫唑胺240mg d1-5 q4w…末次化疗结束时间2023-4-16。"未提及该线是否继续。',
        "ph_02": '原文："第3周期化疗后IV度中性粒细胞、血小板减少，并出现鼻衄"；"化疗后出现粒缺性发热及IV度血小板下降"；"考虑患者三线4周期化疗，多次出现重度骨髓抑制，故停化疗。"',
        "ph_03": '原文："2022-8-30晚患者突发癫痫，就诊于我院急诊，予左乙拉西坦抗癫痫治疗。"',
        "ph_04": '原文："建议患者行BRAC1/2基因及PD-L1检测，患者拒绝"；"患者出现III度消化道反应。且患者极力拒绝化疗。"',
        "ph_05": '原文："左额开颅术后改变，骨板下信号混杂，增强扫描显示左额脑膜强化…多发斑块状或小圆形轻度强化影…幕上脑室扩大，中线结构居中，部分脑沟紊乱"。',
        "ph_06": '原文："复查头部MRI可见新发病灶，考虑颅内再次进展，患者于外院放疗科就诊后，回馈无法行全脑放疗"。',
        "ph_16": '原文："治疗期间出现I级腹泻，II度恶心呕吐，对症治疗后好转。"',
    }
    return {
        "pharmacy_assessment": {
            "medication_reconciliation": [], "evidence_support_matrix": [],
            "evidence_obligations": [{
                "obligation_id": "P-04", "option_ids": ["opt_continue_current"],
                "drug_or_regimen": "apatinib", "purpose": "safety",
                "explanation": "No matching execution is present in this synthetic replay.",
            }, {
                "obligation_id": "P-05", "option_ids": ["opt_continue_current"],
                "drug_or_regimen": "camrelizumab", "purpose": "implementation",
                "explanation": "No matching execution is present in this synthetic replay.",
            }],
        },
        "pharmacy_citations": [{
            "claim_id": claim_id, "claim": "Synthetic patient observation",
            "citation": "Patient record", "source_core_summary": quote,
            "evidence_level": "N/A", "claim_type": "patient_observation",
            "citation_type": "patient_record",
        } for claim_id, quote in quotes.items()],
    }


def _r22_patient():
    return """2022-8-30晚患者突发癫痫，就诊于我院急诊，予左乙拉西坦抗癫痫治疗。
于2023-2-15起行六线第1-3周期治疗，具体方案为阿帕替尼250mg qd+卡瑞利珠单抗200mg d1 q3w+替莫唑胺240mg d1-5 q4w，末次化疗结束时间2023-4-16。
第3周期化疗后IV度中性粒细胞、血小板减少，并出现鼻衄。化疗后出现粒缺性发热及IV度血小板下降。考虑患者三线4周期化疗，多次出现重度骨髓抑制，故停化疗。
建议患者行BRAC1/2基因及PD-L1检测，患者拒绝。患者出现III度消化道反应。且患者极力拒绝化疗。
左额开颅术后改变，骨板下信号混杂，增强扫描显示左额脑膜强化，多发斑块状或小圆形轻度强化影，幕上脑室扩大，中线结构居中，部分脑沟紊乱。
复查头部MRI可见新发病灶，考虑颅内再次进展，患者于外院放疗科就诊后，回馈无法行全脑放疗。
治疗期间出现I级腹泻，II度恶心呕吐，对症治疗后好转。"""


def test_r22_rejected_candidate_findings_join_the_first_stable_revision(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from core.schema_repair import SchemaContractValidationError
    from schemas.v6_expert_schemas import OncologyPharmacyOutput
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import pharmacy_candidate_findings

    patient = _r22_patient()
    context = _stable_only_context()
    options = [{"option_id": "opt_continue_current", "components": [
        {"drug_name": "apatinib", "route": "oral"},
        {"drug_name": "camrelizumab", "route": "intravenous"},
    ]}]
    candidate = _r22_rejected_candidate(patient)
    monkeypatch.setattr(graph, "_complete_targeted_pharmacy_fields", lambda *args: candidate)
    monkeypatch.setattr(graph, "build_evidence_workset", lambda messages: {
        "sources": [{"reads": [{"evidence_handle": "er_actual_read"}]}],
    })
    with pytest.raises(SchemaContractValidationError) as rejected:
        graph._run_bounded_clinical_structured_completion(
            object(), "pharmacy", PHARMACY_AGENT, OncologyPharmacyOutput, patient,
            {"is_revision": False, "review_source_options": options}, [], [], False,
            "", "", candidate, None)
    assert rejected.value.repair_candidate is candidate
    findings = pharmacy_candidate_findings(
        rejected.value.repair_candidate, patient, upstream_outputs=[],
        source_options=options, receipts=[], context=context,
        pharmacy_scope=f"synthetic/{PHARMACY_AGENT}")
    expected = {
        "pharmacy_citations.ph_01", "pharmacy_citations.ph_02",
        "pharmacy_citations.ph_04", "pharmacy_citations.ph_05",
        "evidence_obligations.P-04", "evidence_obligations.P-05",
    }
    assert {row["location"] for row in findings} == expected
    assert not any(row["location"] in {
        "pharmacy_citations.ph_03", "pharmacy_citations.ph_06",
        "pharmacy_citations.ph_16",
    } for row in findings)

    record = {
        "agent": PHARMACY_AGENT, "output_id": f"synthetic/{PHARMACY_AGENT}/0",
        "source_revision": 0, "status": "failed", "extraction_method": "raw_text",
        "error_type": "PharmacyContractValidationError", "error_message": "r22 dose schema error",
        "output": {"raw_text": "candidate was preserved separately"},
        "candidate_findings": findings, "binding_findings": [],
    }
    state = {
        "patient_input": patient, "run_contract_context": context,
        "sa_outputs": [record], "evidence_receipts": [], "sa_revision_tasks": {},
        "workflow_validation": {"status": "clear", "findings": []},
        "sa_revision_requests": [], "sa_revision_count": 0, "sa_base_revision_count": 0,
    }
    workflow = graph.node_workflow_validation(state)
    assert expected <= {row["location"] for row in workflow["workflow_validation"]["findings"]}
    request = {
        "agent": PHARMACY_AGENT, "reason": record["error_message"],
        "instruction": "Correct the r22 schema error and every accompanying candidate finding.",
        "severity": "hard",
    }
    prepared = graph.node_prepare_sa_revisions({
        **state, **workflow, "sa_revision_requests": [request],
    })
    task_targets = {
        row.get("target_field") for row in prepared["sa_revision_tasks"].values()
        if row.get("owner") == PHARMACY_AGENT
    }
    assert expected <= task_targets
    sends = graph.dispatch_sa_revisions({**state, **workflow, **prepared})
    assert len(sends) == 1
    assert sends[0].arg["source_revision"] == 1
    assert expected <= {row.get("target_field") for row in sends[0].arg["revision_tasks"]}


def test_r22_candidate_preflight_skips_missing_finding_ids():
    from types import SimpleNamespace
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import (
        _patient_record_quote_finding, _unattempted_obligation_finding,
    )

    for claim_id in (None, "", "  "):
        assert _patient_record_quote_finding({
            "claim_id": claim_id, "source_core_summary": "...",
            "evidence_level": "N/A", "claim_type": "patient_observation",
            "citation_type": "patient_record",
        }, _r22_patient()) is None
        assert _unattempted_obligation_finding(SimpleNamespace(
            obligation_id=claim_id, status="not_attempted")) is None


def test_r22_candidate_preflight_keeps_quotes_when_obligations_cannot_hydrate():
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import pharmacy_candidate_findings

    patient = _r22_patient()
    candidate = _r22_rejected_candidate(patient)
    candidate["pharmacy_assessment"]["evidence_obligations"][0]["option_ids"] = [
        "option_not_in_source"]
    findings = pharmacy_candidate_findings(
        candidate, patient, upstream_outputs=[], source_options=[{
            "option_id": "opt_continue_current", "components": [
                {"drug_name": "apatinib", "route": "oral"},
                {"drug_name": "camrelizumab", "route": "intravenous"},
            ],
        }], receipts=[], context=_stable_only_context(),
        pharmacy_scope=f"synthetic/{PHARMACY_AGENT}")

    assert {row["location"] for row in findings} == {
        "pharmacy_citations.ph_01", "pharmacy_citations.ph_02",
        "pharmacy_citations.ph_04", "pharmacy_citations.ph_05",
        "evidence_obligations.P-05",
    }


def test_r22_malformed_obligations_do_not_crash_candidate_preflight():
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import pharmacy_candidate_findings

    patient = _r22_patient()
    options = [{"option_id": "opt_continue_current", "components": [
        {"drug_name": "apatinib", "route": "oral"},
        {"drug_name": "camrelizumab", "route": "intravenous"},
    ]}]
    for malformed in ([None], {"P-04": {"option_ids": []}}, "not-a-list"):
        candidate = _r22_rejected_candidate(patient)
        candidate["pharmacy_assessment"]["evidence_obligations"] = malformed
        findings = pharmacy_candidate_findings(
            candidate, patient, upstream_outputs=[], source_options=options,
            receipts=[], context=_stable_only_context(),
            pharmacy_scope=f"synthetic/{PHARMACY_AGENT}")
        assert {row["location"] for row in findings} == {
            "pharmacy_citations.ph_01", "pharmacy_citations.ph_02",
            "pharmacy_citations.ph_04", "pharmacy_citations.ph_05",
        }


def test_r22_malformed_rows_survive_binding_and_workflow_validation():
    import core.v9_orchestrator_graph as graph
    from core.evidence_receipts import bind_claim_receipts
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import pharmacy_candidate_findings

    patient = _r22_patient()
    options = [{"option_id": "opt_continue_current", "components": [
        {"drug_name": "apatinib", "route": "oral"},
    ]}]
    context = _stable_only_context()
    binding = bind_claim_receipts([None, "not-a-claim"], [], context)
    assert [row["reason"] for row in binding] == ["invalid_claim_row"] * 2
    for malformed in ([None], {"P-04": {"option_ids": []}}, "not-a-list"):
        candidate = _r22_rejected_candidate(patient)
        candidate["pharmacy_assessment"]["evidence_obligations"] = malformed
        findings = pharmacy_candidate_findings(
            candidate, patient, upstream_outputs=[], source_options=options,
            receipts=[], context=context, pharmacy_scope=f"synthetic/{PHARMACY_AGENT}")
        record = {
            "agent": PHARMACY_AGENT, "output_id": f"synthetic/{PHARMACY_AGENT}/0",
            "source_revision": 0, "status": "failed", "extraction_method": "raw_text",
            "error_type": "PharmacyContractValidationError", "error_message": "bad shape",
            "output": candidate, "candidate_findings": findings,
            "binding_findings": binding,
        }
        result = graph.node_workflow_validation({
            "patient_input": patient, "run_contract_context": context,
            "sa_outputs": [record], "evidence_receipts": [], "sa_revision_tasks": {},
            "workflow_validation": {"status": "clear", "findings": []},
            "sa_revision_requests": [], "sa_revision_count": 0, "sa_base_revision_count": 0,
        })
        assert result["workflow_validation"]["status"] == "issues"


def test_r22_one_bad_obligation_does_not_hide_another_unattempted_obligation():
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import pharmacy_candidate_findings

    patient = _r22_patient()
    candidate = _r22_rejected_candidate(patient)
    candidate["pharmacy_citations"] = []
    candidate["pharmacy_assessment"]["evidence_obligations"][0]["option_ids"] = [
        "option_not_in_source"]
    candidate["pharmacy_assessment"]["evidence_support_matrix"] = [{
        "option_ids": ["another_missing_option"], "evidence_ids": [],
    }]
    tasks = [{"target_field": "evidence_obligations.P-04"},
             {"target_field": "evidence_obligations.P-05"}]
    for revision_tasks in (None, tasks):
        findings = pharmacy_candidate_findings(
            candidate, patient, upstream_outputs=[], source_options=[{
                "option_id": "opt_continue_current", "components": [
                    {"drug_name": "apatinib", "route": "oral"},
                    {"drug_name": "camrelizumab", "route": "intravenous"},
                ],
            }], receipts=[], context=_stable_only_context(),
            pharmacy_scope=f"synthetic/{PHARMACY_AGENT}", revision_tasks=revision_tasks,
            prior_output={"pharmacy_assessment": {}, "pharmacy_citations": []})
        assert [row["location"] for row in findings] == ["evidence_obligations.P-05"]


def test_r22_only_linked_new_claims_create_scoped_candidate_findings():
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import pharmacy_candidate_findings

    patient = _r22_patient()
    candidate = _r22_rejected_candidate(patient)
    candidate["pharmacy_assessment"]["evidence_obligations"] = [
        candidate["pharmacy_assessment"]["evidence_obligations"][0]]
    candidate["pharmacy_assessment"]["evidence_support_matrix"] = [{
        "option_ids": ["opt_continue_current"], "evidence_ids": ["ph_linked"],
    }]
    candidate["pharmacy_citations"] = [{
        "claim_id": claim_id, "claim": "Synthetic patient observation",
        "citation": "Patient record", "source_core_summary": "...",
        "evidence_level": "N/A", "claim_type": "patient_observation",
        "citation_type": "patient_record",
    } for claim_id in ("ph_linked", "ph_orphan")]
    tasks = [{"target_field": "evidence_obligations.P-04"},
             {"target_field": "evidence_support_matrix"}]
    findings = pharmacy_candidate_findings(
        candidate, patient, upstream_outputs=[], source_options=[{
            "option_id": "opt_continue_current", "components": [
                {"drug_name": "apatinib", "route": "oral"},
            ],
        }], receipts=[], context=_stable_only_context(),
        pharmacy_scope=f"synthetic/{PHARMACY_AGENT}", revision_tasks=tasks,
        prior_output={"pharmacy_assessment": {}, "pharmacy_citations": []})
    assert {row["location"] for row in findings} == {
        "pharmacy_citations.ph_linked", "evidence_obligations.P-04",
    }
