"""Pharmacy execution recovery and bounded repair regressions (synthetic only)."""
import json
from types import SimpleNamespace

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


def test_specialist_returns_receipt_from_final_checkpoint_exactly_once(monkeypatch):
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
    monkeypatch.setattr(graph, "clinical_middleware_stack", lambda *args: [])
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": None, "system_prompt": "Submit synthetic assessment"})
    with evidence_context(context):
        record = graph.call_specialist({
            "agent_name": PHARMACY_AGENT, "patient_input": "synthetic",
            "evidence_receipts": [source], "run_contract_context": context,
            "review_context_sha256": "a" * 64, "review_option_ids": [],
        }, {"configurable": {"thread_id": "synthetic", "trace_run_dir": "synthetic"}})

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


def test_incomplete_label_read_remains_a_binding_failure_after_exact_replay():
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
    error = bind_one({"claim_id": "ph_partial", "claim": "synthetic",
                      "evidence_handle": receipt_handle(read)}, store.rows(), context)
    assert error["reason"] == "read_remaining_section_before_citing_label_section"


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


def test_observed_pharmacy_defect_enters_bounded_revision_and_exact_review_path():
    state = _state()
    decision = node_orchestrator_sa_preflight_review(state)
    assert decision["sa_revision_requests"][0]["agent"] == PHARMACY_AGENT
    instruction = decision["sa_revision_requests"][0]["instruction"]
    for expected in ("list_run_receipts", "continuation", "fact_checks", "option_review",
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
    task_ids = {task["finding_id"] for task in send.arg["revision_tasks"]}
    assert task_ids == {"pharmacy_current_findings", "binding_ph_01", "fact-1"}
    from core.revision_review import submitted_tasks
    state["sa_revision_tasks"] = {
        key: {**task, "status": "awaiting_clinical_review", "checked_output_id": "new",
              "checked_revision": 1}
        for key, task in state["sa_revision_tasks"].items()
    }
    assert len(submitted_tasks(state)) == 3
    assert _current_pharmacy_repair_request(state) is None
    # Routing uses the observed current findings even while review is awaited;
    # the actual SA dispatch still cannot treat an awaited Output as rejected.
    assert _current_pharmacy_repair_request(state, pending_request=True) is not None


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


def test_pharmacy_repair_does_not_reopen_awaiting_or_blocked_tasks():
    state = _state()
    state["workflow_validation"] = {"findings": []}
    state["sa_outputs"] = [_pharmacy_record(binding=False)]
    state["sa_revision_tasks"] = {"task": {
        "owner": PHARMACY_AGENT, "finding_id": "task", "status": "awaiting_clinical_review",
        "description": "Submitted", "required_action": "Review exact Output",
    }}
    assert _current_pharmacy_repair_request(state) is None
    state["sa_revision_tasks"]["task"]["status"] = "blocked"
    assert _current_pharmacy_repair_request(state) is None


def test_invalid_binding_blocks_context_reuse_even_without_prior_findings(monkeypatch):
    import core.v9_orchestrator_graph as graph
    contexts = []
    monkeypatch.setattr(graph, "call_specialist", lambda state, config=None:
        contexts.append(state) or {"sa_outputs": []})
    monkeypatch.setattr(graph, "pharmacy_source_context", lambda outputs, patient: {
        "source_context_sha256": "a" * 64, "source_option_ids": ["option-1"],
    })
    monkeypatch.setattr(graph, "current_review", lambda outputs, patient: {"unchanged": True})
    state = {"patient_input": "synthetic", "sa_outputs": [_pharmacy_record()],
             "evidence_receipts": [], "run_contract_context": {"pharmacy_review_v1": True},
             "sa_revision_tasks": {}, "workflow_validation": {"findings": []}}
    graph.node_pharmacy_review(state)
    assert len(contexts) == 1 and contexts[0]["is_revision"] is True


def test_unclosed_pharmacy_task_forces_real_submission_not_context_reuse(monkeypatch):
    import core.v9_orchestrator_graph as graph
    contexts = []

    def capture(state, config=None):
        contexts.append(state)
        return {"sa_outputs": []}

    monkeypatch.setattr(graph, "call_specialist", capture)
    monkeypatch.setattr(graph, "pharmacy_source_context", lambda outputs, patient: {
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
