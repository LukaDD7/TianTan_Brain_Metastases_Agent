"""Early formal repair, transport classification and exact request telemetry."""
import json
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from pydantic import BaseModel, Field, ValidationError

from core.schema_repair import (
    project_rejected_output_for_repair, schema_repair_checkpoint_context,
)


class NestedOutput(BaseModel):
    version: int = 1
    field: str
    optional: str | None = None


def test_error_scoped_repair_preserves_linked_fields_without_evidence_prose():
    class Bundle(BaseModel):
        payload_version: int = 2
        narrative: str
        assessment: NestedOutput
        citations: list[dict] = Field(default_factory=list)

    invalid = {
        "payload_version": 2, "narrative": "not part of this defect",
        "assessment": {"field": 7, "optional": "preserve"},
        "citations": [{"claim_id": "c1", "source_core_summary": "long evidence " * 3000,
                       "evidence_handle": "Eexisting"}],
    }
    messages = [AIMessage(content="", tool_calls=[{
        "id": "out-1", "name": "Bundle", "args": invalid,
    }]), ToolMessage(content="Error: Failed to parse data to Bundle", tool_call_id="out-1")]
    try:
        Bundle.model_validate(invalid)
    except ValidationError as exc:
        context = schema_repair_checkpoint_context(messages, "Bundle", validation_error=exc)
    else:
        raise AssertionError("fixture must fail schema validation")
    projected = context["rejected_output"]
    assert projected["assessment"] == {"field": 7, "optional": "preserve"}
    assert "narrative" not in projected
    assert context["rejected_output"] == {
        "payload_version": 2,
        "assessment": {"field": 7, "optional": "preserve"},
        "citations": projected["citations"],
    }
    assert projected["citations"][0]["claim_id"] == "c1"
    assert projected["citations"][0]["evidence_handle"] == "Eexisting"
    assert "long evidence" not in json.dumps(projected)


def test_oversized_projection_fails_closed_instead_of_truncating_structure():
    class Bundle(BaseModel):
        field: str
    invalid = {"field": 1, "large": "x" * 130000}
    try:
        Bundle.model_validate(invalid)
    except ValidationError as exc:
        with pytest.raises(ValueError, match="projection limit"):
            project_rejected_output_for_repair(invalid, exc, Bundle)


def test_admitted_output_does_not_trigger_later_formal_repair():
    from core.schema_repair import rejected_output_validation_error
    class Output(BaseModel):
        value: int
    messages = [
        AIMessage(content="", tool_calls=[{"id": "old", "name": "Output", "args": {"value": "bad"}}]),
        ToolMessage(content="Error: invalid", tool_call_id="old"),
        AIMessage(content="", tool_calls=[{"id": "new", "name": "Output", "args": {"value": 2}}]),
        ToolMessage(content="Output accepted", tool_call_id="new"),
    ]
    assert rejected_output_validation_error(messages, "Output", Output) is None


def test_first_formal_output_rejection_does_not_resume_deepagent(monkeypatch):
    import core.v9_orchestrator_graph as graph
    class Output(BaseModel):
        value: int
    rejected = [AIMessage(content="", tool_calls=[{
        "id": "out-1", "name": "Output", "args": {"value": "wrong"},
    }]), ToolMessage(content="Error: Failed to parse data to Output", tool_call_id="out-1")]
    class Agent:
        def get_state(self, config):
            return SimpleNamespace(values={})
        def stream(self, *args, **kwargs):
            yield {"messages": rejected}
    class Model:
        def with_structured_output(self, schema):
            class Structured:
                def invoke(self, messages):
                    return Output(value=2)
            return Structured()
    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: Agent())
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": Model(), "system_prompt": "repair",
        "response_format": SimpleNamespace(schema=Output)})
    record = graph.call_specialist({
        "agent_name": "imaging-specialist", "patient_input": "synthetic",
        "is_revision": True, "source_revision": 1,
    })["sa_outputs"][0]
    assert record["output"] == {"value": 2}
    assert record["path"] == "direct_schema_repair"
    assert record["formal_repair_attempted"] is True
    assert record["status"] == "success"


def test_formal_repair_schema_mismatch_is_not_retried_as_transport(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from core.schema_repair import SchemaContractValidationError
    calls = []
    def structured_completion(messages):
        calls.append(messages)
        raise SchemaContractValidationError("field is wrong")
    rejected = [AIMessage(content="", tool_calls=[{
        "id": "out-1", "name": "Output", "args": {"value": "wrong"},
    }]), ToolMessage(content="Error: Failed to parse data to Output", tool_call_id="out-1")]
    class Agent:
        def get_state(self, config):
            return SimpleNamespace(values={})
        def stream(self, *args, **kwargs):
            yield {"messages": rejected}
    class Output(BaseModel):
        value: int
    class Model:
        def with_structured_output(self, schema):
            return SimpleNamespace(invoke=structured_completion)
    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: Agent())
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": Model(), "system_prompt": "repair",
        "response_format": SimpleNamespace(schema=Output)})
    record = graph.call_specialist({
        "agent_name": "imaging-specialist", "patient_input": "synthetic",
        "is_revision": True, "source_revision": 1,
    })["sa_outputs"][0]
    assert len(calls) == 1
    assert record["error_type"] == "SchemaContractValidationError"
    assert record["formal_repair_attempted"] is True
    assert record["status"] == "failed"
    assert record["output"]["_error"]


def test_transport_retry_classifier_does_not_use_clinical_error_text():
    from utils.llm_factory import retryable_transport_error
    from openai import APIConnectionError
    from pydantic import BaseModel
    from utils.llm_factory import LLMStallTimeout
    class Output(BaseModel):
        field: str
    try:
        Output.model_validate({"field": 1})
    except ValidationError as exc:
        assert not retryable_transport_error(exc)
    assert not retryable_transport_error(ValueError("429 inside a clinical statement"))
    assert retryable_transport_error(LLMStallTimeout("inactive provider"))
    assert retryable_transport_error(APIConnectionError(request=None))


def test_provider_metrics_correlate_one_request_and_terminal_duration():
    from core.harness_observability import merge_observability, observed_graph_node
    from core.v9_state import MDTState
    from langgraph.graph import StateGraph, START
    from utils.llm_factory import LLMRequestWatchdogCallback
    import uuid

    class Model:
        streaming = False
    callback = LLMRequestWatchdogCallback(Model(), 30)
    builder = StateGraph(MDTState)
    def invoke(state):
        run_id = uuid.uuid4()
        callback.on_chat_model_start({}, [], run_id=run_id,
                                     metadata={"langgraph_node": "inner_sa"})
        callback.on_llm_end(SimpleNamespace(response_metadata={
            "token_usage": {"total_tokens": 7}}), run_id=run_id)
        return {}
    builder.add_node("node_triage", observed_graph_node("node_triage", invoke))
    builder.add_edge(START, "node_triage")
    metrics = builder.compile().invoke({"patient_input": ""})["harness_observability"]
    assert metrics["llm_request_count"] == 1
    assert len(metrics["llm_requests"]) == 1
    row = metrics["llm_requests"][0]
    assert row["node_label"] == "inner_sa"
    assert row["status"] == "complete"
    assert row["request_id"]
    assert row["duration_ms"] >= 0
    assert row["token_usage"]["total_tokens"] == 7


def test_request_records_remain_bounded_after_many_deepagent_turns():
    from core.harness_observability import merge_observability
    result = merge_observability(*[{
        "llm_request_count": 1,
        "llm_requests": [{"request_id": f"r-{index}", "status": "complete"}],
    } for index in range(300)])
    assert result["llm_request_count"] == 300
    assert len(result["llm_requests"]) == 256
