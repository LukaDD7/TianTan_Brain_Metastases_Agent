"""Regression tests for real deepagent stream and structured completion boundaries."""
from types import SimpleNamespace

import sqlite3

from langchain_core.messages import AIMessage, SystemMessage, ToolMessage

from core.structured_revision import confirmed_structured_outputs, fresh_structured_output
from core.v9_orchestrator_graph import _bounded_arbitration_audit, _bounded_report_for_arbitration, call_specialist


class FakeAgent:
    """Stop with a duplicate tool call while an Output ToolMessage exists only in checkpoint."""
    def __init__(self, output_call):
        self.output_call = output_call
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
        assert not self.pending_only, "No early stop: pending Output must finish in-stream"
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
        def stream(self, *args, **kwargs):
            yield {"messages": [AIMessage(content="", tool_calls=[call])]}
            yield {"messages": self.output_messages}

    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: PendingOutputAgent(call))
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
    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: FakeAgent(call))
    monkeypatch.setattr(graph, "clinical_middleware_stack", lambda model, backend, extra: extra or [])
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": None, "system_prompt": "Submit FakeOutput",
        "response_format": SimpleNamespace(schema=type("FakeOutput", (), {})),
    })
    record = call_specialist({"agent_name": "imaging-specialist", "patient_input": "synthetic"})["sa_outputs"][0]
    assert record["output"] == {"assessment": "new"}
    assert record["status"] == "success"
    assert record["extraction_method"] == "tool_calls"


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


def test_pharmacy_revision_input_contains_current_context_exactly_once(monkeypatch):
    import core.v9_orchestrator_graph as graph
    contexts = []

    def capture(state, config=None):
        contexts.append(state)
        return {"sa_outputs": []}

    monkeypatch.setattr(graph, "call_specialist", capture)
    monkeypatch.setattr(graph, "pharmacy_source_context", lambda outputs, patient: {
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
