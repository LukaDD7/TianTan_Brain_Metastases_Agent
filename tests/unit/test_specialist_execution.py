"""Regression tests for real deepagent stream and structured completion boundaries."""
import json
from types import SimpleNamespace

import sqlite3

from langchain_core.messages import AIMessage, SystemMessage, ToolMessage

from core.structured_revision import confirmed_structured_outputs, fresh_structured_output
from core.v9_orchestrator_graph import _bounded_arbitration_audit, _bounded_report_for_arbitration, call_specialist


class FakeAgent:
    """Stop with a duplicate tool call while an Output ToolMessage exists only in checkpoint."""
    preexisting = False

    def __init__(self, output_call):
        self.output_call = output_call
        self.preexisting = False
        self.output_messages = [AIMessage(content="", tool_calls=[output_call]),
                                ToolMessage(content="Output accepted", tool_call_id=output_call["id"])]
        self.pending_only = False

    def stream(self, *args, **kwargs):
        yield {"messages": self.output_messages}
        yield {"messages": [*self.output_messages,
                            AIMessage(content="", tool_calls=[{"name": "search_evidence", "id": "q1", "args": {"query": "same"}}])]}
        yield {"messages": [*self.output_messages,
                            AIMessage(content="", tool_calls=[{"name": "search_evidence", "id": "q1", "args": {"query": "same"}}]),
                            ToolMessage(content="result", tool_call_id="q1"),
                            AIMessage(content="", tool_calls=[{"name": "search_evidence", "id": "q2", "args": {"query": "same"}}])]}
        yield {"messages": [*self.output_messages,
                            AIMessage(content="", tool_calls=[{"name": "search_evidence", "id": "q1", "args": {"query": "same"}}]),
                            ToolMessage(content="result", tool_call_id="q1"),
                            AIMessage(content="", tool_calls=[{"name": "search_evidence", "id": "q2", "args": {"query": "same"}}]),
                            ToolMessage(content="result", tool_call_id="q2"),
                            AIMessage(content="", tool_calls=[{"name": "search_evidence", "id": "q3", "args": {"query": "same"}}])]}
        yield {"messages": [*self.output_messages,
                            AIMessage(content="", tool_calls=[{"name": "search_evidence", "id": "q1", "args": {"query": "same"}}]),
                            ToolMessage(content="result", tool_call_id="q1"),
                            AIMessage(content="", tool_calls=[{"name": "search_evidence", "id": "q2", "args": {"query": "same"}}]),
                            ToolMessage(content="result", tool_call_id="q2"),
                            AIMessage(content="", tool_calls=[{"name": "search_evidence", "id": "q3", "args": {"query": "same"}}]),
                            ToolMessage(content="result", tool_call_id="q3")]}

    def get_state(self, config):
        if not self.preexisting:
            return SimpleNamespace(values={})
        return SimpleNamespace(values={"messages": self.output_messages})

class StructuredCall:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def invoke(self, messages):
        self.calls.append(messages)
        return self.response


class FallbackModel:
    def __init__(self, response):
        self.call = StructuredCall(response)

    def invoke(self, messages):
        raise AssertionError("A fake model with only structured output must not enter direct LLM fallback")

    def with_structured_output(self, schema):
        assert schema.__name__ == "FakeOutput"
        return self.call


def test_pending_output_arguments_are_not_accepted_before_tool_confirmation():
    call = {"name": "FakeOutput", "id": "out-1", "args": {"assessment": "new"}}
    messages = [AIMessage(content="", tool_calls=[call])]
    assert confirmed_structured_outputs(messages) == []
    messages.append(ToolMessage(content="Error: schema mismatch", tool_call_id="out-1"))
    assert fresh_structured_output(messages, set()) is None


def test_pending_output_stream_finishes_tool_before_guard_decision(monkeypatch):
    import core.v9_orchestrator_graph as graph
    call = {"name": "FakeOutput", "id": "out-1", "args": {"assessment": "new"}}

    class PendingOutputAgent(FakeAgent):
        def get_state(self, config):
            if not self.preexisting:
                return SimpleNamespace(values={})
            return super().get_state(config)

        def stream(self, *args, **kwargs):
            yield {"messages": [AIMessage(content="", tool_calls=[call])]}
            yield {"messages": self.output_messages}

    agent = PendingOutputAgent(call)
    agent.preexisting = False
    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: agent)
    monkeypatch.setattr(graph, "clinical_middleware_stack", lambda model, backend, extra: extra or [])
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": None, "system_prompt": "Submit FakeOutput",
        "response_format": SimpleNamespace(schema=type("FakeOutput", (), {})),
    })
    record = call_specialist({"agent_name": "imaging-specialist", "patient_input": "synthetic"})["sa_outputs"][0]
    assert record["extraction_method"] == "tool_calls"
    assert record["status"] == "success"


def test_early_stop_preserves_confirmed_output_from_final_checkpoint(monkeypatch):
    import core.v9_orchestrator_graph as graph
    call = {"name": "FakeOutput", "id": "out-1", "args": {"assessment": "new"}}
    agent = FakeAgent(call)
    # Reproduce a completed SA node whose confirmed Output only becomes visible
    # in the final checkpoint after the stream's duplicate-call early stop.
    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: agent)
    monkeypatch.setattr(graph, "clinical_middleware_stack", lambda model, backend, extra: extra or [])
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": None, "system_prompt": "Submit FakeOutput",
        "response_format": SimpleNamespace(schema=type("FakeOutput", (), {})),
    })
    record = call_specialist({"agent_name": "imaging-specialist", "patient_input": "synthetic"})["sa_outputs"][0]
    assert record["output"] == {"assessment": "new"}
    assert record["status"] == "success"
    assert record["extraction_method"] == "tool_calls"


def test_interrupted_initial_execution_resumes_without_reinjecting_patient(monkeypatch):
    import core.v9_orchestrator_graph as graph
    old_call = {"name": "FakeOutput", "id": "old-output", "args": {"assessment": "rejected"}}
    new_call = {"name": "FakeOutput", "id": "new-output", "args": {"assessment": "fresh"}}
    old_messages = [
        AIMessage(content="", tool_calls=[old_call]),
        ToolMessage(content="Error: missing required fields", tool_call_id="old-output"),
    ]

    class InterruptedInitialAgent:
        def get_state(self, config):
            return SimpleNamespace(values={"messages": old_messages})

        def stream(self, payload, **kwargs):
            assert payload is None, "Resume must not replay the original patient HumanMessage"
            yield {"messages": [*old_messages, AIMessage(content="", tool_calls=[new_call])]}
            yield {"messages": [*old_messages, AIMessage(content="", tool_calls=[new_call]),
                                ToolMessage(content="Output accepted", tool_call_id="new-output")],
                   "structured_response": {"assessment": "stale cache cannot substitute for Output"}}

    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: InterruptedInitialAgent())
    monkeypatch.setattr(graph, "clinical_middleware_stack", lambda model, backend, extra: extra or [])
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": None, "system_prompt": "Submit FakeOutput",
        "response_format": SimpleNamespace(schema=type("FakeOutput", (), {})),
    })
    record = call_specialist({"agent_name": "imaging-specialist", "patient_input": "synthetic"})["sa_outputs"][0]
    assert record["output"] == {"assessment": "fresh"}
    assert record["extraction_method"] == "tool_calls"
    assert record["status"] == "success"


def test_schema_completion_uses_rejected_output_not_large_placeholder_context(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from langchain_core.messages import ToolMessage
    output_call = {"name": "FakeOutput", "id": "out-rejected", "args": {
        "assessment": "existing incomplete clinical output",
        "systemic_assessment": {"large_but_actual": "x" * 30000,
                                "cns_penetrance_level": None},
    }}
    messages = [
        AIMessage(content="initial analysis " + "z" * 12000),
        AIMessage(content="", tool_calls=[output_call]),
        ToolMessage(content="Error: Failed to parse structured output: cns_penetrance_level literal",
                    tool_call_id="out-rejected"),
    ]

    class RejectedAgent:
        def stream(self, *args, **kwargs):
            yield {"messages": messages}

    model = FallbackModel({"assessment": "schema corrected"})
    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: RejectedAgent())
    monkeypatch.setattr(graph, "clinical_middleware_stack", lambda model, backend, extra: [])
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": model, "system_prompt": "Submit FakeOutput",
        "response_format": SimpleNamespace(schema=type("FakeOutput", (), {})),
    })
    record = call_specialist({"agent_name": "imaging-specialist", "patient_input": "synthetic"})["sa_outputs"][0]
    assert record["status"] == "success"
    prompt = model.call.calls[0][-1].content
    payload = json.loads(prompt.split("Do not call tools or reconstruct conversation-history artifacts.\n\n", 1)[1])
    assert payload["recovery_kind"] == "checkpoint_rejected_output_schema_repair"
    assert payload["rejected_output"]["systemic_assessment"]["cns_penetrance_level"] is None
    assert "literal" in payload["tool_contract_error"]
    assert len(prompt) < 55000


def test_case21_rejected_output_schema_repair_stays_bounded():
    from pathlib import Path
    from core.schema_repair import schema_repair_checkpoint_context, serialized_schema_repair_context
    from scripts.dump_sa_trace import dump_agent
    trace = Path("synthetic/harness_case21_worktree_20261116/traces")
    if not trace.exists():
        import pytest
        pytest.skip("Optional saved Case21 execution trace is not installed")
    record = dump_agent("harness-case21-worktree-20261116-r1",
                        "primary-oncology-specialist", trace)
    context = schema_repair_checkpoint_context(record["messages"], "PrimaryOncologyOutputV2")
    assert context is not None
    assert context["rejected_output"]["payload_version"] == "2.0.0"
    assert "treatment_history" in context["tool_contract_error"]
    assert len(serialized_schema_repair_context(context)) < 80000
    assert not any("evidence_receipt_id" in message
                   for message in context["recent_checkpoint_messages"])


def test_stopped_revision_can_use_new_confirmed_output_without_tool_message(monkeypatch):
    import core.v9_orchestrator_graph as graph
    call = {"name": "FakeOutput", "id": "new-output", "args": {"assessment": "fresh corrected"}}
    prior = [AIMessage(content="", tool_calls=[
        {"name": "FakeOutput", "id": "old-output", "args": {"assessment": "old"}}]),
        ToolMessage(content="Error: invalid output", tool_call_id="old-output")]

    class StoppedAgent(FakeAgent):
        def get_state(self, config):
            return SimpleNamespace(values={"messages": [*prior, AIMessage(content="", tool_calls=[call])]})

        def stream(self, *args, **kwargs):
            yield {"messages": [*prior, AIMessage(content="", tool_calls=[call])]}

        def confirmed_structured_outputs(messages):
            return [(call["id"], call["args"])]

    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: StoppedAgent(call))
    monkeypatch.setattr(graph, "clinical_middleware_stack", lambda model, backend, extra: [])
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": None, "system_prompt": "Submit FakeOutput",
        "response_format": SimpleNamespace(schema=type("FakeOutput", (), {})),
    })
    # Simulate a harness stopping before tool-node confirmation, not an agent
    # silently accepting cached clinical content.
    monkeypatch.setattr(graph, "confirmed_structured_outputs", lambda messages: [])
    record = call_specialist({"agent_name": "imaging-specialist", "is_revision": True,
                              "patient_input": "synthetic", "source_revision": 1})["sa_outputs"][0]
    assert record["output"]["_error"]


def test_schema_repair_recovery_plan_is_execution_only_and_stage_bounded():
    import core.v9_orchestrator_graph as graph
    state = {
        "sa_outputs": [{"agent": "imaging-specialist", "status": "degraded",
                        "error_type": "SchemaContractValidationError",
                        "output": {"_error": "missing fields"},
                        "output_id": "run/imaging/0", "source_revision": 0,
                        "extraction_method": "error"}],
        "stage_1_agents": ["imaging-specialist"], "stage_2_agents": [],
        "sa_revision_count": 2, "sa_revision_requests": [{"agent": "imaging-specialist",
                                                          "reason": "fix schema"}],
        "sa_completion_passed": False, "sa_completion_errors": ["schema error"],
        "failure_arbitration_decision": {
            "failure_stage": "clinical_source_repair", "action": "revise_sa",
            "revision_requests": [{"agent": "imaging-specialist", "reason": "fix schema"}],
        },
        "run_contract_context": {"pharmacy_review_v1": True},
    }
    assert graph._schema_repair_recovery_requests(state)[0]["target_field"] == "structured_output"
    assert graph.route_after_failure_arbitration(state) == "node_prepare_sa_revisions"


def test_revision_without_prior_generation_keeps_legacy_checkpoint_path():
    from core.schema_repair import rejected_output_attempts
    assert rejected_output_attempts([], "FakeOutput") == []


def test_raw_text_gets_one_schema_aware_completion_not_unstructured_llm(monkeypatch):
    import core.v9_orchestrator_graph as graph

    class EmptyAgent:
        def stream(self, *args, **kwargs):
            yield {"messages": [AIMessage(content="unfinished analysis")]}

    model = FallbackModel({"assessment": "bounded completion"})
    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: EmptyAgent())
    monkeypatch.setattr(graph, "clinical_middleware_stack", lambda model, backend, extra: extra or [])
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": model, "system_prompt": "Submit FakeOutput",
        "response_format": SimpleNamespace(schema=type("FakeOutput", (), {})),
    })
    record = call_specialist({"agent_name": "imaging-specialist", "patient_input": "synthetic"})["sa_outputs"][0]
    assert record["output"] == {"assessment": "bounded completion"}
    assert record["extraction_method"] == "direct_structured_completion"
    assert record["status"] == "success"
    assert len(model.call.calls) == 1
    assert "unfinished analysis" in model.call.calls[0][-1].content


def test_revision_sources_keep_clinical_facts_without_reasoning_replay():
    from core.revision_context import revision_source_context
    records = [
        {"agent": "imaging-specialist", "output_id": "image-1", "source_revision": 0,
         "status": "success", "extraction_method": "structured_response", "output": {
             "reasoning": "full historical reasoning " * 3000,
             "lesion_count": 2, "location_details": "One lesion shrank; one stable surgical bed.",
             "imaging_citations": [{"claim_id": "image-1", "claim": "Lesion shrank",
                                    "citation": "Local: comparison MRI",
                                    "source_core_summary": "large physical passage " * 1000,
                                    "tool_args_json": "full replay arguments"}]}},
        {"agent": "neurosurgery-specialist", "status": "success",
         "output_id": "test/neurosurgery/0", "source_revision": 0, "extraction_method": "structured_response",
         "output": {"surgical_rationale": [{
             "claim_id": "sx-1", "claim": "Decompression is an option",
             "citation": "Patient MRI observation",
             "verified": True, "dual_track_verified": True,
             "verification_method": "vlm_dual_track",
             "source_provenance": {"document_id": "synthetic-image", "block_id": "lesion-1"},
             "source_core_summary": "large surgical physical passage " * 100,
             "tool_args": {"full": "surgical replay arguments"},
         }]}},
        {"agent": "primary-oncology-specialist", "status": "success",
         "output_id": "test/primary/0", "source_revision": 0,
         "extraction_method": "structured_response",
         "output": {"reasoning": "own output must stay only in the resumed checkpoint"}},
        {"agent": "radiation-oncology-specialist", "status": "degraded",
         "error_type": "SystemicContractValidationError",
         "output": {"_error": "not clinical content", "raw_text": "not a source observation"}},
    ]
    text = revision_source_context(records, "primary-oncology-specialist")
    assert "One lesion shrank; one stable surgical bed." in text
    assert '"claim":"Lesion shrank"' in text
    assert '"claim":"Decompression is an option"' in text
    assert '"dual_track_verified":true' in text
    assert '"verification_method":"vlm_dual_track"' in text
    assert '"document_id":"synthetic-image"' in text
    assert "large surgical physical passage" not in text
    assert "surgical replay arguments" not in text
    assert "full historical reasoning" not in text
    assert "large physical passage" not in text
    assert "full replay arguments" not in text
    assert "own output must stay" not in text
    assert "not clinical content" not in text
    assert "unavailable_for_clinical_revision" not in text
    assert len(text) < 10_000


def test_revision_dispatch_projects_each_worker_without_mutating_other_sources():
    import core.v9_orchestrator_graph as graph
    output = {"reasoning": "history " * 3000, "location_details": "stable",
              "imaging_citations": []}
    current = {
        "patient_input": "synthetic",
        "sa_revision_requests": [
            {"agent": "primary-oncology-specialist", "instruction": "Correct exact finding"},
            {"agent": "radiation-oncology-specialist", "instruction": "Check another finding"},
        ],
        "sa_outputs": [
            {"agent": "imaging-specialist", "output": output, "status": "success",
             "output_id": "test/imaging/0", "source_revision": 0, "extraction_method": "structured_response"},
            {"agent": "primary-oncology-specialist", "source_revision": 0,
             "status": "success", "output_id": "test/primary/0", "extraction_method": "structured_response", "output": {"reasoning": "own checkpoint"}},
            {"agent": "radiation-oncology-specialist", "source_revision": 1,
             "status": "success", "output_id": "test/radiation/0", "extraction_method": "structured_response", "output": {"reasoning": "own checkpoint"}},
        ],
    }
    sends = graph.dispatch_sa_revisions(current)
    assert len(sends) == 2
    for index, send in enumerate(sends):
        state = send.arg
        assert len(state["revision_context"]) < 10_000
        assert "history history" not in state["revision_context"]
        assert "own checkpoint" not in state["revision_context"]
        assert "Clinical Output" not in state["revision_reason"]
        expected = "Correct exact finding" if index == 0 else "Check another finding"
        assert f'"required_action": "{expected}"' in state["revision_reason"]
        assert state["source_revision"] >= 1
    assert output["reasoning"].startswith("history history")


def test_prepared_revision_uses_canonical_task_without_duplicate_instructions():
    import core.v9_orchestrator_graph as graph
    state = {
        "patient_input": "synthetic",
        "sa_revision_requests": [{
            "agent": "primary-oncology-specialist", "finding_id": "po-1",
            "reason": "UNIQUE_REASON: temporal semantics need correction",
            "instruction": "UNIQUE_ACTION: distinguish last dose from permanent stop",
        }],
        "sa_outputs": [{
            "agent": "primary-oncology-specialist", "status": "success",
            "source_revision": 0, "output_id": "test/primary/0",
            "extraction_method": "structured_response", "output": {"reasoning": "own checkpoint"},
        }],
    }
    state["sa_revision_tasks"] = graph.prepare_tasks(state, state["sa_outputs"])
    send = graph.dispatch_sa_revisions(state)[0]
    reason = send.arg["revision_reason"]
    assert reason.count("UNIQUE_REASON") == 1
    assert reason.count("UNIQUE_ACTION") == 1
    assert '"finding_id": "po-1"' in reason
    assert '"status": "pending"' in reason
    assert "own checkpoint" not in send.arg["revision_context"]


def test_prepared_multi_request_revision_preserves_every_task_once_and_severities():
    import core.v9_orchestrator_graph as graph
    state = {
        "patient_input": "synthetic",
        "sa_revision_requests": [
            {"agent": "primary-oncology-specialist", "finding_id": "a",
             "reason": "REASON_A", "instruction": "ACTION_A",
             "severity": "clinical_audit"},
            {"agent": "primary-oncology-specialist", "finding_id": "b",
             "reason": "REASON_B", "instruction": "ACTION_B",
             "severity": "evidence_handoff"},
        ],
        "sa_outputs": [{"agent": "primary-oncology-specialist", "status": "success",
         "output_id": "test/primary/0", "extraction_method": "structured_response",
                        "source_revision": 0, "output": {"reasoning": "own checkpoint"}}],
    }
    state["sa_revision_tasks"] = graph.prepare_tasks(state, state["sa_outputs"])
    reason = graph.dispatch_sa_revisions(state)[0].arg["revision_reason"]
    for marker in ("REASON_A", "REASON_B", "ACTION_A", "ACTION_B",
                   '"finding_id": "a"', '"finding_id": "b"'):
        assert reason.count(marker) == 1
    assert "clinical_audit, evidence_handoff" in reason


def test_partial_ledger_keeps_missing_identity_checks_and_deduplicates_reasons():
    import core.v9_orchestrator_graph as graph
    state = {
        "patient_input": "synthetic",
        "sa_revision_requests": [
            {"agent": "primary-oncology-specialist", "finding_id": "persisted-a",
             "reason": "REASON_A", "instruction": "SHARED_ACTION", "target_field": "histology",
             "acceptance_checks": [{"kind": "field_present", "path": "histology", "claim_ids": []}]},
            {"agent": "primary-oncology-specialist", "finding_id": "missing-b",
             "reason": "REASON_B", "instruction": "SHARED_ACTION", "target_field": "kps_score",
             "acceptance_checks": [{"kind": "field_present", "path": "kps_score", "claim_ids": []}]},
        ],
        "sa_outputs": [{"agent": "primary-oncology-specialist", "status": "success",
         "output_id": "test/primary/0", "extraction_method": "structured_response",
                        "source_revision": 0, "output": {"histology": "synthetic"}}],
    }
    full = graph.prepare_tasks(state, state["sa_outputs"])
    state["sa_revision_tasks"] = {
        key: task for key, task in full.items() if task["finding_id"] == "persisted-a"
    }
    send = graph.dispatch_sa_revisions(state)[0]
    reason = send.arg["revision_reason"]
    for marker in ("REASON_A", "REASON_B"):
        assert reason.count(marker) == 1
    assert reason.count("SHARED_ACTION") == 2  # One per distinct task, no raw fallback copy.
    assert '"finding_id": "persisted-a"' in reason
    assert '"finding_id": "missing-b"' in reason
    assert '"path": "kps_score"' in reason
    assert {task["finding_id"] for task in send.arg["revision_tasks"]} == {"persisted-a", "missing-b"}
    assert set(state["sa_revision_tasks"]) == {
        key for key, task in full.items() if task["finding_id"] == "persisted-a"
    }


def test_revision_projection_retains_targetable_mutation_decision_fields():
    from core.revision_context import revision_source_context
    records = [{"agent": "primary-oncology-specialist", "status": "success",
                "output_id": "test/primary/0", "source_revision": 0,
                "extraction_method": "structured_response", "output": {
        "has_targetable_mutation": True,
        "candidate_drug_list": ["synthetic option"],
        "recommended_systemic_drug": "synthetic recommendation",
        "decision_confidence": 0.6,
    }}]
    text = revision_source_context(records, "radiation-oncology-specialist")
    for field in ("has_targetable_mutation", "candidate_drug_list",
                  "recommended_systemic_drug", "decision_confidence"):
        assert f'"{field}"' in text


def test_pharmacy_revision_input_contains_current_context_exactly_once(monkeypatch):
    import core.v9_orchestrator_graph as graph
    contexts = []

    def capture(state, config=None):
        contexts.append(state)
        return {"sa_outputs": []}

    monkeypatch.setattr(graph, "call_specialist", capture)
    monkeypatch.setattr(graph, "pharmacy_source_context", lambda outputs, patient, **projection: {
        "source_context_sha256": "a" * 64, "source_option_ids": ["option-1"],
        "latest_clinical_outputs": [{"output": {"large": "x" * 10000}}],
    })
    monkeypatch.setattr(graph, "current_review", lambda outputs, patient: None)
    graph.node_pharmacy_review({
        "patient_input": "synthetic", "sa_outputs": [
            {"agent": graph.PHARMACY_AGENT, "source_revision": 0, "output": {}},
        ],
        "evidence_receipts": [], "run_contract_context": {}, "sa_revision_tasks": {},
    })
    state = contexts[0]
    assert state["clinical_context"] not in state["revision_context"]
    assert "Unclosed repair tasks" in state["revision_context"]


def test_arbitration_projection_never_replays_per_claim_prompt_payloads():
    full_prompt = "full report and patient record " * 5000
    audit = {"clinical_findings": [{"finding_id": "f1", "description": "bounded"}],
             "audit_request_receipts": [{"batch_id": "active_claims_001", "claim_ids": ["c1"],
                                         "messages": [{"role": "human", "content": full_prompt}]}]}
    projected = _bounded_arbitration_audit(audit)
    assert full_prompt not in str(projected)
    assert "messages" not in projected["audit_request_receipts"][0]
    assert projected["audit_request_receipts"][0]["claim_ids"] == ["c1"]


def test_arbitration_report_summary_retains_claims_without_full_citation_text():
    report = _bounded_report_for_arbitration('{"claim_citations": [{"claim_id": "c1", "claim": "A", "source_core_summary": "long source"}]}')
    assert report["claim_citations"] == [{"claim_id": "c1", "claim": "A", "citation": None, "evidence_level": None, "verified": None}]


def test_trace_dump_resolves_unprefixed_frozen_thread_before_legacy_alias(tmp_path):
    from scripts.dump_sa_trace import _resolve_thread_id
    path = tmp_path / "sa.db"
    with sqlite3.connect(path) as conn:
        conn.execute("create table writes (thread_id text)")
        conn.execute("insert into writes values ('frozen-7920d75-case17-r1/imaging-specialist')")
    assert _resolve_thread_id(path, "frozen-7920d75-case17-r1", "imaging-specialist") == "frozen-7920d75-case17-r1/imaging-specialist"


def test_trace_dump_empty_database_is_an_agent_scoped_warning(tmp_path):
    from scripts.dump_sa_trace import dump_agent
    agent = "imaging-specialist"
    db_path = tmp_path / "sa_traces" / "imaging_specialist.db"
    db_path.parent.mkdir()
    db_path.touch()
    result = dump_agent("fresh-case21-r1", agent, tmp_path)
    assert result["thread_id"] == "fresh-case21-r1/imaging-specialist"
    assert result["messages"] == []
    assert len(result["errors"]) == 1
    assert "no such table: writes" in result["errors"][0]


def test_trace_dump_uninitialized_db_does_not_hide_a_ready_agent(tmp_path):
    from scripts.dump_sa_trace import dump_session
    for name in ("imaging_specialist", "primary_oncology_specialist"):
        path = tmp_path / "sa_traces" / f"{name}.db"
        path.parent.mkdir(exist_ok=True)
        path.touch()
    result = dump_session("fresh-case21-r1", ["imaging-specialist", "primary-oncology-specialist"], tmp_path)
    assert len(result["agents"]) == 2
    assert all(agent["errors"] for agent in result["agents"])


def test_trace_dump_ready_agent_survives_an_uninitialized_agent(tmp_path):
    from scripts.dump_sa_trace import dump_session
    trace_dir = tmp_path / "sa_traces"
    trace_dir.mkdir()
    (trace_dir / "imaging_specialist.db").touch()
    session = "fresh-case21-r1"
    thread = f"{session}/imaging-specialist"
    import pickle
    from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
    from langchain_core.messages import AIMessage
    serde = JsonPlusSerializer(pickle_fallback=True)
    typ, payload = serde.dumps_typed(AIMessage(content="synthetic trace", id="m1"))
    with sqlite3.connect(trace_dir / "imaging_specialist.db") as conn:
        conn.execute("create table writes (thread_id text, checkpoint_id text, task_id text, idx integer, channel text, type text, value blob)")
        conn.execute("insert into writes values (?, 'c1', 't1', 0, 'messages', ?, ?)", (thread, typ, payload))
    result = dump_session(session, ["imaging-specialist", "primary-oncology-specialist"], tmp_path)
    ready, missing = result["agents"]
    assert ready["message_count"] == 1
    assert ready["messages"][0]["content"] == "synthetic trace"
    assert missing["messages"] == []
    assert missing["errors"]


def test_trace_dump_missing_database_is_distinct_from_initializing(tmp_path):
    from scripts.dump_sa_trace import dump_agent
    result = dump_agent("fresh-case21-r1", "imaging-specialist", tmp_path)
    assert not result["exists"]
    assert result["errors"] == [f"database not found: {result['db_path']}"]


def test_clinical_completion_boundary_does_not_add_a_second_summarizer():
    from core.clinical_sa_middleware import ClinicalOutputBoundaryMiddleware, clinical_middleware_stack
    # Installed deepagents always supplies its own SummarizationMiddleware.
    # A second instance has the same middleware name and prevents graph construction.
    class Request:
        system_message = SystemMessage(content=[{"type": "text", "text": "skills"}])
        def override(self, **kwargs):
            return type("Request", (), kwargs)()
    seen = []
    stack = clinical_middleware_stack(None, None, [])
    assert [type(item) for item in stack] == [ClinicalOutputBoundaryMiddleware]
    stack[0].wrap_model_call(Request(), lambda request: seen.append(request.system_message.text))
    assert "Do not read /conversation_history/" in seen[0]
    assert "submit it now" in seen[0]
    assert seen[0].startswith("skills")


def test_real_deepagent_accepts_clinical_boundary_with_default_summarizer():
    """No LLM call: actual factory wiring must pass middleware-name validation."""
    from langchain_core.tools import tool
    from pydantic import BaseModel
    from deepagents import create_deep_agent
    from core.clinical_sa_middleware import clinical_middleware_stack
    from core.schema_utils import make_tool_strategy
    from utils.llm_factory import get_subagent_client_langchain
    class FakeOutput(BaseModel):
        assessment: str
    @tool
    def noop() -> str:
        """No-operation tool for factory-only graph construction."""
        return "noop"
    model = get_subagent_client_langchain()
    agent = create_deep_agent(
        model=model,
        tools=[noop],
        middleware=clinical_middleware_stack(model, None, []),
        response_format=make_tool_strategy(FakeOutput),
    )


def test_session_inspector_resolves_frozen_thread_before_legacy_alias(tmp_path):
    from scripts.query_session_state import resolve_session_thread_id
    path = tmp_path / "session.db"
    with sqlite3.connect(path) as conn:
        conn.execute("create table checkpoints (thread_id text)")
        conn.execute("insert into checkpoints values ('frozen-case19-r1')")
    assert resolve_session_thread_id(str(path), "frozen-case19-r1") == "frozen-case19-r1"
