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
    assert send.arg["prior_output"], "Pharmacy must see its submitted clinical output for repair"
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
    assert graph_module.dispatch_sa_revisions(state) == "node_submitted_revision_review"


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


def test_pharmacy_checkpoint_recovery_binds_original_claim_ids_without_new_llm(monkeypatch):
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
    monkeypatch.setattr(graph, "pharmacy_source_context", lambda outputs, patient: {
        "source_context_sha256": "a" * 64, "source_option_ids": ["option-1"],
    })
    record = _pharmacy_record()
    record["output"]["pharmacy_citations"] = [{
        "claim_id": "ph_01", "claim": "Synthetic label warning",
        "citation": "Synthetic label", "evidence_level": "Drug label",
        "evidence_handle": receipt_handle(read),
    }, {
        "claim_id": "ph_02", "claim": "Unresolved synthetic label claim",
        "citation": "Unread synthetic label", "evidence_level": "Drug label",
        "evidence_handle": "Eunavailable:section:warnings_precautions",
    }]
    with evidence_context(context):
        result = graph.node_pharmacy_review({
            "patient_input": "synthetic", "sa_outputs": [record],
            "evidence_receipts": source_receipts, "run_contract_context": context,
            "sa_revision_tasks": {}, "workflow_validation": {"findings": []},
        }, {"configurable": {"thread_id": "synthetic", "trace_run_dir": "synthetic"}})
    assert [row["receipt_id"] for row in result["evidence_receipts"]] == [
        read["receipt_id"], new_read["receipt_id"],
    ]
    assert len({row["receipt_id"] for row in result["evidence_receipts"]}) == 2
    assert len(contexts) == 1
    assert contexts[0]["evidence_receipts"][-1]["receipt_id"] == read["receipt_id"]
    assert contexts[0]["is_revision"] is True
    assert result["sa_revision_requests"], "Recovered receipts do not approve remaining clinical findings"


def test_checkpoint_recovery_completes_exact_review_graph_without_second_generation(monkeypatch):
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
    monkeypatch.setattr(graph, "pharmacy_source_context", lambda outputs, patient: {
        "source_context_sha256": "a" * 64, "source_option_ids": ["option-1"],
    })
    monkeypatch.setattr(graph, "current_review", lambda outputs, patient: next((
        {"source_context_sha256": "a" * 64, "source_sa_output_id": row["output_id"]}
        for row in outputs if row.get("agent") == PHARMACY_AGENT
        and row.get("source_revision") == 1), None))
    original = _pharmacy_record()
    original["binding_findings"] = [{
        "claim_id": "ph_02", "reason": "unknown_or_ambiguous_run_handle",
        "recovery": "Read an actual receipt", "source_handle": "Eunavailable",
    }]
    original["output"]["pharmacy_citations"] = [{
        "claim_id": "ph_01", "claim": "Synthetic label warning",
        "citation": "Synthetic label", "evidence_level": "Drug label",
        "evidence_handle": receipt_handle(read),
    }, {
        "claim_id": "ph_02", "claim": "Unresolved synthetic label claim",
        "citation": "Unread synthetic label", "evidence_level": "Drug label",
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
        submitted["output"]["pharmacy_assessment"]["source_context_sha256"] = "a" * 64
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
    config = {"configurable": {"thread_id": "synthetic", "trace_run_dir": "synthetic"}}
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
