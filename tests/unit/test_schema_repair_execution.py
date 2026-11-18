"""Execution-only schema repair must not purchase another clinical agent run."""
import json
from pathlib import Path
from types import SimpleNamespace

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from pydantic import BaseModel, Field

from core.schema_repair import schema_repair_checkpoint_context


class SmallOutput(BaseModel):
    status: str
    note: str = ""


def test_repair_context_keeps_output_once_and_only_relevant_feedback():
    receipt = json.dumps({"evidence_receipt_id": "receipt-1", "text": "x" * 30000})
    rejected = {"status": "bad", "note": "y" * 18000}
    messages = [
        HumanMessage(content="record " + "z" * 40000),
        AIMessage(content="", tool_calls=[{"id": "read-1", "name": "fetch_evidence_receipt", "args": {}}]),
        ToolMessage(content=receipt, tool_call_id="read-1"),
        AIMessage(content="", tool_calls=[{"id": "out-1", "name": "SmallOutput", "args": rejected}]),
        ToolMessage(content="Error: status is invalid", tool_call_id="out-1"),
        AIMessage(content="verbose explanation " + "q" * 20000),
        ToolMessage(content="Error: status is invalid", tool_call_id="out-1"),
    ]
    context = schema_repair_checkpoint_context(messages, "SmallOutput")
    text = json.dumps(context)
    assert context["rejected_output"] == rejected
    assert context["tool_contract_error"] == "Error: status is invalid"
    assert "receipt-1" not in text
    assert "verbose explanation" not in text
    assert text.count('"note":') == 1
    assert len(text) < 25000


def test_unrelated_formal_requests_cannot_shortcut_clinical_revision():
    import core.v9_orchestrator_graph as graph
    assert graph.schema_only_recovery_requested({"revision_tasks": [
        {"finding_id": "schema_repair_imaging-specialist", "target_field": "structured_output"},
        {"finding_id": "clinical_finding", "target_field": "oncology_citations"},
    ]}) is False


    import core.v9_orchestrator_graph as graph
    class Agent:
        def get_state(self, config):
            return SimpleNamespace(values={"messages": self.messages})
        def stream(self, *args, **kwargs):
            raise AssertionError("formal revision must not resume DeepAgent")
        def __init__(self):
            self.messages = [
                AIMessage(content="", tool_calls=[{
                    "id": "out-1", "name": "SmallOutput",
                    "args": {"status": "bad", "note": "x" * 120000},
                }]),
                ToolMessage(content="Error: invalid", tool_call_id="out-1"),
            ]
    agent = Agent()
    class Model:
        def with_structured_output(self, schema):
            raise AssertionError("oversized checkpoint cannot buy a broad completion")
    from core.evidence_policy import evidence_context
    from unittest.mock import patch
    with evidence_context({"systemic_contract_v2": True}), \
         patch.object(graph, "create_deep_agent", return_value=agent), \
         patch.object(graph, "get_sa_config", return_value={
             "model": Model(), "system_prompt": "repair",
             "response_format": SimpleNamespace(schema=SmallOutput)}):
        record = graph.call_specialist({
            "agent_name": "imaging-specialist", "patient_input": "synthetic",
            "is_revision": True, "source_revision": 1,
            "revision_tasks": [{"finding_id": "schema_repair_imaging-specialist"}],
        })["sa_outputs"][0]
    assert record["status"] == "failed"
    assert record["error_type"] == "SchemaContractValidationError"
    assert "bounded record limit" in record["error_message"]


def test_fallback_validation_error_cannot_be_replaced_by_generic_missing_fields(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from core.evidence_policy import evidence_context
    from schemas.v6_expert_schemas import PrimaryOncologyOutputV2

    class Agent:
        def get_state(self, config):
            return SimpleNamespace(values={})
        def stream(self, *args, **kwargs):
            yield {"messages": [AIMessage(content="unfinished")]}
    class Model:
        def with_structured_output(self, schema):
            class Structured:
                def invoke(self, messages):
                    return PrimaryOncologyOutputV2.model_construct(
                        payload_version="2.0.0", cns_penetrance_level=None)
            return Structured()
    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: Agent())
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": Model(), "system_prompt": "repair",
        "response_format": SimpleNamespace(schema=PrimaryOncologyOutputV2)})
    with evidence_context({"systemic_contract_v2": True}):
        record = graph.call_specialist({
            "agent_name": "primary-oncology-specialist", "patient_input": "synthetic",
            "run_contract_context": {"systemic_contract_v2": True},
        })["sa_outputs"][0]
    assert record["status"] == "failed"
    assert record["error_type"] == "SystemicContractValidationError"
    assert "Field required" in record["error_message"]
    assert "missing fields" not in record["error_message"]


def test_schema_recovery_arbitration_is_deterministic_and_bounded(monkeypatch):
    import core.v9_orchestrator_graph as graph
    def llm():
        raise AssertionError("formal execution failures need no clinical arbitration")
    monkeypatch.setattr(graph, "get_brain_client_langchain", llm)
    state = {
        "patient_input": "sensitive record " * 1000,
        "sa_outputs": [{"agent": "imaging-specialist", "status": "degraded",
                        "error_type": "SchemaContractValidationError",
                        "error_message": "status invalid", "output": {"_error": "bad"},
                        "output_id": "run/imaging/0", "source_revision": 0,
                        "extraction_method": "error"}],
        "sa_revision_count": 2, "sa_revision_requests": [],
        "sa_revision_tasks": {}, "sa_schema_recovery_count": 0,
        "sa_completion_passed": False, "sa_completion_errors": ["status invalid"],
        "run_contract_context": {},
        "stage_1_agents": ["imaging-specialist"], "stage_2_agents": [],
    }
    first = graph.node_orchestrator_failure_arbitration(state)
    assert first["failure_arbitration_decision"]["rationale"] == (
        "One bounded execution-only schema repair is authorized for the recorded formal Output error.")
    state.update(first)
    assert graph.route_after_failure_arbitration(state) == "node_prepare_sa_revisions"
    state.update(graph.node_prepare_sa_revisions(state))
    assert state["sa_schema_recovery_count"] == 1
    assert graph.node_orchestrator_failure_arbitration(state)[
        "failure_arbitration_decision"]["action"] == "stop"


def test_non_schema_transport_failure_never_enters_direct_recovery(monkeypatch):
    import core.v9_orchestrator_graph as graph
    def forbidden():
        raise AssertionError("transport failures must retain the clinical arbitration path")
    monkeypatch.setattr(graph, "get_brain_client_langchain", forbidden)
    state = {
        "patient_input": "synthetic",
        "sa_outputs": [{"agent": "imaging-specialist", "status": "failed",
                        "error_type": "LLMStallTimeout", "error_message": "stalled",
                        "output": {"_error": "unavailable"}, "output_id": "run/imaging/0",
                        "source_revision": 0, "extraction_method": "error"}],
        "sa_revision_count": 2, "sa_revision_requests": [],
        "sa_revision_tasks": {}, "sa_schema_recovery_count": 0,
        "sa_completion_passed": False,
    }
    result = graph.node_orchestrator_failure_arbitration(state)
    assert result["failure_arbitration_decision"]["action"] == "stop"
    assert result["sa_revision_requests"] == []
    assert graph.schema_repair_recovery_plan(state)["authorized"] is False
def test_schema_recovery_graph_reaches_fresh_output_without_deepagent(monkeypatch, tmp_path):
    import core.v9_orchestrator_graph as graph
    from langgraph.graph import START, StateGraph
    from core.evidence_policy import evidence_context

    messages = [
        AIMessage(content="", tool_calls=[{"id": "out-1", "name": "SmallOutput",
                                          "args": {"status": "bad"}}]),
        ToolMessage(content="Error: invalid status", tool_call_id="out-1"),
    ]
    class Agent:
        def get_state(self, config):
            return SimpleNamespace(values={"messages": messages})
        def stream(self, *args, **kwargs):
            raise AssertionError("schema-only recovery must not execute DeepAgent")
    class Model:
        def with_structured_output(self, schema):
            class Structured:
                def invoke(self, payload):
                    return SmallOutput(status="valid")
            return Structured()
    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: Agent())
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": Model(), "system_prompt": "repair",
        "response_format": SimpleNamespace(schema=SmallOutput)})
    builder = StateGraph(graph.MDTState)
    for name, node in (
        ("arbitrate", graph.node_orchestrator_failure_arbitration),
        ("prepare", graph.node_prepare_sa_revisions),
        ("call_specialist_revision", graph.call_specialist),
        ("aggregate", lambda state: {}),
        ("complete", graph.node_sa_completion_gate),
        ("review", graph.node_submitted_revision_review),
        ("finish", lambda state: {}),
    ):
        builder.add_node(name, node)
    builder.add_edge(START, "arbitrate")
    builder.add_conditional_edges("arbitrate", graph.route_after_failure_arbitration,
                                  {"node_prepare_sa_revisions": "prepare", graph.END: graph.END})
    builder.add_conditional_edges("prepare", graph.dispatch_sa_revisions,
                                  {"call_specialist_revision": "call_specialist_revision", graph.END: graph.END})
    builder.add_edge("call_specialist_revision", "aggregate")
    builder.add_edge("aggregate", "complete")
    builder.add_conditional_edges("complete", graph.route_after_sa_completion,
                                  {"node_orchestrator_sa_preflight_review": "finish",
                                   "node_submitted_revision_review": "review",
                                   "node_prepare_sa_revisions": "prepare",
                                   "node_orchestrator_failure_arbitration": "arbitrate"})
    builder.add_edge("review", "finish")
    builder.add_edge("finish", graph.END)
    monkeypatch.setattr("core.revision_review.review_submitted_revisions", lambda state, **kwargs: {
        "status": "complete", "revision_resolutions": [],
        "expected_task_identities": [("imaging-specialist", "schema_repair_imaging-specialist")],
        "reviewed_submission_identities": [{
            "owner": "imaging-specialist", "finding_id": "schema_repair_imaging-specialist",
            "checked_output_id": "schema-graph/imaging-specialist/1", "checked_revision": 1,
        }],
        "sa_revision_tasks": state["sa_revision_tasks"], "errors": [],
    })
    with evidence_context({"systemic_contract_v2": True}):
        result = builder.compile().invoke({
            "patient_input": "synthetic", "run_contract_context": {"pharmacy_review_v1": True},
            "stage_1_agents": ["imaging-specialist"], "stage_2_agents": [],
            "sa_outputs": [{"agent": "imaging-specialist", "status": "degraded",
                            "error_type": "SchemaContractValidationError",
                            "error_message": "status invalid", "output": {"_error": "bad"},
                            "output_id": "run/imaging/0", "source_revision": 0,
                            "extraction_method": "error"}],
            "sa_revision_count": 2, "sa_revision_requests": [],
            "sa_revision_tasks": {}, "sa_schema_recovery_count": 0,
            "sa_completion_passed": False, "sa_completion_errors": ["status invalid"],
        }, {"configurable": {"thread_id": "schema-graph", "trace_run_dir": str(tmp_path)}})
    latest = graph._latest_sa_outputs(result["sa_outputs"])[0]
    assert latest["output"] == {"status": "valid", "note": ""}
    assert latest["source_revision"] == 1
    assert result["sa_schema_recovery_count"] == 1
    assert result["sa_completion_passed"] is True
    statuses = [row["status"] for row in result["sa_revision_tasks"].values()
                if row["finding_id"] == "schema_repair_imaging-specialist"]
    assert statuses == ["awaiting_clinical_review"]
