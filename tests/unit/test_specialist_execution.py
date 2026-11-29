"""Regression tests for real deepagent stream and structured completion boundaries."""
import hashlib
import json
from types import SimpleNamespace

import sqlite3

import pytest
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
        messages = [*self.output_messages]
        yield {"messages": messages}
        for index in range(4):
            model_message = AIMessage(content="", tool_calls=[{
                "name": "search_evidence", "id": f"q{index}", "args": {"query": "same"},
            }])
            messages.append(model_message)
            yield ("updates", {"model": {"messages": [model_message]}})
            yield {"messages": messages}
            messages.append(ToolMessage(content="result", tool_call_id=f"q{index}"))
            yield {"messages": messages}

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


def test_tool_key_error_is_not_misreported_as_missing_sa_config(monkeypatch, capsys):
    import core.v9_orchestrator_graph as graph

    class BrokenToolAgent:
        def get_state(self, config):
            return SimpleNamespace(values={})

        def stream(self, *args, **kwargs):
            raise KeyError("source_provenance")
            yield

    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: BrokenToolAgent())
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": None, "system_prompt": "Submit FakeOutput",
        "response_format": SimpleNamespace(schema=type("FakeOutput", (), {})),
    })
    record = call_specialist({
        "agent_name": graph.PHARMACY_AGENT, "patient_input": "synthetic",
        "run_contract_context": {
            "pharmacy_review_v1": True,
            "pharmacy_execution_mode": graph.PHARMACY_STABLE_EXECUTION,
        },
    })["sa_outputs"][0]
    assert record["error_type"] == "KeyError"
    assert record["error_message"] == "'source_provenance'"
    assert "No SA config registered" not in capsys.readouterr().out


def test_pathological_output_error_is_bounded_before_revision_tasks(monkeypatch, capsys):
    import core.v9_orchestrator_graph as graph

    parser_tail = (
        "\n\nare not valid JSON. Received JSONDecodeError Unterminated string "
        "starting at: line 1 column 369 (char 368)"
    )
    pathological_error = (
        "Function OncologyPharmacyOutput arguments:\n{\"patient_fact\":\""
        + "未提供/待补/不推断/保留缺口。" * 10000
        + parser_tail
    )

    class InvalidOutputAgent:
        def get_state(self, config):
            return SimpleNamespace(values={})

        def stream(self, *args, **kwargs):
            raise RuntimeError(pathological_error)
            yield

    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: InvalidOutputAgent())
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": None, "system_prompt": "Submit FakeOutput",
        "response_format": SimpleNamespace(schema=type("FakeOutput", (), {})),
    })
    record = call_specialist({
        "agent_name": graph.PHARMACY_AGENT, "patient_input": "synthetic",
        "run_contract_context": {
            "pharmacy_review_v1": True,
            "pharmacy_execution_mode": graph.PHARMACY_STABLE_EXECUTION,
        },
    })["sa_outputs"][0]

    assert len(record["error_message"]) <= graph.MAX_SPECIALIST_ERROR_CHARS
    assert "JSONDecodeError Unterminated string" in record["error_message"]
    assert "line 1 column 369" in record["error_message"]
    assert "chars omitted from execution diagnostic" in record["error_message"]
    logged = capsys.readouterr().out
    assert len(logged) < graph.MAX_SPECIALIST_ERROR_CHARS + 2000
    assert "JSONDecodeError Unterminated string" in logged

    state = {
        "patient_input": "synthetic",
        "run_contract_context": {
            "pharmacy_review_v1": True,
            "pharmacy_execution_mode": graph.PHARMACY_STABLE_EXECUTION,
        },
        "stage_1_agents": [], "stage_2_agents": [graph.PHARMACY_AGENT],
        "sa_outputs": [record], "evidence_receipts": [], "sa_revision_tasks": {},
        "workflow_validation": {"status": "clear", "findings": []},
        "sa_revision_requests": [], "sa_revision_count": 0, "sa_base_revision_count": 0,
        "messages": [],
    }
    completion = graph.node_sa_completion_gate(state)
    workflow = graph.node_workflow_validation({**state, **completion})
    routed = {
        **state, **completion, **workflow,
        "sa_revision_requests": completion["sa_revision_requests"],
    }
    prepared = graph.node_prepare_sa_revisions(routed)
    sends = graph.dispatch_sa_revisions({**routed, **prepared})
    assert len(sends) == 1
    revision_request = sends[0].arg["revision_reason"]
    assert len(revision_request) < graph.MAX_STRUCTURED_COMPLETION_CHARS
    assert "JSONDecodeError Unterminated string" in revision_request
    assert "line 1 column 369" in revision_request
    assert all(len(task.get("description") or "") <= graph.MAX_SPECIALIST_ERROR_CHARS + 100
               for task in sends[0].arg["revision_tasks"])


def test_failed_large_raw_text_is_compact_in_record_and_global_message(monkeypatch):
    import core.v9_orchestrator_graph as graph

    raw_text = "truncated-output:" + "未提供/待补。" * 30000 + ":terminal-preview"

    class RawTextAgent:
        def stream(self, *args, **kwargs):
            yield {"messages": [AIMessage(content=raw_text)]}

    class FailingCall:
        def invoke(self, messages):
            raise RuntimeError("structured completion transport unavailable")

    class FailingModel:
        def with_structured_output(self, schema):
            return FailingCall()

    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: RawTextAgent())
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": FailingModel(), "system_prompt": "Submit FakeOutput",
        "response_format": SimpleNamespace(schema=type("FakeOutput", (), {})),
    })
    result = graph.call_specialist({
        "agent_name": "imaging-specialist", "patient_input": "synthetic",
    })
    record = result["sa_outputs"][0]
    assert record["status"] != "success"
    assert record["error_type"] == "RuntimeError"
    assert len(record["output"]["raw_text"]) <= graph.MAX_SPECIALIST_ERROR_CHARS
    assert record["output"]["raw_text_original_chars"] == len(raw_text)
    assert record["output"]["raw_text_sha256"] == hashlib.sha256(raw_text.encode()).hexdigest()
    assert record["output"]["raw_text"].endswith(":terminal-preview")
    message = result["messages"][0].content
    assert len(message) < graph.MAX_SPECIALIST_ERROR_CHARS + 2000
    assert raw_text not in message
    assert "structured completion transport unavailable" in message

    seen = {}
    output_call = {
        "name": "FakeOutput", "id": "revision-output",
        "args": {"assessment": "clinically revised"},
    }

    class RevisionAgent:
        def get_state(self, config):
            return SimpleNamespace(values={})

        def stream(self, payload, **kwargs):
            seen["payload"] = payload
            yield {"messages": [
                AIMessage(content="", tool_calls=[output_call]),
                ToolMessage(content="Output accepted", tool_call_id="revision-output"),
            ]}

    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: RevisionAgent())
    revised = graph.call_specialist({
        "agent_name": "imaging-specialist", "patient_input": "synthetic",
        "is_revision": True, "source_revision": 1,
        "revision_reason": "correct the rejected Output",
        "prior_output": record["output"],
    })["sa_outputs"][0]
    supporting = seen["payload"]["messages"][1].content
    assert raw_text not in supporting
    assert "chars omitted from execution diagnostic" in supporting
    assert revised["output"] == {"assessment": "clinically revised"}


def test_failed_structured_agent_does_not_invoke_toolless_direct_model(monkeypatch):
    import core.v9_orchestrator_graph as graph

    class InterruptedAgent:
        def get_state(self, config):
            return SimpleNamespace(values={})

        def stream(self, *args, **kwargs):
            raise RuntimeError("stream interrupted")
            yield

    class NoDirectModel:
        def invoke(self, messages):
            raise AssertionError("A tool-using SA must not fall back to a toolless raw-text call")

    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: InterruptedAgent())
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": NoDirectModel(), "system_prompt": "Use tools and submit FakeOutput",
        "response_format": SimpleNamespace(schema=type("FakeOutput", (), {})),
    })
    record = call_specialist({
        "agent_name": "imaging-specialist", "patient_input": "synthetic",
    })["sa_outputs"][0]
    assert record["status"] == "failed"
    assert record["path"] == "deepagent"
    assert record["extraction_method"] == "error"
    assert record["error_type"] == "RuntimeError"
    assert record["output"]["_error"] == "stream interrupted"


def test_unavailable_structured_agent_fails_without_direct_model(monkeypatch):
    import core.v9_orchestrator_graph as graph

    monkeypatch.setattr(graph, "create_deep_agent", None)
    monkeypatch.setattr(graph, "_DEEPAGENTS_AVAILABLE", False)
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: pytest.fail(
        "An unavailable structured agent must not purchase a direct raw-text call"))
    record = call_specialist({
        "agent_name": "imaging-specialist", "patient_input": "synthetic",
    })["sa_outputs"][0]
    assert record["status"] == "failed"
    assert record["path"] == "structured_agent_unavailable"
    assert record["extraction_method"] == "error"
    assert "validated structured Output" in record["output"]["_error"]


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
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": None, "system_prompt": "Submit FakeOutput",
        "response_format": SimpleNamespace(schema=type("FakeOutput", (), {})),
    })
    record = call_specialist({"agent_name": "imaging-specialist", "patient_input": "synthetic"})["sa_outputs"][0]
    assert record["extraction_method"] == "tool_calls"
    assert record["status"] == "success"


@pytest.mark.parametrize("call_id", ["q1", ""])
def test_repeated_pending_tool_snapshots_are_not_duplicate_model_rounds(monkeypatch, call_id):
    import core.v9_orchestrator_graph as graph
    output_call = {"name": "FakeOutput", "id": "out-1", "args": {"assessment": "complete"}}

    class PendingSnapshotAgent:
        def __init__(self):
            self.messages = []

        def get_state(self, config):
            return SimpleNamespace(values={"messages": self.messages})

        def stream(self, *args, **kwargs):
            pending = AIMessage(content="", tool_calls=[{
                "name": "search_evidence", "id": call_id, "args": {"query": "same"},
            }])
            self.messages = [pending]
            yield ("updates", {"model": {"messages": [pending]}})
            for index in range(4):
                self.messages = [SystemMessage(content=f"compaction {index}"), *self.messages]
                yield {"messages": self.messages}
            self.messages = [*self.messages, ToolMessage(content="result", tool_call_id=call_id)]
            yield {"messages": self.messages}
            self.messages = [*self.messages, AIMessage(content="", tool_calls=[output_call])]
            yield {"messages": self.messages}
            self.messages = [*self.messages, ToolMessage(
                content="Output accepted", tool_call_id=output_call["id"])]
            yield {"messages": self.messages}

    agent = PendingSnapshotAgent()
    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: agent)
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": None, "system_prompt": "Submit FakeOutput",
        "response_format": SimpleNamespace(schema=type("FakeOutput", (), {})),
    })
    record = call_specialist({
        "agent_name": "imaging-specialist", "patient_input": "synthetic",
    })["sa_outputs"][0]
    assert record["execution_stop"] is None
    assert record["output"] == {"assessment": "complete"}
    assert record["extraction_method"] == "tool_calls"


@pytest.mark.parametrize("id_mode", ["ids", "missing", "mixed"])
def test_parallel_calls_cannot_disable_duplicate_loop_guard(monkeypatch, id_mode):
    import core.v9_orchestrator_graph as graph

    def make_calls(prefix):
        if id_mode == "missing":
            ids = ["", ""]
        elif id_mode == "mixed":
            ids = [f"{prefix}-1", ""]
        else:
            ids = [f"{prefix}-1", f"{prefix}-2"]
        return [
            {"name": "search_evidence", "id": call_id, "args": {"query": "same"}}
            for call_id in ids
        ]

    class ParallelLoopAgent:
        def __init__(self):
            self.messages = []

        def stream(self, *args, **kwargs):
            calls = make_calls("parallel")
            model_message = AIMessage(content="", tool_calls=calls)
            self.messages.append(model_message)
            yield ("updates", {"model": {"messages": [model_message]}})
            yield {"messages": self.messages}
            for call in calls:
                self.messages.append(ToolMessage(content="result", tool_call_id=call["id"]))
            yield {"messages": self.messages}
            for index in range(6):
                calls = make_calls(f"duplicate-{index}")
                model_message = AIMessage(content="", tool_calls=calls)
                self.messages.append(model_message)
                yield ("updates", {"model": {"messages": [model_message]}})
                self.messages = [model_message]
                yield {"messages": self.messages}
                for call in calls:
                    self.messages.append(ToolMessage(content="result", tool_call_id=call["id"]))
                yield {"messages": self.messages}

        def get_state(self, config):
            return SimpleNamespace(values={"messages": self.messages})

    model = FallbackModel({"assessment": "closed after loop"})
    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: ParallelLoopAgent())
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": model, "system_prompt": "Submit FakeOutput",
        "response_format": SimpleNamespace(schema=type("FakeOutput", (), {})),
    })
    record = call_specialist({"agent_name": "imaging-specialist", "patient_input": "synthetic"})["sa_outputs"][0]
    assert record["execution_stop"]["kind"] == "ToolCallLoopDetected"
    assert record["output"] == {"assessment": "closed after loop"}
    assert record["extraction_method"] == "direct_structured_completion"
    assert len(model.call.calls) == 1


@pytest.mark.parametrize("output_acknowledgement", ["Output accepted", "Error: schema mismatch"])
def test_loop_guard_waits_for_same_batch_output_confirmation(monkeypatch, output_acknowledgement):
    import core.v9_orchestrator_graph as graph
    output_call = {"name": "FakeOutput", "id": "out-1", "args": {"assessment": "original"}}

    class OutputLoopAgent:
        def __init__(self):
            self.messages = []

        def stream(self, *args, **kwargs):
            for index in range(4):
                calls = [{
                    "name": "search_evidence", "id": f"q{index}", "args": {"query": "same"},
                }]
                if index == 3:
                    calls.append(output_call)
                model_message = AIMessage(content="", tool_calls=calls)
                self.messages.append(model_message)
                yield ("updates", {"model": {"messages": [model_message]}})
                yield {"messages": self.messages}
                for call in calls:
                    content = output_acknowledgement if call is output_call else "result"
                    self.messages.append(ToolMessage(content=content, tool_call_id=call["id"]))
                yield {"messages": self.messages}

        def get_state(self, config):
            return SimpleNamespace(values={"messages": self.messages})

    agent = OutputLoopAgent()
    model = FallbackModel({"assessment": "fallback"})
    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: agent)
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": model, "system_prompt": "Submit FakeOutput",
        "response_format": SimpleNamespace(schema=type("FakeOutput", (), {})),
    })
    record = call_specialist({"agent_name": "imaging-specialist", "patient_input": "synthetic"})["sa_outputs"][0]
    assert record["execution_stop"]["kind"] == "ToolCallLoopDetected"
    assert isinstance(agent.messages[-1], ToolMessage)
    if output_acknowledgement == "Output accepted":
        assert record["output"] == {"assessment": "original"}
        assert record["extraction_method"] == "tool_calls"
        assert len(model.call.calls) == 0
    else:
        assert record["output"] == {"assessment": "fallback"}
        assert record["extraction_method"] == "direct_structured_completion"
        assert len(model.call.calls) == 1


def test_loop_guard_exempts_projected_receipt_body_recovery(monkeypatch):
    import core.v9_orchestrator_graph as graph
    output_call = {"name": "FakeOutput", "id": "out-1", "args": {"assessment": "completed"}}

    class ReceiptRecoveryAgent:
        def __init__(self):
            self.messages = []

        def stream(self, *args, **kwargs):
            for index in range(4):
                calls = [{
                    "name": "fetch_evidence_receipt", "id": f"read-{index}",
                    "args": {"receipt_id": "E-source", "offset": 0},
                }]
                if index == 3:
                    calls.append(output_call)
                model_message = AIMessage(content="", tool_calls=calls)
                self.messages.append(model_message)
                yield ("updates", {"model": {"messages": [model_message]}})
                yield {"messages": self.messages}
                for call in calls:
                    self.messages.append(ToolMessage(
                        content="Output accepted" if call is output_call else "cached body",
                        tool_call_id=call["id"], name=call["name"]))
                yield {"messages": self.messages}

        def get_state(self, config):
            return SimpleNamespace(values={"messages": self.messages})

    model = FallbackModel({"assessment": "fallback must not run"})
    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: ReceiptRecoveryAgent())
    monkeypatch.setattr(
        graph, "is_receipt_body_recovery",
        lambda key: key[0] == "fetch_evidence_receipt")
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": model, "system_prompt": "Submit FakeOutput",
        "response_format": SimpleNamespace(schema=type("FakeOutput", (), {})),
    })
    record = call_specialist({
        "agent_name": "imaging-specialist", "patient_input": "synthetic",
    })["sa_outputs"][0]
    assert record["execution_stop"] is None
    assert record["output"] == {"assessment": "completed"}
    assert record["extraction_method"] == "tool_calls"
    assert len(model.call.calls) == 0


def test_early_stop_preserves_confirmed_output_from_final_checkpoint(monkeypatch):
    import core.v9_orchestrator_graph as graph
    call = {"name": "FakeOutput", "id": "out-1", "args": {"assessment": "new"}}
    agent = FakeAgent(call)
    # Reproduce a completed SA node whose confirmed Output only becomes visible
    # in the final checkpoint after the stream's duplicate-call early stop.
    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: agent)
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": None, "system_prompt": "Submit FakeOutput",
        "response_format": SimpleNamespace(schema=type("FakeOutput", (), {})),
    })
    record = call_specialist({"agent_name": "imaging-specialist", "patient_input": "synthetic"})["sa_outputs"][0]
    assert record["execution_stop"]["kind"] == "ToolCallLoopDetected"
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
        pytest.skip("Optional saved Case21 execution trace is not installed")
    record = dump_agent("harness-case21-worktree-20261116-r1",
                        "primary-oncology-specialist", trace)
    if not record["messages"]:
        snapshot = trace.parent / "primary_trace_snapshot.json"
        if snapshot.exists():
            record = json.loads(snapshot.read_text(encoding="utf-8"))["agents"][0]
    context = schema_repair_checkpoint_context(record["messages"], "PrimaryOncologyOutputV2")
    if context is None:
        pytest.skip("Optional saved Case21 trace does not contain a rejected Output call")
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
                        "extraction_method": "error", "schema_recovery_available": True}],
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


def test_structured_completion_total_prompt_is_bounded_with_explicit_omissions(monkeypatch):
    import core.v9_orchestrator_graph as graph

    class LargeInitialAgent:
        def stream(self, payload, **kwargs):
            yield {"messages": [AIMessage(content="R" * 110000)]}

    model = FallbackModel({"assessment": "bounded large completion"})
    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: LargeInitialAgent())
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": model, "system_prompt": "Submit FakeOutput",
        "response_format": SimpleNamespace(schema=type("FakeOutput", (), {})),
    })
    record = graph.call_specialist({
        "agent_name": "imaging-specialist", "patient_input": "P" * 110000,
        "clinical_context": "D" * 110000,
    })["sa_outputs"][0]
    prompt = model.call.calls[0][-1].content
    assert len(prompt) < graph.MAX_STRUCTURED_COMPLETION_CHARS + 1000
    payload = json.loads(prompt.split(
        "Do not call tools or reconstruct conversation-history artifacts.\n\n", 1)[1])
    omitted = {row["field"] for row in payload["completion_context_omissions"]}
    assert {"patient_record", "derived_clinical_context",
            "incomplete_agent_result"}.issubset(omitted)
    assert record["output"] == {"assessment": "bounded large completion"}


def test_bounded_completion_covers_large_revision_and_prior_output_fields():
    from core.v9_orchestrator_graph import MAX_STRUCTURED_COMPLETION_CHARS, _serialize_bounded_completion
    payload = json.loads(_serialize_bounded_completion({
        "patient_record": "synthetic",
        "derived_clinical_context": "synthetic",
        "revision_request": "V" * 110000,
        "targeted_additional_context": "C" * 110000,
        "prior_output_requiring_correction": {"large": "O" * 110000},
        "incomplete_agent_result": {"_error": "no fresh output"},
    }))
    assert len(json.dumps(payload, ensure_ascii=False)) <= MAX_STRUCTURED_COMPLETION_CHARS
    omitted = {row["field"] for row in payload["completion_context_omissions"]}
    assert {"targeted_additional_context",
            "prior_output_requiring_correction"}.issubset(omitted)
    assert "revision_request" not in omitted
    assert payload["revision_request"] == "V" * 110000


def test_bounded_revision_preserves_large_prior_clinical_fields():
    import core.v9_orchestrator_graph as graph
    from core.evidence_policy import evidence_context

    prior = {
        "pharmacy_assessment": {
            "evidence_support_matrix": [{
                "option_ids": ["PO-B"],
                "component_names": ["帕博利珠单抗 (pembrolizumab)（条件性组件）"],
                "support": "partial",
            }],
            "evidence_obligations": [{
                "obligation_id": "PHO-08", "status": "partial_content",
            }],
        },
        "pharmacy_citations": [{
            "claim_id": "ph_large", "claim": "retain the clinical claim",
            "evidence_handle": "E-large",
            "source_core_summary": "S" * 190000,
            "tool_args_json": json.dumps({"large_replay": "R" * 50000}),
        }],
    }
    model = FallbackModel({"assessment": "targeted correction"})
    with evidence_context({"evidence_handoff_version": "1.0.0"}):
        graph._run_bounded_clinical_structured_completion(
            model, "Submit FakeOutput", "oncology-pharmacy-specialist",
            type("FakeOutput", (), {}), "synthetic patient",
            {"is_revision": True, "prior_output": prior,
             "clinical_context": "D" * 110000},
            [], [], True, "correct one finding", "targeted context", {}, None,
        )
    prompt = model.call.calls[0][-1].content
    payload = json.loads(prompt.split(
        "Do not call tools or reconstruct conversation-history artifacts.\n\n", 1)[1])
    projected = payload["prior_output_requiring_correction"]
    assert projected["pharmacy_assessment"]["evidence_support_matrix"] == prior[
        "pharmacy_assessment"]["evidence_support_matrix"]
    assert projected["pharmacy_assessment"]["evidence_obligations"] == prior[
        "pharmacy_assessment"]["evidence_obligations"]
    citation = projected["pharmacy_citations"][0]
    assert citation["claim"] == "retain the clinical claim"
    assert len(citation["source_core_summary"]) < 10000
    assert citation["source_core_summary_projection"]["original_chars"] == 190000
    assert citation["source_core_summary_projection"]["read_required"] is True
    assert "R" * 1000 not in prompt
    assert not any(row.get("field") == "prior_output_requiring_correction"
                   for row in payload.get("completion_context_omissions", []))
    assert "cannot execute read_request" in payload["prior_output_projection_semantics"]


def test_bounded_completion_without_checkpoint_keeps_revision_tasks():
    import core.v9_orchestrator_graph as graph
    model = FallbackModel({"assessment": "corrected without checkpoint"})
    graph._run_bounded_clinical_structured_completion(
        model, "Submit FakeOutput", "imaging-specialist",
        type("FakeOutput", (), {}), "synthetic patient",
        {"is_revision": True, "prior_output": {"assessment": "old"}},
        [], [], False, "NO_CHECKPOINT_REVISION_TASK", "NO_CHECKPOINT_TASK_CONTEXT", {}, None,
    )
    prompt = model.call.calls[0][-1].content
    payload = json.loads(prompt.split(
        "Do not call tools or reconstruct conversation-history artifacts.\n\n", 1)[1])
    assert payload["revision_request"] == "NO_CHECKPOINT_REVISION_TASK"
    assert payload["targeted_additional_context"] == "NO_CHECKPOINT_TASK_CONTEXT"


def test_bounded_completion_rejects_an_empty_structured_response():
    import core.v9_orchestrator_graph as graph

    model = FallbackModel(None)
    with pytest.raises(graph.SchemaContractValidationError,
                       match="returned no structured Output"):
        graph._run_bounded_clinical_structured_completion(
            model, "Submit FakeOutput", "imaging-specialist",
            type("FakeOutput", (), {}), "synthetic patient", {},
            [], [], False, "", "", {}, None,
        )
    assert len(model.call.calls) == 1


def test_bounded_revision_compacts_auxiliary_context_before_prior_output():
    import core.v9_orchestrator_graph as graph
    from core.evidence_policy import evidence_context

    prior = {
        "pharmacy_assessment": {
            "clinical_summary": "N" * 30000,
            "evidence_support_matrix": [{"option_ids": ["PO-B"], "support": "partial"}],
        },
        "pharmacy_citations": [],
    }
    model = FallbackModel({"assessment": "targeted correction"})
    with evidence_context({"evidence_handoff_version": "1.0.0"}):
        graph._run_bounded_clinical_structured_completion(
            model, "Submit FakeOutput", "oncology-pharmacy-specialist",
            type("FakeOutput", (), {}), "synthetic patient",
            {"is_revision": True, "prior_output": prior,
             "clinical_context": "D" * 110000},
            [], [], True, "V" * 20000, "C" * 110000, {}, None,
        )
    prompt = model.call.calls[0][-1].content
    assert len(prompt) < graph.MAX_STRUCTURED_COMPLETION_CHARS + 1000
    payload = json.loads(prompt.split(
        "Do not call tools or reconstruct conversation-history artifacts.\n\n", 1)[1])
    assert payload["prior_output_requiring_correction"] == prior
    omitted = {row["field"] for row in payload["completion_context_omissions"]}
    assert {"derived_clinical_context", "targeted_additional_context"}.issubset(omitted)
    assert "revision_request" not in omitted
    assert payload["revision_request"] == "V" * 20000
    assert "prior_output_requiring_correction" not in omitted


def test_bounded_revision_fails_before_model_if_prior_output_cannot_fit():
    import core.v9_orchestrator_graph as graph
    from core.evidence_policy import evidence_context

    prior = {
        "pharmacy_assessment": {"evidence_support_matrix": [{"option_ids": ["PO-B"]}]},
        "pharmacy_citations": [{
            "claim_id": "ph_unrecoverable", "claim": "patient observation",
            "source_core_summary": "U" * 190000,
        }],
    }
    model = FallbackModel({"assessment": "must not be called"})
    with evidence_context({"evidence_handoff_version": "1.0.0"}):
        with pytest.raises(graph.SchemaContractValidationError, match="cannot omit the prior"):
            graph._run_bounded_clinical_structured_completion(
                model, "Submit FakeOutput", "oncology-pharmacy-specialist",
                type("FakeOutput", (), {}), "synthetic patient",
                {"is_revision": True, "prior_output": prior,
                 "clinical_context": "D" * 110000},
                [], [], True, "correct one finding", "targeted context", {}, None,
            )
    assert model.call.calls == []


def test_bounded_completion_omits_oversized_sources_without_truncating_handles():
    from core.v9_orchestrator_graph import MAX_STRUCTURED_COMPLETION_CHARS, _serialize_bounded_completion
    payload = json.loads(_serialize_bounded_completion({
        "patient_record": "synthetic",
        "executed_evidence_workset": {
            "kind": "executed_evidence_workset", "sources_omitted": 0,
            "sources": [{"source_handle": "H" * 190000, "reads": [], "covered_ranges": []}],
        },
        "recent_checkpoint_messages": [],
    }))
    assert len(json.dumps(payload, ensure_ascii=False)) <= MAX_STRUCTURED_COMPLETION_CHARS
    assert payload["executed_evidence_workset"]["sources"] == []
    assert payload["executed_evidence_workset"]["sources_omitted"] == 1
    assert any(row.get("omitted_source_count") == 1
               for row in payload["completion_context_omissions"])


def test_tool_receipt_json_is_not_accepted_as_specialist_output(monkeypatch):
    import core.v9_orchestrator_graph as graph
    evidence = json.dumps({
        "status": "success", "evidence_handle": "E-read-1", "offset": 0,
        "continuation_handle": "E-source", "text": "actual executed evidence",
        "next_read": None,
    })
    messages = [
        AIMessage(content="", tool_calls=[{
            "name": "fetch_evidence_receipt", "id": "read-1", "args": {"receipt_id": "E-source"},
        }]),
        ToolMessage(content=evidence, tool_call_id="read-1", name="fetch_evidence_receipt"),
    ]

    class ReceiptOnlyAgent:
        def stream(self, *args, **kwargs):
            yield {"messages": messages}

    model = FallbackModel({"assessment": "structured from executed checkpoint"})
    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: ReceiptOnlyAgent())
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": model, "system_prompt": "Submit FakeOutput",
        "response_format": SimpleNamespace(schema=type("FakeOutput", (), {})),
    })
    record = call_specialist({"agent_name": "imaging-specialist", "patient_input": "synthetic"})["sa_outputs"][0]
    assert record["output"] == {"assessment": "structured from executed checkpoint"}
    assert record["extraction_method"] == "direct_structured_completion"
    prompt = model.call.calls[0][-1].content
    assert "actual executed evidence" in prompt
    assert "executed_evidence_workset" in prompt


def test_pharmacy_bounded_completion_requires_linking_actual_reads():
    import core.v9_orchestrator_graph as graph

    evidence = json.dumps({
        "status": "success", "evidence_handle": "E-pharmacy-read", "offset": 0,
        "continuation_handle": "E-label:section:dosage_administration",
        "text": "Actual label dosage and administration text", "next_read": None,
    })
    messages = [
        AIMessage(content="", tool_calls=[{
            "name": "fetch_evidence_receipt", "id": "read-1",
            "args": {"receipt_id": "E-label:section:dosage_administration"},
        }]),
        ToolMessage(content=evidence, tool_call_id="read-1", name="fetch_evidence_receipt"),
    ]
    model = FallbackModel({"assessment": "bounded pharmacy completion"})
    graph._run_bounded_clinical_structured_completion(
        model, "Submit FakeOutput", graph.PHARMACY_AGENT,
        type("FakeOutput", (), {}), "synthetic patient", {}, messages, [], False,
        "", "", {}, {"kind": "ToolCallLoopDetected"},
    )
    prompt = model.call.calls[0][-1].content
    assert "E-pharmacy-read" in prompt
    assert "A non-empty sources list proves those sections were read" in prompt
    assert "create a pharmacy_citations row" in prompt
    assert "option_reviews.evidence_ids, evidence_support_matrix.evidence_ids" in prompt
    assert "eligibility_and_safety.rule_evidence_ids" in prompt
    assert "do not describe them as unavailable citations" in prompt


def test_pharmacy_bounded_completion_enforces_actual_read_evidence():
    import core.v9_orchestrator_graph as graph
    from schemas.v6_expert_schemas import OncologyPharmacyOutput

    parameters = [
        "current_medications", "neutrophils", "platelets", "renal_function",
        "hepatic_function", "prior_toxicity", "patient_preferences",
    ]
    output = {
        "reasoning": "bounded pharmacy review",
        "pharmacy_assessment": {
            "evidence_support_matrix": [{
                "clinical_question": "Can the proposed dose be used?", "option_ids": ["PO-01"],
                "component_names": ["drug"], "evidence_ids": [], "support": "uncertain",
                "patient_applicability": "uncertain",
                "limitations_and_next_step": "本次任务未提供任何可用 CitedClaim",
            }],
            "medication_reconciliation": [],
            "option_reviews": [{
                "source_option_id": "PO-01", "status": "conditional",
                "assessment": "Review the actual read label", "limitations": "window limited",
                "evidence_ids": [],
            }],
            "eligibility_and_safety": [], "monitoring_and_reassessment": [],
            "fact_checks": [{"parameter": p, "status": "missing", "assessment": "missing"}
                            for p in parameters],
            "evidence_obligations": [], "findings": [], "limitations": "window limited",
        },
        "pharmacy_citations": [],
    }
    evidence = json.dumps({
        "status": "success", "evidence_handle": "E-pharmacy-read", "offset": 0,
        "continuation_handle": "E-label:section:dosage_administration",
        "text": "Actual label dosage and administration text", "next_read": None,
    })
    messages = [ToolMessage(
        content=evidence, tool_call_id="read-1", name="fetch_evidence_receipt")]

    class Model:
        def __init__(self, response):
            self.call = StructuredCall(response)

        def with_structured_output(self, schema):
            assert schema is OncologyPharmacyOutput
            return self.call

    with pytest.raises(graph.SchemaContractValidationError, match="used no actual read claims") as late:
        graph._run_bounded_clinical_structured_completion(
            Model(output), "Submit pharmacy Output", graph.PHARMACY_AGENT,
            OncologyPharmacyOutput, "synthetic patient", {}, messages, [], False,
            "", "", {}, {"kind": "ToolCallLoopDetected"},
        )
    assert late.value.repair_candidate == output
    with pytest.raises(graph.SchemaContractValidationError, match="used no actual read claims"):
        graph._recover_completed_candidate(
            Model(output), "Submit pharmacy Output", graph.PHARMACY_AGENT, messages,
            OncologyPharmacyOutput, late.value, "synthetic patient", {})

    early_model = Model(output)
    with pytest.raises(graph.SchemaContractValidationError, match="used no actual read claims") as early:
        graph._run_bounded_clinical_structured_completion(
            early_model, "Submit pharmacy Output", graph.PHARMACY_AGENT,
            OncologyPharmacyOutput, "synthetic patient", {}, messages, [], False,
            "", "", output, {"kind": "SpecialistOutputRejected"},
        )
    assert early.value.repair_candidate == output
    assert early_model.call.calls == []

    output["pharmacy_assessment"]["evidence_support_matrix"][0].update({
        "support": "direct", "evidence_ids": ["ph_read"],
        "limitations_and_next_step": "Only the supplied dosage window supports this rule",
    })
    output["pharmacy_assessment"]["option_reviews"][0]["evidence_ids"] = ["ph_read"]
    output["pharmacy_citations"] = [{
        "claim_id": "ph_read", "evidence_handle": "E-pharmacy-read",
        "claim": "The read label window states the administration rule",
        "citation": "DailyMed drug label, dosage and administration",
        "source_core_summary": "Actual label dosage and administration text",
        "evidence_level": "Drug label/Regulatory label", "claim_type": "dose_regimen",
    }]
    completed = graph._run_bounded_clinical_structured_completion(
        Model(output), "Submit pharmacy Output", graph.PHARMACY_AGENT,
        OncologyPharmacyOutput, "synthetic patient", {}, messages, [], False,
        "", "", {}, {"kind": "ToolCallLoopDetected"},
    )
    assert completed["pharmacy_citations"][0]["claim_id"] == "ph_read"
    assert completed["pharmacy_assessment"]["evidence_support_matrix"][0]["evidence_ids"] == ["ph_read"]

    borrowed = json.loads(json.dumps(output))
    borrowed_assessment = borrowed["pharmacy_assessment"]
    borrowed_assessment["evidence_support_matrix"][0]["evidence_ids"] = []
    borrowed_assessment["option_reviews"][0]["evidence_ids"] = []
    borrowed_assessment["findings"] = [{
        "finding_id": "ph_finding", "kind": "source_plan",
        "owner": graph.PHARMACY_AGENT, "location": "evidence_support_matrix",
        "description": "Unrelated source-plan finding", "repair_instruction": "Review the finding",
        "option_ids": ["PO-01"], "evidence_ids": ["ph_read"],
    }]
    with pytest.raises(graph.SchemaContractValidationError, match="direct/partial without linking"):
        graph._run_bounded_clinical_structured_completion(
            Model(borrowed), "Submit pharmacy Output", graph.PHARMACY_AGENT,
            OncologyPharmacyOutput, "synthetic patient", {}, messages, [], False,
            "", "", {}, {"kind": "ToolCallLoopDetected"},
        )

    legitimate = json.loads(json.dumps(output))
    assessment = legitimate["pharmacy_assessment"]
    assessment["evidence_support_matrix"][0].update({
        "support": "uncertain", "evidence_ids": [],
        "limitations_and_next_step": "并非 available_citations 为空：已读窗口未覆盖该具体规则",
    })
    assessment["option_reviews"][0]["evidence_ids"] = []
    assessment["evidence_obligations"] = [{
        "obligation_id": "P-01", "option_ids": ["PO-01"], "drug_or_regimen": "drug",
        "purpose": "implementation", "status": "partial_content",
        "receipt_ids": ["E-pharmacy-read"],
        "explanation": "The actual read window does not cover the requested rule",
    }]
    legitimate["pharmacy_citations"] = []
    completed = graph._run_bounded_clinical_structured_completion(
        Model(legitimate), "Submit pharmacy Output", graph.PHARMACY_AGENT,
        OncologyPharmacyOutput, "synthetic patient", {}, messages, [], False,
        "", "", {}, {"kind": "ToolCallLoopDetected"},
    )
    assert completed["pharmacy_citations"] == []

    assessment["evidence_support_matrix"][0]["support"] = "direct"
    with pytest.raises(graph.SchemaContractValidationError, match="direct/partial without linking"):
        graph._run_bounded_clinical_structured_completion(
            Model(legitimate), "Submit pharmacy Output", graph.PHARMACY_AGENT,
            OncologyPharmacyOutput, "synthetic patient", {}, messages, [], False,
            "", "", {}, {"kind": "ToolCallLoopDetected"},
        )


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
    assert '"claim": "Lesion shrank"' in text
    assert '"claim": "Decompression is an option"' in text
    assert '"dual_track_verified": true' in text
    assert '"verification_method": "vlm_dual_track"' in text
    assert '"document_id": "synthetic-image"' in text
    assert "large surgical physical passage" not in text
    assert "surgical replay arguments" not in text
    assert "full historical reasoning" not in text
    assert "large physical passage" not in text
    assert "full replay arguments" not in text
    assert "own output must stay" not in text
    assert "not clinical content" not in text
    assert "unavailable_for_clinical_revision" not in text
    assert len(text) < 10_000


def test_large_revision_source_is_line_navigable_and_lossless():
    from core.revision_context import revision_source_context
    records = [{
        "agent": "imaging-specialist", "output_id": "image-large", "source_revision": 0,
        "status": "success", "extraction_method": "structured_response",
        "output": {"imaging_citations": [{
            "claim_id": f"image-{index}", "claim": f"decision-{index}-" + "x" * 800,
        } for index in range(150)]},
    }]
    text = revision_source_context(records, "primary-oncology-specialist")
    assert len(text) > 100_000
    assert max(map(len, text.splitlines())) < 1_000
    restored = json.loads(text)
    assert [claim["claim_id"] for claim in restored["clinical_output"]["imaging_citations"]] == [
        f"image-{index}" for index in range(150)]


def test_revision_line_formatting_does_not_reduce_semantic_capacity():
    from core.revision_context import MAX_REVISION_CONTEXT_CHARS, revision_source_context
    records = [{
        "agent": "imaging-specialist", "output_id": "image-capacity", "source_revision": 0,
        "status": "success", "extraction_method": "structured_response",
        "output": {"imaging_citations": [{
            "claim_id": f"image-{index}", "claim": f"decision-{index}-" + "x" * 800,
        } for index in range(220)]},
    }]
    text = revision_source_context(records, "primary-oncology-specialist")
    assert len(text) <= MAX_REVISION_CONTEXT_CHARS
    assert len(json.loads(text)["clinical_output"]["imaging_citations"]) == 220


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
        assert '"location_details": "stable"' in state["revision_context"]
        assert state["source_revision"] >= 1
    assert output["reasoning"].startswith("history history")


def test_preflight_reuses_downstream_projection_without_mutating_source(monkeypatch, tmp_path):
    import core.v9_orchestrator_graph as graph
    long_source = "FULL REPLAY SOURCE " * 500
    output = {
        "histology": "clinical field remains",
        "oncology_citations": [{
            "claim_id": "po-1", "claim": "clinical claim remains",
            "citation": "synthetic source", "evidence_handle": "E-source",
            "source_core_summary": long_source,
            "tool_args": {"query": "replay payload must leave preflight"},
            "tool_name": "fetch_evidence_receipt",
        }],
    }
    captured = {}

    class Structured:
        def invoke(self, messages):
            captured["messages"] = messages
            return SimpleNamespace(model_dump=lambda: {
                "scanner_false_positive": True, "continue_pipeline": True,
                "rationale": "synthetic", "revision_requests": [],
            })

    class Client:
        def with_structured_output(self, schema):
            return Structured()

    monkeypatch.setattr(graph, "get_brain_client_langchain", lambda: Client())
    monkeypatch.setattr(graph, "_scan_sa_evidence_coverage", lambda state: ["synthetic signal"])
    monkeypatch.chdir(tmp_path)
    graph.node_orchestrator_sa_preflight_review({
        "patient_input": "synthetic", "run_contract_context": {},
        "sa_outputs": [{"agent": "primary-oncology-specialist", "output": output,
                        "output_id": "test/primary/0", "source_revision": 0,
                        "status": "success", "extraction_method": "structured_response"}],
        "sa_revision_tasks": {}, "sa_revision_requests": [],
    })
    prompt = captured["messages"][0].content
    assert "# SA Preflight Review Skill" in prompt
    assert "clinical field remains" in prompt and "clinical claim remains" in prompt
    assert "FULL REPLAY SOURCE" in prompt
    assert long_source not in prompt
    assert "replay payload must leave preflight" not in prompt
    assert "must not treat preview truncation as missing evidence" in prompt
    assert output["oncology_citations"][0]["source_core_summary"] == long_source
    assert output["oncology_citations"][0]["tool_args"]["query"] == "replay payload must leave preflight"


def test_pharmacy_revision_dispatch_does_not_duplicate_upstream_output():
    import core.v9_orchestrator_graph as graph
    marker = "UNIQUE_UPSTREAM_CLINICAL_OBSERVATION"
    state = {
        "patient_input": "synthetic",
        "run_contract_context": {
            "pharmacy_review_v1": True,
            "pharmacy_execution_mode": graph.PHARMACY_STABLE_EXECUTION,
        },
        "sa_revision_requests": [{
            "agent": graph.PHARMACY_AGENT, "finding_id": "ph-task",
            "instruction": "Correct the current pharmacy task",
        }],
        "sa_outputs": [{
            "agent": "primary-oncology-specialist", "source_revision": 0,
            "status": "success", "output_id": "test/primary/0",
            "extraction_method": "structured_response",
            "output": {"histology": marker},
        }, {
            "agent": graph.PHARMACY_AGENT, "source_revision": 0,
            "status": "success", "output_id": "test/pharmacy/0",
            "extraction_method": "structured_response", "output": {},
        }],
        "evidence_receipts": [],
    }
    send = graph.dispatch_sa_revisions(state)[0]
    assert send.arg["agent_name"] == graph.PHARMACY_AGENT
    assert send.arg["revision_context"] == ""
    assert send.arg["clinical_context"].count(marker) == 1
    assert send.arg["review_upstream_outputs"] == state["sa_outputs"]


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
    assert state["revision_context"] == ""
    assert "Unclosed repair tasks" in state["revision_reason"]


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


def test_unscoped_completion_boundary_is_a_lightweight_passthrough():
    from core.clinical_sa_middleware import ClinicalOutputBoundaryMiddleware, clinical_middleware_stack
    class Request:
        system_message = SystemMessage(content=[{"type": "text", "text": "skills"}])
        def override(self, **kwargs):
            return type("Request", (), kwargs)()
    seen = []
    stack = clinical_middleware_stack(None, None, [])
    assert [type(item) for item in stack] == [ClinicalOutputBoundaryMiddleware]
    stack[0].wrap_model_call(Request(), lambda request: seen.append(request.system_message.text))
    assert "Do not read /conversation_history/" not in seen[0]
    assert "exact /conversation_history/ path" in seen[0]
    assert "do not browse unrelated history" in seen[0]
    assert "submit it now" in seen[0]
    assert seen[0].startswith("skills")


def test_scoped_clinical_agent_accepts_single_summarizer():
    """No LLM call: actual scoped factory wiring must pass middleware validation."""
    from langchain_core.tools import tool
    from pydantic import BaseModel
    from core.clinical_sa_middleware import create_clinical_agent
    from core.schema_utils import make_tool_strategy
    from utils.llm_factory import get_subagent_client_langchain
    class FakeOutput(BaseModel):
        assessment: str
    @tool
    def noop() -> str:
        """No-operation tool for factory-only graph construction."""
        return "noop"
    model = get_subagent_client_langchain()
    agent = create_clinical_agent(
        model=model,
        name="primary-oncology-specialist",
        tools=[noop],
        response_format=make_tool_strategy(FakeOutput),
    )
    assert agent is not None


def test_session_inspector_resolves_frozen_thread_before_legacy_alias(tmp_path):
    from scripts.query_session_state import resolve_session_thread_id
    path = tmp_path / "session.db"
    with sqlite3.connect(path) as conn:
        conn.execute("create table checkpoints (thread_id text)")
        conn.execute("insert into checkpoints values ('frozen-case19-r1')")
    assert resolve_session_thread_id(str(path), "frozen-case19-r1") == "frozen-case19-r1"


def test_specialist_thread_config_carries_agent_identity_for_inner_model_metrics(monkeypatch):
    import core.v9_orchestrator_graph as graph
    call = {"name": "FakeOutput", "id": "out-metadata", "args": {"assessment": "done"}}
    seen = []

    class MetadataAgent:
        def get_state(self, config):
            return SimpleNamespace(values={})

        def stream(self, payload, **kwargs):
            seen.append(kwargs["config"])
            yield {"messages": [AIMessage(content="", tool_calls=[call]),
                                ToolMessage(content="Output accepted", tool_call_id=call["id"])]}

    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: MetadataAgent())
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": None, "system_prompt": "Submit FakeOutput",
        "response_format": SimpleNamespace(schema=type("FakeOutput", (), {})),
    })
    record = call_specialist({
        "agent_name": "primary-oncology-specialist", "patient_input": "synthetic",
    })["sa_outputs"][0]
    assert record["status"] == "success"
    assert seen[0]["metadata"]["agent_name"] == "primary-oncology-specialist"


def _real_guarded_specialist(monkeypatch, model, schema):
    import core.v9_orchestrator_graph as graph
    from langgraph.checkpoint.memory import InMemorySaver
    from core.clinical_sa_middleware import create_clinical_agent
    from core.schema_utils import make_tool_strategy

    def factory(**kwargs):
        kwargs["checkpointer"] = InMemorySaver()
        return create_clinical_agent(**kwargs)

    monkeypatch.setattr(graph, "create_deep_agent", factory)
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": model, "system_prompt": "Submit the structured result",
        "name": "imaging-specialist", "tools": [],
        "response_format": make_tool_strategy(schema),
    })
    return graph


def test_real_agent_rejected_output_goes_directly_to_schema_repair(monkeypatch):
    from typing import Literal
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from pydantic import BaseModel, Field

    class GuardedOutput(BaseModel):
        status: Literal["valid"]

    class RejectedModel(FakeMessagesListChatModel):
        ordinary_requests: int = 0
        repair_requests: int = 0

        def bind_tools(self, tools, **kwargs):
            return self

        def _generate(self, messages, *args, **kwargs):
            self.ordinary_requests += 1
            return super()._generate(messages, *args, **kwargs)

        def with_structured_output(self, schema):
            model = self
            class Repair:
                def invoke(self, messages):
                    model.repair_requests += 1
                    assert "not a confirmed permanent stop" in messages[-1].content
                    return GuardedOutput(status="valid")
            return Repair()

    model = RejectedModel(responses=[
        AIMessage(content="", tool_calls=[{
            "name": "GuardedOutput", "id": "rejected-output",
            "args": {"status": "not a confirmed permanent stop"}, "type": "tool_call",
        }]),
        AIMessage(content="This ordinary continuation must never be requested"),
    ])
    graph = _real_guarded_specialist(monkeypatch, model, GuardedOutput)
    record = graph.call_specialist({
        "agent_name": "imaging-specialist", "patient_input": "synthetic",
    })["sa_outputs"][0]
    assert model.ordinary_requests == 1
    assert model.repair_requests == 1
    assert record["execution_stop"]["kind"] == "SpecialistOutputRejected"
    assert record["extraction_method"] == "direct_structured_completion"
    assert record["output"] == {"status": "valid"}


def test_real_agent_model_budget_prevents_forty_first_request(monkeypatch):
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from pydantic import BaseModel

    class GuardedOutput(BaseModel):
        status: str

    class LoopModel(FakeMessagesListChatModel):
        ordinary_requests: int = 0
        repair_requests: int = 0

        def bind_tools(self, tools, **kwargs):
            return self

        def _generate(self, messages, *args, **kwargs):
            self.ordinary_requests += 1
            return super()._generate(messages, *args, **kwargs)

        def with_structured_output(self, schema):
            model = self
            class Completion:
                def invoke(self, messages):
                    model.repair_requests += 1
                    assert "SpecialistExecutionBudgetExceeded" in messages[-1].content
                    return GuardedOutput(status="bounded completion")
            return Completion()

    model = LoopModel(responses=[AIMessage(content="", tool_calls=[{
        "name": "read_file", "args": {"file_path": f"/large_tool_results/missing-{index}"},
        "id": f"read-{index}", "type": "tool_call",
    }]) for index in range(41)])
    graph = _real_guarded_specialist(monkeypatch, model, GuardedOutput)
    record = graph.call_specialist({
        "agent_name": "imaging-specialist", "patient_input": "synthetic",
    })["sa_outputs"][0]
    assert model.ordinary_requests == 40
    assert model.repair_requests == 1
    assert record["execution_stop"]["kind"] == "SpecialistExecutionBudgetExceeded"
    assert record["output"] == {"status": "bounded completion"}


def test_revision_budget_completion_does_not_recover_pre_admission_rejection(monkeypatch):
    import core.v9_orchestrator_graph as graph
    prior = [
        AIMessage(content="", tool_calls=[{
            "name": "FakeOutput", "id": "old-rejected", "args": {"assessment": "old incomplete"},
        }]),
        ToolMessage(content="Error: old contract failure", tool_call_id="old-rejected"),
        AIMessage(content="", tool_calls=[{
            "name": "FakeOutput", "id": "old-admitted", "args": {"assessment": "admitted initial"},
        }]),
        ToolMessage(content="Output accepted", tool_call_id="old-admitted"),
    ]

    class RevisionAgent:
        def get_state(self, config):
            return SimpleNamespace(values={"messages": prior})

        def stream(self, payload, **kwargs):
            assert payload is not None
            yield {"messages": [*prior, AIMessage(content="current revision unfinished")]}

    model = FallbackModel({"assessment": "bounded current revision"})
    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: RevisionAgent())
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": model, "system_prompt": "Submit FakeOutput",
        "response_format": SimpleNamespace(schema=type("FakeOutput", (), {})),
    })
    record = graph.call_specialist({
        "agent_name": "imaging-specialist", "patient_input": "synthetic",
        "is_revision": True, "source_revision": 1,
        "revision_reason": "CURRENT_REVISION_REQUIREMENT",
    })["sa_outputs"][0]
    prompt = model.call.calls[0][-1].content
    assert "CURRENT_REVISION_REQUIREMENT" in prompt
    assert "checkpoint_rejected_output_schema_repair" not in prompt
    assert "old contract failure" not in prompt
    assert record["output"] == {"assessment": "bounded current revision"}


@pytest.mark.parametrize("checkpoint_available", [True, False])
def test_clinical_revision_task_survives_support_context_eviction(monkeypatch, checkpoint_available):
    import core.v9_orchestrator_graph as graph
    prior = [
        AIMessage(content="", tool_calls=[{
            "name": "FakeOutput", "id": "old-rejected", "args": {"assessment": "old rejected"},
        }]),
        ToolMessage(content="Error: old contract failure", tool_call_id="old-rejected"),
    ] if checkpoint_available else []
    new_call = {
        "name": "FakeOutput", "id": "revision-output", "args": {"assessment": "clinically revised"},
    }
    seen = {}

    class RevisionAgent:
        def get_state(self, config):
            return SimpleNamespace(values={"messages": prior})

        def stream(self, payload, **kwargs):
            seen["payload"] = payload
            yield {"messages": [*prior, AIMessage(content="", tool_calls=[new_call])]}
            yield {"messages": [*prior, AIMessage(content="", tool_calls=[new_call]),
                                ToolMessage(content="Output accepted", tool_call_id="revision-output")]}

    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: RevisionAgent())
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": None, "system_prompt": "Submit FakeOutput",
        "response_format": SimpleNamespace(schema=type("FakeOutput", (), {})),
    })
    record = graph.call_specialist({
        "agent_name": "imaging-specialist", "patient_input": "synthetic",
        "is_revision": True, "source_revision": 1,
        "revision_reason": "CURRENT_BINDING_C1_REQUIREMENT",
        "revision_context": "CURRENT_BINDING_C1_CONTEXT",
        "clinical_context": "CURRENT_BINDING_C1_CLINICAL_CONTEXT\n" + "D" * 205000,
    })["sa_outputs"][0]
    task, supporting = seen["payload"]["messages"]
    assert task.content.startswith("=== TARGETED REVISION REQUEST")
    assert "CURRENT_BINDING_C1_REQUIREMENT" in task.content
    assert "CURRENT_BINDING_C1_CLINICAL_CONTEXT" in supporting.content
    assert "CURRENT_BINDING_C1_CONTEXT" in supporting.content
    assert "Do not read /conversation_history/" not in task.content
    assert len(supporting.content) > 200000

    from deepagents.middleware.filesystem import _build_truncated_human_message
    model_support = _build_truncated_human_message(
        supporting, "/conversation_history/test.md").content
    assert "CURRENT_BINDING_C1_REQUIREMENT" not in model_support
    assert "CURRENT_BINDING_C1_REQUIREMENT" in task.content
    if checkpoint_available:
        assert "Address the targeted tasks before exploring supporting context" in task.content
    else:
        assert "checkpoint unavailable" in task.content
    assert record["output"] == {"assessment": "clinically revised"}
    assert record["extraction_method"] == "tool_calls"


@pytest.mark.parametrize("failure_mode", ["raw_text", "execution_error"])
def test_revision_completion_never_repairs_old_rejected_output(monkeypatch, failure_mode):
    import core.v9_orchestrator_graph as graph
    from core.clinical_sa_middleware import SpecialistExecutionBudgetExceeded
    prior = [
        AIMessage(content="", tool_calls=[{
            "name": "FakeOutput", "id": "old-rejected", "args": {"assessment": "old rejected"},
        }]),
        ToolMessage(content="Error: old contract failure", tool_call_id="old-rejected"),
    ]

    class RevisionAgent:
        def get_state(self, config):
            return SimpleNamespace(values={"messages": prior})

        def stream(self, payload, **kwargs):
            if failure_mode == "execution_error":
                raise SpecialistExecutionBudgetExceeded("current revision budget exhausted")
            yield {"messages": [*prior, AIMessage(content="CURRENT_RAW_REVISION")]}

    model = FallbackModel({"assessment": "bounded current revision"})
    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: RevisionAgent())
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": model, "system_prompt": "Submit FakeOutput",
        "response_format": SimpleNamespace(schema=type("FakeOutput", (), {})),
    })
    record = graph.call_specialist({
        "agent_name": "imaging-specialist", "patient_input": "synthetic",
        "is_revision": True, "source_revision": 1,
        "revision_reason": "CURRENT_REVISION_REQUIREMENT",
    })["sa_outputs"][0]
    prompt = model.call.calls[0][-1].content
    assert "CURRENT_REVISION_REQUIREMENT" in prompt
    assert "checkpoint_rejected_output_schema_repair" not in prompt
    assert "old contract failure" not in prompt
    if failure_mode == "raw_text":
        assert "CURRENT_RAW_REVISION" in prompt
    else:
        assert record["execution_stop"]["kind"] == "SpecialistExecutionBudgetExceeded"
    assert record["output"] == {"assessment": "bounded current revision"}
    assert record["extraction_method"] == "direct_structured_completion"


def test_revision_retry_before_first_event_does_not_duplicate_task_messages(monkeypatch):
    import core.v9_orchestrator_graph as graph
    output_call = {
        "name": "FakeOutput", "id": "revision-output",
        "args": {"assessment": "revised after retry"},
    }

    class PreEventRetryAgent:
        def __init__(self):
            self.messages = []
            self.payloads = []

        def get_state(self, config):
            return SimpleNamespace(values={"messages": self.messages})

        def stream(self, payload, **kwargs):
            self.payloads.append(payload)
            if len(self.payloads) == 1:
                self.messages.extend(payload["messages"])
                raise RuntimeError("429 too many requests")
            assert payload is None
            yield {"messages": [*self.messages, AIMessage(content="", tool_calls=[output_call]),
                                ToolMessage(content="Output accepted", tool_call_id="revision-output")]}

    agent = PreEventRetryAgent()
    monkeypatch.setattr(graph.time, "sleep", lambda _: None)
    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: agent)
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": None, "system_prompt": "Submit FakeOutput",
        "response_format": SimpleNamespace(schema=type("FakeOutput", (), {})),
    })
    record = graph.call_specialist({
        "agent_name": "imaging-specialist", "patient_input": "synthetic",
        "is_revision": True, "source_revision": 1,
        "revision_reason": "PRE_EVENT_RETRY_TASK",
    })["sa_outputs"][0]
    assert len(agent.payloads) == 2
    assert agent.payloads[1] is None
    assert sum("PRE_EVENT_RETRY_TASK" in message.content for message in agent.messages) == 1
    assert record["output"] == {"assessment": "revised after retry"}


def test_transport_retry_shares_model_budget_and_never_restarts_at_zero(monkeypatch):
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langgraph.checkpoint.memory import InMemorySaver
    from pydantic import BaseModel
    from core.clinical_sa_middleware import create_clinical_agent
    from core.schema_utils import make_tool_strategy
    import core.v9_orchestrator_graph as graph

    class GuardedOutput(BaseModel):
        status: str

    class RetryModel(FakeMessagesListChatModel):
        ordinary_requests: int = 0
        repair_requests: int = 0

        def bind_tools(self, tools, **kwargs):
            return self

        def _generate(self, messages, *args, **kwargs):
            self.ordinary_requests += 1
            if self.ordinary_requests == 3:
                raise RuntimeError("429 too many requests")
            return super()._generate(messages, *args, **kwargs)

        def with_structured_output(self, schema):
            model = self
            class Completion:
                def invoke(self, messages):
                    model.repair_requests += 1
                    assert "SpecialistExecutionBudgetExceeded" in messages[-1].content
                    return GuardedOutput(status="bounded after retry")
            return Completion()

    model = RetryModel(responses=[
        AIMessage(content="", tool_calls=[{
            "name": "read_file", "args": {"file_path": "/large_tool_results/retry-1"},
            "id": "retry-read-1", "type": "tool_call",
        }]),
        AIMessage(content="", tool_calls=[{
            "name": "read_file", "args": {"file_path": "/large_tool_results/retry-2"},
            "id": "retry-read-2", "type": "tool_call",
        }]),
        AIMessage(content="transport failure is raised before this placeholder"),
        AIMessage(content="budget reset must never reach this request"),
    ])
    checkpointer = InMemorySaver()
    monkeypatch.setattr(graph, "SA_MAX_STEPS", 3)
    monkeypatch.setattr(graph.time, "sleep", lambda _: None)
    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: create_clinical_agent(
        **{**kwargs, "checkpointer": checkpointer}))
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": model, "system_prompt": "Submit the structured result",
        "name": "imaging-specialist", "tools": [],
        "response_format": make_tool_strategy(GuardedOutput),
    })
    record = graph.call_specialist({
        "agent_name": "imaging-specialist", "patient_input": "synthetic",
    })["sa_outputs"][0]
    assert model.ordinary_requests == 3
    assert model.repair_requests == 1
    assert record["execution_stop"]["kind"] == "SpecialistExecutionBudgetExceeded"
    assert record["output"] == {"status": "bounded after retry"}


def test_retry_checkpoint_read_failure_cannot_admit_stale_structured_response(monkeypatch):
    import core.v9_orchestrator_graph as graph
    old_call = {"name": "FakeOutput", "id": "stale-output", "args": {"assessment": "STALE CHECKPOINT"}}

    class UnreadableRetryAgent:
        def __init__(self):
            self.state_reads = 0
            self.streams = 0

        def get_state(self, config):
            self.state_reads += 1
            if self.state_reads == 1:
                return SimpleNamespace(values={})
            raise RuntimeError("checkpoint read unavailable")

        def stream(self, payload, **kwargs):
            self.streams += 1
            if self.streams == 1:
                yield {"messages": [AIMessage(content="progress before transport failure")]}
                raise RuntimeError("429 too many requests")
            assert payload is None
            yield {
                "messages": [AIMessage(content="", tool_calls=[old_call]),
                             ToolMessage(content="Output accepted", tool_call_id=old_call["id"])],
                "structured_response": {"assessment": "STALE CHECKPOINT"},
            }

    agent = UnreadableRetryAgent()
    model = FallbackModel({"assessment": "bounded fresh completion"})
    monkeypatch.setattr(graph.time, "sleep", lambda _: None)
    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: agent)
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": model, "system_prompt": "Submit FakeOutput",
        "response_format": SimpleNamespace(schema=type("FakeOutput", (), {})),
    })
    record = graph.call_specialist({
        "agent_name": "imaging-specialist", "patient_input": "synthetic",
    })["sa_outputs"][0]
    assert record["output"] == {"assessment": "bounded fresh completion"}
    assert record["output"]["assessment"] != "STALE CHECKPOINT"
    assert record["extraction_method"] == "direct_structured_completion"
    assert "baseline is unavailable" in model.call.calls[0][-1].content


def test_revision_retry_checkpoint_failure_cannot_accept_old_revision_output(monkeypatch):
    import core.v9_orchestrator_graph as graph
    old_call = {"name": "FakeOutput", "id": "old-revision-output",
                "args": {"assessment": "STALE OLD REVISION"}}
    prior = [AIMessage(content="", tool_calls=[old_call]),
             ToolMessage(content="Output accepted", tool_call_id=old_call["id"])]

    class RevisionRetryAgent:
        def __init__(self):
            self.state_reads = 0
            self.streams = 0

        def get_state(self, config):
            self.state_reads += 1
            if self.state_reads == 1:
                return SimpleNamespace(values={"messages": prior})
            raise RuntimeError("checkpoint read unavailable")

        def stream(self, payload, **kwargs):
            self.streams += 1
            if self.streams == 1:
                yield {"messages": [*prior, AIMessage(content="revision progress before retry")]}
                raise RuntimeError("429 too many requests")
            assert payload is None
            yield {"messages": prior, "structured_response": old_call["args"]}

    agent = RevisionRetryAgent()
    model = FallbackModel({"assessment": "bounded fresh revision"})
    monkeypatch.setattr(graph.time, "sleep", lambda _: None)
    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: agent)
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": model, "system_prompt": "Submit FakeOutput",
        "response_format": SimpleNamespace(schema=type("FakeOutput", (), {})),
    })
    record = graph.call_specialist({
        "agent_name": "imaging-specialist", "patient_input": "synthetic",
        "is_revision": True, "source_revision": 1,
        "revision_reason": "CURRENT REVISION",
    })["sa_outputs"][0]
    assert record["output"] == {"assessment": "bounded fresh revision"}
    assert record["extraction_method"] == "direct_structured_completion"
    assert "CURRENT REVISION" in model.call.calls[0][-1].content



def test_tool_message_json_is_not_extracted_as_specialist_output(monkeypatch):
    import core.v9_orchestrator_graph as graph

    class ToolOnlyAgent:
        def get_state(self, config):
            return SimpleNamespace(values={})

        def stream(self, *args, **kwargs):
            yield {"messages": [ToolMessage(content=json.dumps({
                "status": "duplicate_call_suppressed", "assessment": "not a specialist output",
            }), tool_call_id="duplicate-call")]}

    model = FallbackModel({"assessment": "from bounded completion"})
    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: ToolOnlyAgent())
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": model, "system_prompt": "Submit FakeOutput",
        "response_format": SimpleNamespace(schema=type("FakeOutput", (), {})),
    })
    record = call_specialist({
        "agent_name": "imaging-specialist", "patient_input": "synthetic",
    })["sa_outputs"][0]
    assert record["output"] == {"assessment": "from bounded completion"}
    assert record["extraction_method"] == "direct_structured_completion"
    assert len(model.call.calls) == 1



def test_failed_output_acknowledgement_is_not_clinical_confirmation(monkeypatch):
    import core.v9_orchestrator_graph as graph

    call = {"name": "FakeOutput", "id": "out-failed", "args": {"assessment": "unconfirmed"}}
    messages = [
        AIMessage(content="", tool_calls=[call]),
        ToolMessage(content="Failed to execute structured Output", tool_call_id=call["id"]),
    ]
    assert confirmed_structured_outputs(messages) == []

    class FailedOutputAgent:
        def get_state(self, config):
            return SimpleNamespace(values={})

        def stream(self, *args, **kwargs):
            yield {"messages": messages}

    model = FallbackModel({"assessment": "new bounded completion"})
    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: FailedOutputAgent())
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": model, "system_prompt": "Submit FakeOutput",
        "response_format": SimpleNamespace(schema=type("FakeOutput", (), {})),
    })
    record = call_specialist({
        "agent_name": "imaging-specialist", "patient_input": "synthetic",
    })["sa_outputs"][0]
    assert record["output"] == {"assessment": "new bounded completion"}
    assert record["extraction_method"] == "direct_structured_completion"



def test_output_acknowledgement_uses_case_insensitive_final_state_per_call():
    from core.schema_repair import rejected_output_attempts

    def states(acknowledgements):
        call = {"name": "FakeOutput", "id": "out-state", "args": {"status": "valid"}}
        messages = [AIMessage(content="", tool_calls=[call])]
        messages.extend(ToolMessage(content=content, tool_call_id=call["id"])
                        for content in acknowledgements)
        return (len(confirmed_structured_outputs(messages)),
                len(rejected_output_attempts(messages, "FakeOutput")))

    assert states(["error: schema rejected"]) == (0, 1)
    assert states(["ERROR: schema rejected"]) == (0, 1)
    assert states(["Output accepted", "Failed after earlier acknowledgement"]) == (0, 1)
    assert states(["Failed first", "Output accepted"]) == (1, 0)
    assert states([[{"text": "ERROR: structured output rejected"}]]) == (0, 1)
    assert states(["Output accepted"]) == (1, 0)
