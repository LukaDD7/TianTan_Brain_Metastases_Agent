"""Execution-only schema repair must not purchase another clinical agent run."""
import json
from pathlib import Path
from types import SimpleNamespace

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from pydantic import BaseModel, Field
import pytest

from core.schema_repair import (
    SchemaContractValidationError, SchemaRepairEnvelope,
    schema_repair_checkpoint_context, validate_specialist_output,
)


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
                        "extraction_method": "error", "schema_recovery_available": True}],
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
                            "extraction_method": "error", "schema_recovery_available": True}],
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


def test_new_rejected_output_after_admitted_revision_still_gets_direct_repair():
    from core.schema_repair import rejected_output_validation_error
    messages = [
        AIMessage(content="", tool_calls=[{
            "id": "old-rejected", "name": "SmallOutput", "args": {},
        }]),
        ToolMessage(content="Error: old missing status", tool_call_id="old-rejected"),
        AIMessage(content="", tool_calls=[{
            "id": "old-admitted", "name": "SmallOutput", "args": {"status": "valid"},
        }]),
        ToolMessage(content="Output accepted", tool_call_id="old-admitted"),
        AIMessage(content="", tool_calls=[{
            "id": "new-rejected", "name": "SmallOutput", "args": {},
        }]),
        ToolMessage(content="Error: new missing status", tool_call_id="new-rejected"),
    ]
    error = rejected_output_validation_error(messages, "SmallOutput", SmallOutput)
    assert error is not None
    context = schema_repair_checkpoint_context(messages, "SmallOutput")
    assert context["tool_contract_error"] == "Error: new missing status"


def test_formal_repair_freezes_surgical_and_molecular_nested_citations():
    from typing import Literal
    from core.schema_repair import repair_specialist_output

    class ClinicalCitations(BaseModel):
        status: Literal["valid"]
        surgical_rationale: list[dict] = Field(default_factory=list)
        drug_safety_disclosures: list[dict] = Field(default_factory=list)
        clinical_trial_options: list[dict] = Field(default_factory=list)

    citation = {"claim_id": "real", "claim": "original claim", "evidence_handle": "Ereal"}
    rejected = {
        "status": "invalid",
        "surgical_rationale": [citation],
        "drug_safety_disclosures": [{"drug_name": "synthetic", "citation": citation}],
        "clinical_trial_options": [{"title": "synthetic", "citation": citation}],
    }
    repaired = {
        "status": "valid",
        "surgical_rationale": [{**citation, "claim": "rewritten", "evidence_handle": "Einvented"}],
        "drug_safety_disclosures": rejected["drug_safety_disclosures"],
        "clinical_trial_options": rejected["clinical_trial_options"],
    }
    merged = repair_specialist_output(repaired, rejected, ClinicalCitations)
    assert merged["surgical_rationale"] == [citation]

    for field in ("drug_safety_disclosures", "clinical_trial_options"):
        candidate = {
            "status": "valid", "surgical_rationale": [citation],
            "drug_safety_disclosures": rejected["drug_safety_disclosures"],
            "clinical_trial_options": rejected["clinical_trial_options"],
        }
        candidate[field] = [{**rejected[field][0], "citation": {
            **citation, "claim": "rewritten during formal repair",
            "evidence_handle": "Einvented",
        }}]
        with pytest.raises(SchemaContractValidationError, match="cannot rewrite clinical citations"):
            repair_specialist_output(candidate, rejected, ClinicalCitations)


def test_projected_direct_repair_restores_omitted_fields_and_original_citations(monkeypatch):
    from typing import Literal
    import core.v9_orchestrator_graph as graph

    class ProjectedOutput(BaseModel):
        status: Literal["valid"]
        required: str
        note: str = "DEFAULT"
        keep: str = "DEFAULT"
        citations: list[dict] = Field(default_factory=list)

    rejected = {
        "status": "bad", "required": "ORIGINAL REQUIRED FIELD",
        "note": "ORIGINAL NOTE", "keep": "ORIGINAL CLINICAL FIELD",
        "citations": [{"claim_id": "original-claim", "claim": "original evidence"}],
    }
    messages = [
        AIMessage(content="", tool_calls=[{
            "id": "projected-rejected", "name": "ProjectedOutput", "args": rejected,
        }]),
        ToolMessage(content="Error: status must be valid", tool_call_id="projected-rejected"),
    ]

    class Agent:
        def get_state(self, config):
            return SimpleNamespace(values={"messages": messages})

        def stream(self, *args, **kwargs):
            raise AssertionError("checkpoint rejection must go directly to repair")

    class Model:
        def with_structured_output(self, schema):
            assert schema is SchemaRepairEnvelope
            class Repair:
                def invoke(self, payload):
                    return SchemaRepairEnvelope(output={
                        "status": "valid", "required": "REWRITTEN REQUIRED FIELD",
                        "note": "REWRITTEN NOTE", "keep": "REWRITTEN CLINICAL FIELD",
                        "citations": [{"claim_id": "rewritten-claim"}],
                    })
            return Repair()

    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: Agent())
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": Model(), "system_prompt": "repair",
        "response_format": SimpleNamespace(schema=ProjectedOutput)})
    record = graph.call_specialist({
        "agent_name": "imaging-specialist", "patient_input": "synthetic",
    })["sa_outputs"][0]
    assert record["status"] == "success"
    assert record["output"]["required"] == "ORIGINAL REQUIRED FIELD"
    assert record["output"]["note"] == "ORIGINAL NOTE"
    assert record["output"]["keep"] == "ORIGINAL CLINICAL FIELD"
    assert record["output"]["citations"] == rejected["citations"]


def test_schema_only_full_context_repair_also_preserves_omitted_fields(monkeypatch):
    from typing import Literal
    import core.v9_orchestrator_graph as graph

    class FullOutput(BaseModel):
        status: Literal["valid"]
        note: str = "DEFAULT"
        keep: str = "DEFAULT"
        citations: list[dict] = Field(default_factory=list)

    rejected = {"status": "bad", "note": "ORIGINAL NOTE",
                "keep": "ORIGINAL CLINICAL FIELD",
                "citations": [{"claim_id": "original-claim"}]}
    messages = [AIMessage(content="", tool_calls=[{
        "id": "full-rejected", "name": "FullOutput", "args": rejected,
    }]), ToolMessage(content="Error: invalid status", tool_call_id="full-rejected")]

    class Agent:
        def get_state(self, config):
            return SimpleNamespace(values={"messages": messages})

        def stream(self, *args, **kwargs):
            raise AssertionError("schema-only repair must not resume the clinical agent")

    class Model:
        def with_structured_output(self, schema):
            class Repair:
                def invoke(self, payload):
                    return FullOutput(status="valid")
            return Repair()

    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: Agent())
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": Model(), "system_prompt": "repair",
        "response_format": SimpleNamespace(schema=FullOutput)})
    record = graph.call_specialist({
        "agent_name": "imaging-specialist", "patient_input": "synthetic",
        "is_revision": True, "source_revision": 1,
        "revision_tasks": [{"target_field": "structured_output"}],
    })["sa_outputs"][0]
    assert record["status"] == "success"
    assert record["output"]["note"] == "ORIGINAL NOTE"
    assert record["output"]["keep"] == "ORIGINAL CLINICAL FIELD"
    assert record["output"]["citations"] == rejected["citations"]


def test_direct_repair_exposes_later_validator_without_rewriting_unrelated_required_fields(monkeypatch):
    from typing import Literal
    from pydantic import model_validator
    import core.v9_orchestrator_graph as graph

    class LayeredAssessment(BaseModel):
        status: Literal["valid"]
        claim_id: str
        optional_note: str | None = None

    class LayeredOutput(BaseModel):
        assessment: LayeredAssessment
        required: str
        citations: list[dict] = Field(default_factory=list)

        @model_validator(mode="after")
        def linked_claim(self):
            allowed = {row.get("claim_id") for row in self.citations}
            if self.assessment.claim_id not in allowed:
                raise ValueError("Unknown evidence claim_id")
            return self

    rejected = {
        "assessment": {"status": "bad", "claim_id": "missing",
                       "optional_note": "ORIGINAL NESTED NOTE"},
        "required": "ORIGINAL REQUIRED FIELD",
        "citations": [{"claim_id": "c1", "claim": "original evidence"}],
    }
    messages = [
        AIMessage(content="", tool_calls=[{
            "id": "layered-rejected", "name": "LayeredOutput", "args": rejected,
        }]),
        ToolMessage(content="Error: status must be valid", tool_call_id="layered-rejected"),
    ]

    class Agent:
        def get_state(self, config):
            return SimpleNamespace(values={"messages": messages})

        def stream(self, *args, **kwargs):
            raise AssertionError("checkpoint rejection must go directly to repair")

    repairs = [
        {"assessment": {"status": "valid"},
         "required": "FIRST REWRITE", "citations": [{"claim_id": "rewritten"}]},
        {"assessment": {"claim_id": "c1"},
         "required": "SECOND REWRITE", "citations": [{"claim_id": "rewritten"}]},
    ]
    calls = []

    class Model:
        def with_structured_output(self, schema):
            assert schema is SchemaRepairEnvelope
            class Repair:
                def invoke(self, payload):
                    calls.append(payload)
                    return SchemaRepairEnvelope(output=repairs[len(calls) - 1])
            return Repair()

    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: Agent())
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": Model(), "system_prompt": "repair",
        "response_format": SimpleNamespace(schema=LayeredOutput)})
    record = graph.call_specialist({
        "agent_name": "imaging-specialist", "patient_input": "synthetic",
    })["sa_outputs"][0]
    assert record["status"] == "success"
    assert len(calls) == 2
    assert record["output"]["assessment"] == {
        "status": "valid", "claim_id": "c1", "optional_note": "ORIGINAL NESTED NOTE"}
    assert record["output"]["required"] == "ORIGINAL REQUIRED FIELD"
    assert record["output"]["citations"] == rejected["citations"]


def test_failed_quality_revision_cannot_turn_stale_report_into_new_synthesis(monkeypatch):
    import core.v9_orchestrator_graph as graph

    def forbidden_llm():
        raise AssertionError("current SA execution failure needs no clinical arbitration")

    monkeypatch.setattr(graph, "get_brain_client_langchain", forbidden_llm)
    state = {
        "patient_input": "synthetic",
        "final_report": json.dumps({"claim_citations": []}),
        "report_execution_receipt": {"status": "complete"},
        "gate_1_passed": False,
        "sa_outputs": [{
            "agent": "primary-oncology-specialist", "status": "failed",
            "error_type": "SystemicContractValidationError",
            "error_message": "treatment_history.4 is invalid", "output": {"_error": "bad"},
            "output_id": "run/primary/2", "source_revision": 2,
            "extraction_method": "error", "schema_recovery_available": True,
        }],
        "sa_revision_count": 2, "sa_base_revision_count": 2,
        "sa_reviewed_revision_count": 0, "sa_preflight_revision_count": 0,
        "sa_revision_requests": [], "sa_revision_tasks": {}, "sa_schema_recovery_count": 0,
        "sa_completion_passed": False,
        "run_contract_context": {},
        "stage_1_agents": ["primary-oncology-specialist"], "stage_2_agents": [],
    }
    assert graph._infer_failure_stage(state) == "sa_completion"
    result = graph.node_orchestrator_failure_arbitration(state)
    assert result["failure_arbitration_decision"]["action"] == "revise_sa"
    assert result["failure_arbitration_decision"]["failure_stage"] == "sa_completion"
    assert result["sa_revision_requests"][0]["agent"] == "primary-oncology-specialist"
    assert graph.route_after_failure_arbitration({**state, **result}) == "node_prepare_sa_revisions"
    prepared = graph.node_prepare_sa_revisions({**state, **result})
    assert prepared["sa_revision_requests"][0]["finding_id"] == (
        "schema_repair_primary-oncology-specialist")


def test_report_node_refuses_failed_current_source_before_buying_a_model_call(monkeypatch):
    import core.v9_orchestrator_graph as graph

    def forbidden_llm():
        raise AssertionError("an unavailable clinical source must block report execution")

    monkeypatch.setattr(graph, "get_brain_client_langchain", forbidden_llm)
    import hashlib
    source = {
        "claim_id": "claim-a", "claim": "current audited claim",
        "citation": "patient record", "evidence_level": "N/A",
        "source_agent": "imaging-specialist", "source_output_id": "run/imaging/0",
        "source_revision": 0,
    }
    report_json = json.dumps({
        "mdt_consensus": "latest audited wording [patient record]",
        "claim_citations": [source],
    })
    result = graph.node_orchestrator_review({
        "patient_input": "synthetic",
        "final_report": report_json,
        "source_evidence_pool": [source],
        "audit_result": {
            "audit_execution_status": "complete",
            "audited_report_sha256": hashlib.sha256(report_json.encode()).hexdigest(),
            "audit_findings": [{
                "claim_id": "claim-a", "patient_applicability": "not_applicable",
            }],
        },
        "report_execution_receipt": {
            "status": "complete",
            "previous_report_audit": {
                "audit_execution_status": "complete",
                "audited_report_sha256": "previous-report",
                "audit_findings": [{"claim_id": "claim-a", "patient_applicability": "applicable"}],
            },
            "revision_baseline": {"mdt_consensus": "older wording [REF-1]"},
        },
        "sa_outputs": [{
            "agent": "primary-oncology-specialist", "status": "failed",
            "error_type": "SystemicContractValidationError", "error_message": "invalid Output",
            "output": {"_error": "bad"}, "output_id": "run/primary/2",
            "source_revision": 2, "extraction_method": "error",
        }],
        "messages": [], "revision_count": 1,
    })
    assert result["final_report"] is None
    assert result["sa_completion_passed"] is False
    assert result["report_execution_receipt"]["status"] == "incomplete"
    assert result["report_execution_receipt"]["error_kind"] == "unavailable_clinical_source"
    assert result["report_execution_receipt"]["retryable"] is False
    assert result["report_execution_receipt"]["previous_report_audit"][
        "audited_report_sha256"] == hashlib.sha256(report_json.encode()).hexdigest()
    assert result["report_execution_receipt"]["previous_report_audit"][
        "audit_findings"][0]["patient_applicability"] == "not_applicable"
    assert result["report_execution_receipt"]["revision_baseline"]["mdt_consensus"] == (
        "latest audited wording [REF-1]")
    assert "revision_count" not in result


def test_structured_completion_pydantic_failure_is_a_formal_contract_error(monkeypatch):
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
                    PrimaryOncologyOutputV2.model_validate({})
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
    assert record["schema_recovery_available"] is False
    assert "validation error" in record["error_message"]
    assert graph.schema_repair_recovery_requests({
        "sa_outputs": [record], "sa_schema_recovery_count": 0,
        "sa_revision_requests": [{
            "agent": "primary-oncology-specialist", "reason": record["error_message"],
        }],
    }) == []


def test_post_validation_failure_has_no_rejected_output_to_recover(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from core.evidence_policy import evidence_context
    from schemas.v6_expert_schemas import PrimaryOncologyOutputV2

    class Agent:
        def get_state(self, config):
            return SimpleNamespace(values={})

        def stream(self, *args, **kwargs):
            yield {"structured_response": {"payload_version": "2.0.0"}}

    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: Agent())
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": object(), "system_prompt": "repair",
        "response_format": SimpleNamespace(schema=PrimaryOncologyOutputV2),
    })
    monkeypatch.setattr(
        "schemas.v6_expert_schemas.read_primary_oncology_output",
        lambda output: (_ for _ in ()).throw(ValueError("post-validation failed")),
    )
    with evidence_context({"systemic_contract_v2": True}):
        record = graph.call_specialist({
            "agent_name": "primary-oncology-specialist", "patient_input": "synthetic",
            "run_contract_context": {"systemic_contract_v2": True},
        })["sa_outputs"][0]
    assert record["status"] == "failed"
    assert record["error_type"] == "SystemicContractValidationError"
    assert record["schema_recovery_available"] is False
    assert graph.schema_repair_recovery_requests({
        "sa_outputs": [record], "sa_schema_recovery_count": 0,
        "sa_revision_requests": [{
            "agent": "primary-oncology-specialist", "reason": record["error_message"],
        }],
    }) == []


def test_malformed_output_history_does_not_crash_schema_recovery():
    import core.v9_orchestrator_graph as graph

    record = {
        "agent": "primary-oncology-specialist", "status": "failed",
        "error_type": "SystemicContractValidationError", "error_message": "invalid Output",
        "output": {"_error": "bad"}, "output_id": "run/primary/2",
        "source_revision": 2, "extraction_method": "error",
        "schema_recovery_available": True,
    }
    requests = graph.schema_repair_recovery_requests({
        "sa_outputs": [None, record], "sa_schema_recovery_count": 0,
        "sa_revision_requests": [{
            "agent": "primary-oncology-specialist", "reason": "invalid Output",
        }],
    })
    assert [row["agent"] for row in requests] == ["primary-oncology-specialist"]
    plan = graph.schema_repair_recovery_plan({
        "sa_outputs": [None, {"status": "failed"}, record],
        "sa_schema_recovery_count": 0, "sa_revision_requests": requests,
        "sa_revision_tasks": {}, "failure_arbitration_decision": {"action": "revise_sa"},
    })
    assert plan["authorized"] is True
    assert list(plan["owner_tasks"]) == ["primary-oncology-specialist"]


def test_legacy_schema_failure_without_recovery_proof_fails_closed():
    import core.v9_orchestrator_graph as graph

    record = {
        "agent": "primary-oncology-specialist", "status": "failed",
        "error_type": "SystemicContractValidationError", "error_message": "invalid Output",
        "output": {"_error": "bad"}, "output_id": "run/primary/2",
        "source_revision": 2, "extraction_method": "error",
    }
    assert graph.schema_repair_recovery_requests({
        "sa_outputs": [record], "sa_schema_recovery_count": 0,
        "sa_revision_requests": [{
            "agent": "primary-oncology-specialist", "reason": "invalid Output",
        }],
    }) == []


def test_missing_invoked_output_is_also_a_hard_source_execution_failure(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from core.run_artifacts import terminal_execution_reasons, unavailable_clinical_outputs

    def forbidden_llm():
        raise AssertionError("a missing invoked Output must block report execution")

    monkeypatch.setattr(graph, "get_brain_client_langchain", forbidden_llm)
    valid_imaging = {
        "agent": "imaging-specialist", "status": "success", "output": {"reasoning": "ok"},
        "output_id": "run/imaging/0", "source_revision": 0,
        "extraction_method": "structured_response",
    }
    state = {
        "stage_1_agents": ["imaging-specialist", "primary-oncology-specialist"],
        "stage_2_agents": [], "sa_outputs": [valid_imaging],
        "final_report": json.dumps({"claim_citations": []}),
        "report_execution_receipt": {"status": "complete"}, "messages": [],
    }
    result = graph.node_orchestrator_review(state)
    assert result["final_report"] is None
    assert result["sa_revision_requests"][0]["agent"] == "primary-oncology-specialist"
    assert "missing_clinical_execution_provenance" in terminal_execution_reasons(state)
    assert unavailable_clinical_outputs([None], [])[0]["error_type"] == (
        "malformed_clinical_output_record")


def test_required_clinical_list_completion_bypasses_formal_patch(monkeypatch):
    from typing import Literal
    import core.v9_orchestrator_graph as graph

    class OncologyPharmacyOutput(BaseModel):
        status: Literal["valid"]
        pharmacy_assessment: dict

        from pydantic import field_validator

        @field_validator("pharmacy_assessment")
        @classmethod
        def require_fact_checks(cls, value):
            if not value.get("fact_checks"):
                raise ValueError("fact_checks must cover seven parameters")
            return value

    rejected = {"status": "valid", "pharmacy_assessment": {
        "fact_checks": [], "clinical_marker": "preserve-rejected-clinical-context",
        "option_reviews": [{"source_option_id": "o1"}],
    }}
    messages = [AIMessage(content="", tool_calls=[{
        "id": "out-clinical", "name": "OncologyPharmacyOutput", "args": rejected,
    }]), ToolMessage(content="Error: fact_checks must cover seven parameters",
                     tool_call_id="out-clinical")]

    class Agent:
        def get_state(self, config):
            return SimpleNamespace(values={"messages": messages})
        def stream(self, *args, **kwargs):
            raise AssertionError("clinical completion must not resume DeepAgent")

    completed = {"status": "valid", "pharmacy_assessment": {"fact_checks": [
        {"parameter": name, "status": "missing", "assessment": "Not reported"}
        for name in ("current_medications", "neutrophils", "platelets",
                     "renal_function", "hepatic_function", "prior_toxicity",
                     "patient_preferences")]}}

    prompts = []

    class Model:
        def with_structured_output(self, schema):
            from core.schema_repair import PharmacyFactChecksCompletion
            assert schema is PharmacyFactChecksCompletion, (
                "only the seven fact checks should be purchased")
            def invoke(messages):
                prompts.append(messages[-1].content)
                return PharmacyFactChecksCompletion(
                    fact_checks=completed["pharmacy_assessment"]["fact_checks"])
            return SimpleNamespace(invoke=invoke)

    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: Agent())
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": Model(), "system_prompt": "repair",
        "response_format": SimpleNamespace(schema=OncologyPharmacyOutput)})
    record = graph.call_specialist({"agent_name": graph.PHARMACY_AGENT, "patient_input": "synthetic"})["sa_outputs"][0]
    assert record["status"] == "success"
    assert record["output"]["status"] == "valid"
    assert record["output"]["pharmacy_assessment"]["clinical_marker"] == (
        "preserve-rejected-clinical-context")
    assert len(record["output"]["pharmacy_assessment"]["fact_checks"]) == 7
    for row, original in zip(record["output"]["pharmacy_assessment"]["fact_checks"],
                             completed["pharmacy_assessment"]["fact_checks"]):
        assert all(row[key] == value for key, value in original.items())
    assert record["formal_repair_attempted"] is False
    assert record["path"] == "deepagent+direct_structured_completion"
    assert "synthetic" in prompts[0]
    assert "preserve-rejected-clinical-context" not in prompts[0]


@pytest.mark.parametrize("error_kind", ["evidence", "option", "malformed_option", "missing_option"])
def test_direct_clinical_completion_formal_repair_boundaries(monkeypatch, error_kind):
    from typing import Literal
    from pydantic import model_validator
    import core.v9_orchestrator_graph as graph

    class Assessment(BaseModel):
        code: Literal["good"]
        fact_checks: list[dict]
        option_reviews: list[dict]
        evidence_obligations: list[dict] = Field(default_factory=list)
        monitoring_and_reassessment: list[dict] = Field(default_factory=list)

    class OncologyPharmacyOutput(BaseModel):
        status: Literal["valid"]
        pharmacy_assessment: Assessment
        pharmacy_citations: list[dict]

        @model_validator(mode="after")
        def known_references(self):
            assessment = (self.pharmacy_assessment if isinstance(self.pharmacy_assessment, dict)
                          else self.pharmacy_assessment.model_dump())
            known = {row["claim_id"] for row in self.pharmacy_citations}
            declared = {row["source_option_id"] for row in assessment["option_reviews"]}
            for row in assessment["option_reviews"]:
                unknown = set(row.get("evidence_ids", [])) - known
                if unknown:
                    raise ValueError(f"Unknown evidence claim_id: {sorted(unknown)}")
            for row in assessment.get("evidence_obligations", []):
                if not set(row.get("option_ids", [])).issubset(declared):
                    raise ValueError("Unknown pharmacy option reference")
            return self

    names = ("current_medications", "neutrophils", "platelets", "renal_function",
             "hepatic_function", "prior_toxicity", "patient_preferences")
    rejected = {
        "status": "bad",
        "pharmacy_assessment": {
            "code": "good",
            "fact_checks": [{"parameter": name} for name in names],
            "option_reviews": [],
        },
        "pharmacy_citations": [{"claim_id": "ph_keep"}],
    }
    completed = {
        "status": "valid",
        "pharmacy_assessment": {
            "code": ("bad" if error_kind == "missing_option" else "good"),
            "fact_checks": [{"parameter": name} for name in names],
            "option_reviews": [{
                "source_option_id": "o1",
                "evidence_ids": (["ph_unknown", "ph_keep"]
                                 if error_kind in {"evidence", "missing_option"} else ["ph_keep"]),
            }],
            "evidence_obligations": ([] if error_kind in {"evidence", "missing_option"} else [{
                "option_ids": ("OPT_UNKNOWN_WRONG" if error_kind == "malformed_option"
                               else ["OPT_UNKNOWN_WRONG"]),
            }]),
            "monitoring_and_reassessment": ([{}] if error_kind == "missing_option" else []),
        },
        "pharmacy_citations": [{"claim_id": "ph_keep"}],
    }
    messages = [
        AIMessage(content="", tool_calls=[{
            "id": "out-clinical", "name": "OncologyPharmacyOutput", "args": rejected,
        }]),
        ToolMessage(content="Error: clinical completion required", tool_call_id="out-clinical"),
    ]

    class Agent:
        def get_state(self, config):
            return SimpleNamespace(values={"messages": messages})
        def stream(self, *args, **kwargs):
            raise AssertionError("recovery must not resume DeepAgent")

    model_schemas = []

    class Model:
        def with_structured_output(self, schema):
            model_schemas.append(schema)
            if schema is SchemaRepairEnvelope:
                attacked = json.loads(json.dumps(completed))
                attacked["pharmacy_assessment"]["code"] = "good"
                if error_kind == "missing_option":
                    attacked["pharmacy_assessment"]["option_reviews"][0]["evidence_ids"] = ["ph_keep"]
                    attacked["pharmacy_assessment"]["monitoring_and_reassessment"][0]["option_ids"] = ["o1"]
                else:
                    attacked["pharmacy_assessment"]["evidence_obligations"][0]["option_ids"] = ["o1"]
                return SimpleNamespace(invoke=lambda messages: SchemaRepairEnvelope(output=attacked))
            assert schema is OncologyPharmacyOutput
            def invoke(messages):
                return OncologyPharmacyOutput.model_construct(
                    **{**completed, "pharmacy_assessment": Assessment.model_construct(
                        **completed["pharmacy_assessment"])})
            return SimpleNamespace(invoke=invoke)

    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: Agent())
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": Model(), "system_prompt": "repair",
        "response_format": SimpleNamespace(schema=OncologyPharmacyOutput)})
    record = graph.call_specialist({
        "agent_name": graph.PHARMACY_AGENT, "patient_input": "synthetic",
    })["sa_outputs"][0]
    if error_kind == "evidence":
        assert record["status"] == "success"
        assert record["output"]["pharmacy_assessment"]["option_reviews"][0]["evidence_ids"] == ["ph_keep"]
        assert record["formal_repair_attempted"] is True
        assert record["path"] == "deepagent+direct_schema_repair"
    elif error_kind == "missing_option":
        assert record["status"] == "failed"
        assert record["formal_repair_attempted"] is True
        assert "outside pharmacy_assessment" in record["error_message"]
        assert model_schemas == [OncologyPharmacyOutput, SchemaRepairEnvelope]
    else:
        assert record["status"] == "failed"
        assert record["formal_repair_attempted"] is False
        assert "Unknown pharmacy option reference" in record["error_message"]
        assert model_schemas == [OncologyPharmacyOutput]


def test_formal_merge_failure_persists_bounded_candidate_and_field_path(monkeypatch):
    from typing import Literal
    import core.v9_orchestrator_graph as graph

    class Item(BaseModel):
        item_id: str
        value: Literal["good"]

    class ListOutput(BaseModel):
        status: Literal["valid"]
        items: list[Item]

    rejected = {"status": "valid", "items": [{"item_id": "one", "value": "bad"}]}
    messages = [AIMessage(content="", tool_calls=[{
        "id": "out-list", "name": "ListOutput", "args": rejected,
    }]), ToolMessage(content="Error: later validator rejected this Output", tool_call_id="out-list")]

    class Agent:
        def get_state(self, config):
            return SimpleNamespace(values={"messages": messages})

    class Model:
        def with_structured_output(self, schema):
            assert schema is SchemaRepairEnvelope
            return SimpleNamespace(invoke=lambda messages: SchemaRepairEnvelope(output={
                "status": "valid", "items": []}))

    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: Agent())
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": Model(), "system_prompt": "repair",
        "response_format": SimpleNamespace(schema=ListOutput)})
    record = graph.call_specialist({"agent_name": "imaging-specialist", "patient_input": "synthetic"})["sa_outputs"][0]
    assert record["status"] == "failed"
    assert "at items" in record["error_message"]
    assert record["schema_repair_diagnostic"]["candidate"]["items"] == []
    assert "candidate_sha256" in record["schema_repair_diagnostic"]


def test_malformed_fact_check_parameter_types_require_clinical_completion():
    from core.schema_repair import clinical_completion_required

    class OncologyPharmacyOutput:
        pass

    names = ("current_medications", "neutrophils", "platelets", "renal_function",
             "hepatic_function", "prior_toxicity", "patient_preferences")
    for malformed in ([], {}):
        checks = [{"parameter": name} for name in names]
        checks[0]["parameter"] = malformed
        reason = clinical_completion_required(
            {"pharmacy_assessment": {"fact_checks": checks}}, OncologyPharmacyOutput)
        assert reason is not None
        assert "malformed parameter" in reason


@pytest.mark.parametrize("mutation", [
    {"option_reviews": [{"source_option_id": ["o1"]}]},
    {"evidence_obligations": "not-a-list"},
    {"evidence_obligations": [{"option_ids": "OPT_UNKNOWN_WRONG"}]},
    {"evidence_obligations": [{"option_ids": [{"id": "o1"}]}]},
    {"eligibility_and_safety": "not-a-list"},
])
def test_malformed_option_containers_require_clinical_completion(mutation):
    from core.schema_repair import clinical_completion_required
    from schemas.v6_expert_schemas import OncologyPharmacyOutput

    names = ("current_medications", "neutrophils", "platelets", "renal_function",
             "hepatic_function", "prior_toxicity", "patient_preferences")
    assessment = {
        "fact_checks": [{"parameter": name} for name in names],
        "option_reviews": [{"source_option_id": "o1"}],
        **mutation,
    }
    reason = clinical_completion_required({"pharmacy_assessment": assessment}, OncologyPharmacyOutput)
    assert reason is not None
    assert "formal schema repair" in reason


def test_schema_diagnostic_bounds_wide_and_deep_candidates():
    import core.v9_orchestrator_graph as graph
    from core.schema_repair import SchemaContractValidationError

    wide = {f"key-{index:04d}-" + "x" * 200: {
        f"nested-{nested}-" + "y" * 200: "clinical prose" for nested in range(100)
    } for index in range(1000)}
    deep = {"value": "clinical prose"}
    for _ in range(1000):
        deep = {"nested": deep}

    for candidate in (wide, deep):
        exc = SchemaContractValidationError("invalid")
        exc.repair_candidate = candidate
        diagnostic = graph._schema_repair_failure_diagnostic(exc)
        assert len(json.dumps(diagnostic, ensure_ascii=False)) <= 24000
        assert "clinical prose" not in json.dumps(diagnostic)
        if candidate is wide:
            omitted = diagnostic["candidate_omitted"]
            assert len(omitted["top_level_keys"]) == 32
            assert all(len(key) <= 160 for key in omitted["top_level_keys"])
            assert omitted["top_level_keys_omitted"] == 968
        else:
            assert "max_depth" in json.dumps(diagnostic)


def test_schema_diagnostic_bounds_errors_and_omits_clinical_prose():
    import core.v9_orchestrator_graph as graph
    from core.schema_repair import SchemaContractValidationError
    exc = SchemaContractValidationError("invalid")
    exc.validation_error = SimpleNamespace(errors=lambda: [
        {"loc": ("items", index), "msg": "x" * 1000, "type": "value_error"}
        for index in range(100)])
    exc.repair_candidate = {"reasoning": "sensitive clinical prose",
                            "items": [], "finding_id": "f1"}
    diagnostic = graph._schema_repair_failure_diagnostic(exc)
    assert len(diagnostic["validation_errors"]) == 32
    assert diagnostic["validation_errors_omitted"] == 68
    assert all(len(row["message"]) <= 300 for row in diagnostic["validation_errors"])
    assert diagnostic["candidate"] == {
        "reasoning": {"string_chars": len("sensitive clinical prose")},
        "items": [], "finding_id": "f1"}
    assert "sensitive clinical prose" not in json.dumps(diagnostic)


def test_already_attempted_formal_repair_cannot_repeat_same_checkpoint(monkeypatch):
    import core.v9_orchestrator_graph as graph

    def forbidden_llm():
        raise AssertionError("an identical formal repair must stop deterministically")

    monkeypatch.setattr(graph, "get_brain_client_langchain", forbidden_llm)
    state = {
        "patient_input": "synthetic", "final_report": json.dumps({"claim_citations": []}),
        "report_execution_receipt": {"status": "complete"},
        "sa_outputs": [{
            "agent": "primary-oncology-specialist", "status": "failed",
            "error_type": "SystemicContractValidationError", "error_message": "still invalid",
            "output": {"_error": "bad"}, "output_id": "run/primary/2",
            "source_revision": 2, "extraction_method": "error",
            "formal_repair_attempted": True,
        }],
        "sa_revision_count": 2, "sa_base_revision_count": 2,
        "sa_reviewed_revision_count": 0, "sa_preflight_revision_count": 0,
        "sa_revision_requests": [], "sa_revision_tasks": {}, "sa_schema_recovery_count": 0,
        "run_contract_context": {},
        "stage_1_agents": ["primary-oncology-specialist"], "stage_2_agents": [],
    }
    result = graph.node_orchestrator_failure_arbitration(state)
    assert result["failure_arbitration_decision"]["action"] == "stop"
    assert result["sa_revision_requests"] == []


def test_source_guard_downstream_does_not_become_report_execution_failure(monkeypatch):
    import core.v9_orchestrator_graph as graph

    class Decision:
        def model_dump(self):
            return {
                "failure_stage": "sa_completion", "action": "revise_sa",
                "rationale": "Repair the missing current source.", "warning_disclosure": "",
                "report_revision_instruction": "",
                "revision_requests": [{
                    "agent": "primary-oncology-specialist", "reason": "invalid Output",
                }],
            }

    class Model:
        def with_structured_output(self, schema):
            return SimpleNamespace(invoke=lambda messages: Decision())

    monkeypatch.setattr(graph, "get_brain_client_langchain", lambda: Model())
    state = {
        "patient_input": "synthetic", "final_report": None,
        "report_execution_receipt": {
            "status": "incomplete", "error_kind": "unavailable_clinical_source",
            "retryable": False,
        },
        "sa_outputs": [{
            "agent": "primary-oncology-specialist", "status": "failed",
            "error_type": "SystemicContractValidationError", "error_message": "invalid Output",
            "output": {"_error": "bad"}, "output_id": "run/primary/2",
            "source_revision": 2, "extraction_method": "error",
        }],
        "sa_revision_count": 0, "sa_base_revision_count": 0,
        "sa_reviewed_revision_count": 0, "sa_preflight_revision_count": 0,
        "sa_revision_requests": [{
            "agent": "primary-oncology-specialist", "reason": "invalid Output",
        }],
        "sa_revision_tasks": {}, "sa_schema_recovery_count": 0,
        "run_contract_context": {}, "stage_1_agents": ["primary-oncology-specialist"],
        "stage_2_agents": [], "revision_count": 0,
    }
    result = graph.node_orchestrator_failure_arbitration(state)
    assert result["failure_arbitration_decision"]["failure_stage"] == "sa_completion"
    assert result["failure_arbitration_decision"]["action"] == "revise_sa"
    assert graph.route_after_failure_arbitration({**state, **result}) == "node_prepare_sa_revisions"



@pytest.mark.parametrize("initial_content", ["json", "raw_text"])
def test_invalid_completion_uses_scoped_formal_repair_without_rerunning_agent(
        monkeypatch, initial_content):
    import core.v9_orchestrator_graph as graph
    from pydantic import model_validator

    class ReferenceOutput(BaseModel):
        pharmacy_citations: list[dict]
        systemic_assessment: dict

        @model_validator(mode="after")
        def known_references(self):
            known = {row["claim_id"] for row in self.pharmacy_citations}
            unknown = [item for item in self.systemic_assessment["evidence_ids"]
                       if item not in known]
            if unknown:
                raise ValueError(f"Unknown evidence claim_id: {unknown}")
            return self

    candidate = {
        "pharmacy_citations": [{"claim_id": "ph_004", "source_core_summary": "S" * 130000}],
        "systemic_assessment": {"evidence_ids": ["['ph_004], ']"]},
    }

    class Agent:
        def get_state(self, config):
            return SimpleNamespace(values={})

        def stream(self, *args, **kwargs):
            yield {"messages": [
                AIMessage(content=(json.dumps(candidate) if initial_content == "json"
                                  else "unfinished analysis")),
                ToolMessage(content=json.dumps({
                    "status": "duplicate_call_suppressed",
                    "tool": "fetch_evidence_receipt",
                }), tool_call_id="duplicate-call"),
            ]}

    class Model:
        def __init__(self):
            self.schemas = []

        def with_structured_output(self, schema):
            self.schemas.append(schema)
            if schema is ReferenceOutput:
                return SimpleNamespace(invoke=lambda messages: ReferenceOutput.model_construct(**candidate))
            assert schema is SchemaRepairEnvelope
            return SimpleNamespace(invoke=lambda messages: SchemaRepairEnvelope(
                output={"systemic_assessment": {"evidence_ids": []}}))

    model = Model()
    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: Agent())
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": model, "system_prompt": "repair",
        "response_format": SimpleNamespace(schema=ReferenceOutput),
    })
    record = graph.call_specialist({
        "agent_name": "imaging-specialist", "patient_input": "synthetic",
    })["sa_outputs"][0]
    assert record["status"] == "success"
    assert record["output"]["systemic_assessment"]["evidence_ids"] == []
    assert record["output"]["pharmacy_citations"][0]["claim_id"] == "ph_004"
    assert record["output"]["pharmacy_citations"][0]["source_core_summary"] == "S" * 130000
    assert record["extraction_method"] == "direct_structured_completion"
    assert model.schemas == [ReferenceOutput]


@pytest.mark.parametrize("source", ["completion", "checkpoint"])
def test_r11_pharmacy_unknown_reference_pruning_preserves_every_valid_id_without_llm(source):
    import core.v9_orchestrator_graph as graph
    from schemas.v6_expert_schemas import OncologyPharmacyOutput
    from skills_sa.oncology_pharmacy_sa.tests.fixtures import pharmacy_output

    rejected = pharmacy_output()
    rejected["pharmacy_citations"] = [{
        "claim_id": claim_id, "claim": "synthetic label fact", "citation": "synthetic label",
        "source_core_summary": "synthetic label excerpt", "evidence_level": "Drug label",
    } for claim_id in ("ph_pem_dose", "ph_pem_myelosupp", "ph_pem_ibuprofen")]
    rejected["pharmacy_assessment"]["option_reviews"][0]["evidence_ids"] = [
        "ph_pem_dose", "ph_pem_mayelosupp_placeholder",
        "ph_pem_myelosupp", "ph_pem_ibuprofen",
    ]
    with pytest.raises(SchemaContractValidationError) as captured:
        validate_specialist_output(rejected, OncologyPharmacyOutput)

    class Model:
        def with_structured_output(self, schema):
            raise AssertionError("mechanical reference pruning must not rewrite clinical output with an LLM")

    messages = []
    rejected_output = rejected
    if source == "checkpoint":
        messages = [
            AIMessage(content="", tool_calls=[{
                "id": "r11-output", "name": "OncologyPharmacyOutput", "args": rejected,
            }]),
            ToolMessage(content="Error: unknown evidence claim_id", tool_call_id="r11-output"),
        ]
        rejected_output = None
    repaired = graph._run_bounded_schema_repair(
        Model(), "repair", graph.PHARMACY_AGENT, messages, OncologyPharmacyOutput,
        captured.value, rejected_output=rejected_output)
    assert repaired["pharmacy_assessment"]["option_reviews"][0]["evidence_ids"] == [
        "ph_pem_dose", "ph_pem_myelosupp", "ph_pem_ibuprofen"]
    assert repaired["reasoning"] == rejected["reasoning"]
    assert [row["claim_id"] for row in repaired["pharmacy_citations"]] == [
        "ph_pem_dose", "ph_pem_myelosupp", "ph_pem_ibuprofen"]


def test_r3_pharmacy_reference_pruning_uses_real_upstream_ids_without_llm():
    import core.v9_orchestrator_graph as graph
    from schemas.v6_expert_schemas import OncologyPharmacyOutput
    from tests.unit.test_stable_pharmacy_revision import _hydratable_record

    record, hydration = _hydratable_record()
    rejected = record["output"]
    assessment = rejected["pharmacy_assessment"]
    assessment["evidence_support_matrix"][0]["evidence_ids"] = ["po_e05", "po_real", "ph_1"]
    assessment["eligibility_and_safety"] = [{
        "condition_id": "ES-1", "option_ids": ["o1"], "parameter": "synthetic safety",
        "rule_statement": "synthetic", "patient_fact": {"statement": "synthetic"},
        "prerequisite_action": "synthetic", "toxicity_adjustment_or_support": "synthetic",
        "rule_evidence_ids": [
            "po_e05", "po_real", "po_dup", "cl_surgical", "cl_nested", "cl_shared",
            "cl_invalid", "ph_1",
        ],
    }]
    assessment["monitoring_and_reassessment"] = [{
        "option_ids": ["o1"], "monitoring": "synthetic", "continue_condition": "synthetic",
        "hold_or_switch_trigger": "synthetic",
        "evidence_ids": ["po_e05", "po_real", "ph_1"],
    }]
    assessment["findings"] = [{
        "finding_id": "PHF-1", "kind": "missing_evidence", "owner": "python",
        "location": "synthetic", "description": "synthetic", "repair_instruction": "synthetic",
        "evidence_ids": [
            "cl_251f4bc139293647", "po_real", "po_dup", "cl_surgical", "cl_nested",
            "cl_shared", "cl_invalid", "ph_1",
        ],
    }]
    upstream = [{
        "agent": "primary-oncology-specialist", "output_id": "run/primary/0",
        "source_revision": 0, "status": "success", "extraction_method": "tool_calls",
        "output": {
            "oncology_citations": [
                {"claim_id": "po_real"}, {"claim_id": "cl_real"},
                {"claim_id": "po_dup"}, {"claim_id": "po_dup"},
                {"claim_id": "cl_shared"},
            ],
            "surgical_rationale": [{"claim_id": "cl_surgical"}],
            "drug_safety_disclosures": [{"citation": {"claim_id": "cl_nested"}}],
            "clinical_trial_options": [{"citation": {"claim_id": "cl_shared"}}],
        },
    }, {
        "agent": "neurosurgery-specialist", "output_id": "run/neurosurgery/0",
        "source_revision": 0, "status": "failed", "extraction_method": "error",
        "output": {"surgical_rationale": [{"claim_id": "cl_invalid"}]},
    }]
    with pytest.raises(SchemaContractValidationError) as captured:
        validate_specialist_output(rejected, OncologyPharmacyOutput)

    class Model:
        def with_structured_output(self, schema):
            raise AssertionError("Known upstream IDs must be preserved without an LLM repair")

    repaired = graph._run_bounded_schema_repair(
        Model(), "repair", graph.PHARMACY_AGENT, [], OncologyPharmacyOutput,
        captured.value, rejected_output=rejected, upstream_outputs=upstream)
    assert repaired["pharmacy_assessment"]["evidence_support_matrix"][0][
        "evidence_ids"] == ["ph_1"]
    assert repaired["pharmacy_assessment"]["eligibility_and_safety"][0][
        "rule_evidence_ids"] == ["po_real", "cl_surgical", "cl_nested", "ph_1"]
    assert repaired["pharmacy_assessment"]["monitoring_and_reassessment"][0][
        "evidence_ids"] == ["ph_1"]
    assert repaired["pharmacy_assessment"]["findings"][0]["evidence_ids"] == [
        "po_real", "cl_surgical", "cl_nested", "ph_1"]


def test_current_schema_failure_builds_revision_task_without_clinical_arbitrator(monkeypatch):
    import core.v9_orchestrator_graph as graph

    monkeypatch.setattr(graph, "get_brain_client_langchain", lambda: (_ for _ in ()).throw(
        AssertionError("a recorded formal error must not purchase clinical arbitration")))
    record = {
        "agent": graph.PHARMACY_AGENT, "status": "failed",
        "error_type": "PharmacyContractValidationError", "error_message": "unknown evidence claim_id",
        "output": {"systemic_assessment": {"evidence_ids": ["['ph_004], ']"]}},
        "output_id": "run/pharmacy/0", "source_revision": 0,
        "extraction_method": "json_regex", "schema_recovery_available": False,
    }
    state = {
        "patient_input": "synthetic", "final_report": None,
        "report_execution_receipt": {"status": "incomplete", "error_kind": "unavailable_clinical_source"},
        "sa_outputs": [record], "sa_revision_count": 0,
        "sa_base_revision_count": 0, "sa_reviewed_revision_count": 0,
        "sa_preflight_revision_count": 0, "sa_revision_requests": [],
        "sa_revision_tasks": {}, "sa_schema_recovery_count": 0,
        "run_contract_context": {"pharmacy_review_v1": True},
        "stage_1_agents": [], "stage_2_agents": [graph.PHARMACY_AGENT],
    }
    result = graph.node_orchestrator_failure_arbitration(state)
    assert result["failure_arbitration_decision"]["action"] == "revise_sa"
    assert result["failure_arbitration_decision"]["revision_requests"] == result["sa_revision_requests"]
    assert [row["agent"] for row in result["sa_revision_requests"]] == [graph.PHARMACY_AGENT]
    assert graph.route_after_workflow_validation(state) == "node_orchestrator_failure_arbitration"
    assert graph.route_after_failure_arbitration({**state, **result}) == "node_prepare_sa_revisions"
    prepared = graph.node_prepare_sa_revisions({**state, **result})
    assert prepared["sa_base_revision_count"] == 1
    assert prepared["sa_schema_recovery_count"] == 0
    assert len(prepared["sa_revision_requests"]) == 1



def test_second_formal_repair_uses_its_own_projection_and_field_scope():
    import core.v9_orchestrator_graph as graph
    from pydantic import field_validator

    class TwoStageOutput(BaseModel):
        a: str
        b: str

        @field_validator("a")
        @classmethod
        def initial_a_must_be_repaired(cls, value):
            if value not in {"good", "other"}:
                raise ValueError("a must be repaired")
            return value

        @field_validator("b")
        @classmethod
        def later_b_must_be_repaired(cls, value, info):
            if info.data.get("a") == "good" and value != "good":
                raise ValueError("b must be repaired")
            return value

    rejected = {"a": "bad", "b": "bad"}
    try:
        validate_specialist_output(rejected, TwoStageOutput)
    except SchemaContractValidationError as exc:
        error = exc
    responses = iter([
        SchemaRepairEnvelope(output={"a": "good", "b": "bad"}),
        SchemaRepairEnvelope(output={"a": "other", "b": "good"}),
    ])
    prompts = []

    class Model:
        def with_structured_output(self, schema):
            assert schema is SchemaRepairEnvelope
            def invoke(messages):
                prompts.append(messages[-1].content)
                return next(responses)
            return SimpleNamespace(invoke=invoke)

    result = graph._run_bounded_schema_repair(
        Model(), "repair", "imaging-specialist", [], TwoStageOutput, error,
        rejected_output=rejected)
    assert result == {"a": "good", "b": "good"}
    assert '"rejected_output_repairable_keys": ["a"]' in prompts[0]
    assert '"rejected_output_repairable_keys": ["b"]' in prompts[1]
    assert prompts[1].count("bounded_completion_candidate_schema_repair") == 1


def test_failed_formal_candidate_replaces_completion_candidate_in_record(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from pydantic import field_validator

    class ListOutput(BaseModel):
        status: str
        origin: str
        items: list[dict]

        @field_validator("items")
        @classmethod
        def valid_items(cls, value):
            if any(row.get("value") != "good" for row in value):
                raise ValueError("items must be valid")
            return value

    completion = {
        "status": "bounded", "origin": "bounded",
        "items": [{"item_id": "one", "value": "bad"}],
    }
    formal = {"status": "valid", "origin": "formal", "items": []}

    class Agent:
        def get_state(self, config):
            return SimpleNamespace(values={})

        def stream(self, *args, **kwargs):
            yield {"messages": [AIMessage(content=json.dumps(completion))]}

    class Model:
        def with_structured_output(self, schema):
            if schema is ListOutput:
                return SimpleNamespace(invoke=lambda messages: ListOutput.model_construct(**completion))
            assert schema is SchemaRepairEnvelope
            return SimpleNamespace(invoke=lambda messages: SchemaRepairEnvelope(output=formal))

    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: Agent())
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": Model(), "system_prompt": "repair",
        "response_format": SimpleNamespace(schema=ListOutput),
    })
    record = graph.call_specialist({
        "agent_name": "imaging-specialist", "patient_input": "synthetic",
    })["sa_outputs"][0]
    assert record["status"] == "failed"
    assert record["output"]["origin"] == "formal"
    assert record["schema_repair_diagnostic"]["candidate"]["origin"] == {"string_chars": 6}
    assert "clinical list at items" in record["error_message"]


def test_unrelated_reviewed_task_does_not_hide_available_schema_recovery(monkeypatch):
    import core.v9_orchestrator_graph as graph

    monkeypatch.setattr(graph, "get_brain_client_langchain", lambda: (_ for _ in ()).throw(
        AssertionError("available formal recovery must not enter clinical arbitration")))
    records = [{
        "agent": "imaging-specialist", "status": "failed",
        "error_type": "SchemaContractValidationError", "error_message": "invalid Output",
        "output": {"_error": "bad"}, "output_id": "run/imaging/0", "source_revision": 0,
        "extraction_method": "error", "schema_recovery_available": True,
    }, {
        "agent": "radiation-oncology-specialist", "status": "failed",
        "error_type": "SchemaContractValidationError", "error_message": "already attempted",
        "output": {"_error": "bad"}, "output_id": "run/radiation/0", "source_revision": 0,
        "extraction_method": "error", "schema_recovery_available": True,
        "formal_repair_attempted": True,
    }, {
        "agent": "primary-oncology-specialist", "status": "success",
        "output": {"assessment": "valid"}, "output_id": "run/primary/1",
        "source_revision": 1, "extraction_method": "structured_response",
    }]
    state = {
        "patient_input": "synthetic", "final_report": None, "sa_outputs": records,
        "report_execution_receipt": {"status": "incomplete", "error_kind": "unavailable_clinical_source"},
        "sa_revision_count": 2, "sa_base_revision_count": 2,
        "sa_reviewed_revision_count": 0, "sa_preflight_revision_count": 0,
        "sa_revision_requests": [], "sa_schema_recovery_count": 0,
        "sa_revision_tasks": {"primary-oncology-specialist:clinical": {
            "owner": "primary-oncology-specialist", "finding_id": "clinical",
            "status": "unresolved", "clinical_review": {"status": "unresolved"},
        }},
        "stage_1_agents": [
            "imaging-specialist", "radiation-oncology-specialist", "primary-oncology-specialist"],
        "stage_2_agents": [], "run_contract_context": {},
    }
    result = graph.node_orchestrator_failure_arbitration(state)
    assert result["failure_arbitration_decision"]["action"] == "revise_sa"
    assert [row["agent"] for row in result["sa_revision_requests"]] == ["imaging-specialist"]
    prepared = graph.node_prepare_sa_revisions({**state, **result})
    assert prepared["sa_schema_recovery_count"] == 1
    assert prepared["sa_base_revision_count"] == 2
    assert prepared["sa_reviewed_revision_count"] == 0



def test_second_model_level_error_outside_known_scope_fails_closed():
    import core.v9_orchestrator_graph as graph
    from pydantic import field_validator, model_validator

    class ModelLevelTwoStage(BaseModel):
        a: str
        b: str

        @field_validator("a")
        @classmethod
        def valid_a(cls, value):
            if value != "good":
                raise ValueError("a must be repaired")
            return value

        @model_validator(mode="after")
        def valid_b(self):
            if self.b != "good":
                raise ValueError("model-level b constraint failed")
            return self

    rejected = {"a": "bad", "b": "bad"}
    try:
        validate_specialist_output(rejected, ModelLevelTwoStage)
    except SchemaContractValidationError as exc:
        error = exc
    prompts = []

    class Model:
        def with_structured_output(self, schema):
            assert schema is SchemaRepairEnvelope
            def invoke(messages):
                prompts.append(messages[-1].content)
                return SchemaRepairEnvelope(output=(
                    {"a": "good", "b": "bad"} if len(prompts) == 1 else {"b": "good"}))
            return SimpleNamespace(invoke=invoke)

    try:
        graph._run_bounded_schema_repair(
            Model(), "repair", "imaging-specialist", [], ModelLevelTwoStage, error,
            rejected_output=rejected)
    except SchemaContractValidationError as exc:
        assert exc.repair_candidate == {"a": "good", "b": "bad"}
    else:
        raise AssertionError("an unlocatable model-level field must not silently widen repair scope")
    assert len(prompts) == 2
    assert '"rejected_output_repairable_keys": ["a"]' in prompts[1]


def test_schema_recovery_preserves_same_owner_clinical_task(monkeypatch):
    import core.v9_orchestrator_graph as graph

    record = {
        "agent": "imaging-specialist", "status": "failed",
        "error_type": "SchemaContractValidationError", "error_message": "invalid Output",
        "output": {"_error": "bad"}, "output_id": "run/imaging/0", "source_revision": 0,
        "extraction_method": "error", "schema_recovery_available": True,
    }
    clinical = {
        "owner": "imaging-specialist", "finding_id": "clinical-important",
        "status": "unresolved",
        "clinical_review": {"status": "unresolved", "rationale": "clinical repair remains required"},
    }
    state = {
        "patient_input": "synthetic", "final_report": None, "sa_outputs": [record],
        "report_execution_receipt": {"status": "incomplete", "error_kind": "unavailable_clinical_source"},
        "sa_revision_count": 3, "sa_base_revision_count": 2,
        "sa_reviewed_revision_count": 1, "sa_preflight_revision_count": 0,
        "sa_revision_requests": [], "sa_schema_recovery_count": 0,
        "sa_revision_tasks": {"imaging-specialist:clinical-important": clinical},
        "stage_1_agents": ["imaging-specialist"], "stage_2_agents": [],
        "run_contract_context": {},
    }
    result = graph.node_orchestrator_failure_arbitration(state)
    prepared = graph.node_prepare_sa_revisions({**state, **result})
    assert prepared["sa_schema_recovery_count"] == 1
    assert prepared["sa_revision_tasks"]["imaging-specialist:clinical-important"] == clinical
    assert [row["finding_id"] for row in prepared["sa_revision_requests"]] == [
        "schema_repair_imaging-specialist"]


def test_pharmacy_direct_schema_repair_has_only_one_correction():
    import core.v9_orchestrator_graph as graph
    import pytest
    from pydantic import field_validator

    class PharmacyOutput(BaseModel):
        a: str
        b: str

        @field_validator("a")
        @classmethod
        def valid_a(cls, value):
            if value not in {"good", "other"}:
                raise ValueError("a must be repaired")
            return value

        @field_validator("b")
        @classmethod
        def valid_b(cls, value, info):
            if info.data.get("a") == "good" and value != "good":
                raise ValueError("b must be repaired")
            return value

    rejected = {"a": "bad", "b": "bad"}
    with pytest.raises(SchemaContractValidationError) as captured:
        validate_specialist_output(rejected, PharmacyOutput)
    responses = iter([
        SchemaRepairEnvelope(output={"a": "good", "b": "bad"}),
        SchemaRepairEnvelope(output={"a": "other", "b": "good"}),
    ])
    prompts = []

    class Model:
        def with_structured_output(self, schema):
            assert schema is SchemaRepairEnvelope
            def invoke(messages):
                prompts.append(messages[-1].content)
                return next(responses)
            return SimpleNamespace(invoke=invoke)

    with pytest.raises(SchemaContractValidationError):
        graph._run_bounded_schema_repair(
            Model(), "repair", graph.PHARMACY_AGENT, [], PharmacyOutput, captured.value,
            rejected_output=rejected)
    assert len(prompts) == 1


def _pharmacy_candidate_with_missing_dose_sources():
    from copy import deepcopy
    from skills_sa.oncology_pharmacy_sa.tests.fixtures import pharmacy_output

    candidate = pharmacy_output()
    candidate["pharmacy_assessment"]["medication_reconciliation"] = [{
        "drug_name": "recorded drug one", "status": "historical",
        "dose_value": 100, "dose_unit": "mg", "dose_basis": "patient_record",
    }, {
        "drug_name": "recorded drug two", "status": "stopped",
        "dose_value": 200, "dose_unit": "mg", "dose_basis": "patient_record",
    }]
    candidate["pharmacy_citations"] = [{
        "claim_id": "ph_existing", "claim": "existing evidence", "citation": "existing source",
        "source_core_summary": "existing source excerpt", "evidence_level": "Drug label",
    }]
    return deepcopy(candidate)


def test_nested_pharmacy_repair_projection_and_immutable_clinical_fields():
    from copy import deepcopy
    from core.schema_repair import project_rejected_output_for_repair, repair_specialist_output
    from schemas.v6_expert_schemas import OncologyPharmacyOutput

    rejected = _pharmacy_candidate_with_missing_dose_sources()
    with pytest.raises(SchemaContractValidationError) as captured:
        validate_specialist_output(rejected, OncologyPharmacyOutput)
    projection = project_rejected_output_for_repair(
        rejected, captured.value.validation_error, OncologyPharmacyOutput)
    assert projection["pharmacy_assessment"]["medication_reconciliation"] == (
        rejected["pharmacy_assessment"]["medication_reconciliation"])
    assert set(projection["pharmacy_assessment"]) == {"medication_reconciliation"}
    assert "option_reviews" not in projection["pharmacy_assessment"]

    repaired = deepcopy(projection)
    for index, row in enumerate(repaired["pharmacy_assessment"]["medication_reconciliation"]):
        row["fact_ref"] = f"patient-record/medications/{index}"
    result = repair_specialist_output(
        repaired, rejected, OncologyPharmacyOutput, projected=True, projection=projection,
        repairable_paths=["pharmacy_assessment.medication_reconciliation"])
    assert result["pharmacy_assessment"]["option_reviews"] == [
        {**row, "evidence_ids": []}
        for row in rejected["pharmacy_assessment"]["option_reviews"]]
    assert result["pharmacy_assessment"]["eligibility_and_safety"] == []
    assert result["pharmacy_assessment"]["monitoring_and_reassessment"] == []

    for field in ("option_reviews", "eligibility_and_safety", "monitoring_and_reassessment"):
        attacked = deepcopy(repaired)
        attacked["pharmacy_assessment"][field] = [{"unexpected": "rewrite"}]
        with pytest.raises(SchemaContractValidationError, match="outside pharmacy_assessment"):
            repair_specialist_output(
                attacked, rejected, OncologyPharmacyOutput, projected=True, projection=projection,
                repairable_paths=["pharmacy_assessment.medication_reconciliation"])


def test_error_candidate_uses_one_schema_repair_and_cannot_generate_citations(monkeypatch):
    from copy import deepcopy
    import core.v9_orchestrator_graph as graph
    from schemas.v6_expert_schemas import OncologyPharmacyOutput

    completed = _pharmacy_candidate_with_missing_dose_sources()
    rejected = deepcopy(completed)
    rejected["pharmacy_assessment"]["fact_checks"] = []
    messages = [
        AIMessage(content="", tool_calls=[{
            "id": "r40-output", "name": "OncologyPharmacyOutput", "args": rejected,
        }]),
        ToolMessage(content="Error: fact_checks require clinical completion", tool_call_id="r40-output"),
    ]

    class Agent:
        def get_state(self, config):
            return SimpleNamespace(values={"messages": messages})

        def stream(self, *args, **kwargs):
            raise AssertionError("a completed candidate must not restart the clinical agent")

    schemas = []
    repair_prompts = []

    class Model:
        def with_structured_output(self, schema):
            from core.schema_repair import PharmacyFactChecksCompletion
            schemas.append(schema)
            if schema is PharmacyFactChecksCompletion:
                return SimpleNamespace(invoke=lambda messages: PharmacyFactChecksCompletion(
                    fact_checks=completed["pharmacy_assessment"]["fact_checks"]))
            assert schema is SchemaRepairEnvelope

            def invoke(messages):
                repair_prompts.append(messages[-1].content)
                patch = deepcopy(completed["pharmacy_assessment"]["medication_reconciliation"])
                for index, row in enumerate(patch):
                    row["fact_ref"] = f"patient-record/medications/{index}"
                return SchemaRepairEnvelope(output={
                    "pharmacy_assessment": {"medication_reconciliation": patch},
                    "pharmacy_citations": [{"claim_id": "ph_fabricated"}],
                })
            return SimpleNamespace(invoke=invoke)

    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: Agent())
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": Model(), "system_prompt": "repair",
        "response_format": SimpleNamespace(schema=OncologyPharmacyOutput),
    })
    record = graph.call_specialist({
        "agent_name": graph.PHARMACY_AGENT, "patient_input": "synthetic",
    })["sa_outputs"][0]
    assert record["status"] == "success"
    assert record["path"] == "deepagent+direct_schema_repair"
    assert record["extraction_method"] == "direct_structured_completion"
    assert record["formal_repair_attempted"] is True
    assert [row["claim_id"] for row in record["output"]["pharmacy_citations"]] == ["ph_existing"]
    assert all(row[key] == value for row, original in zip(
        record["output"]["pharmacy_citations"], completed["pharmacy_citations"])
        for key, value in original.items())
    from core.schema_repair import PharmacyFactChecksCompletion
    assert schemas == [PharmacyFactChecksCompletion, SchemaRepairEnvelope]
    assert len(repair_prompts) == 1
    prompt = json.loads(repair_prompts[0].split("\n\n", 1)[1])
    assert prompt["rejected_output_repairable_paths"] == [
        "pharmacy_assessment.medication_reconciliation"]
    assert set(prompt["rejected_output"]["pharmacy_assessment"]) == {
        "medication_reconciliation"}


def test_completed_candidate_repair_never_replaces_clinical_or_stable_completion():
    import core.v9_orchestrator_graph as graph
    from core.stable_pharmacy_revision import StablePharmacyRevisionOutput
    from schemas.v6_expert_schemas import OncologyPharmacyOutput

    class ForbiddenModel:
        def with_structured_output(self, schema):
            raise AssertionError("clinical or StablePatch completion must keep its dedicated path")

    candidate = _pharmacy_candidate_with_missing_dose_sources()
    candidate["pharmacy_assessment"]["fact_checks"] = []
    error = SchemaContractValidationError("fact_checks require clinical completion")
    error.repair_candidate = candidate
    assert graph._repair_completed_candidate(
        ForbiddenModel(), "repair", graph.PHARMACY_AGENT, [], OncologyPharmacyOutput, error) is None

    stable_candidate = {"revision_note": "not a full pharmacy candidate"}
    stable_error = SchemaContractValidationError("stable patch requires its dedicated completion")
    stable_error.repair_candidate = stable_candidate
    assert graph._repair_completed_candidate(
        ForbiddenModel(), "repair", graph.PHARMACY_AGENT, [], StablePharmacyRevisionOutput,
        stable_error) is None


def test_unidentified_medication_rows_cannot_be_reordered_during_source_repair():
    from copy import deepcopy
    from core.schema_repair import project_rejected_output_for_repair, repair_specialist_output
    from schemas.v6_expert_schemas import OncologyPharmacyOutput

    rejected = _pharmacy_candidate_with_missing_dose_sources()
    with pytest.raises(SchemaContractValidationError) as captured:
        validate_specialist_output(rejected, OncologyPharmacyOutput)
    projection = project_rejected_output_for_repair(
        rejected, captured.value.validation_error, OncologyPharmacyOutput)
    repaired = deepcopy(projection)
    rows = repaired["pharmacy_assessment"]["medication_reconciliation"]
    for row in rows:
        row["fact_ref"] = "patient-record/medications"
    rows.reverse()
    with pytest.raises(SchemaContractValidationError, match="reorder or mix"):
        repair_specialist_output(
            repaired, rejected, OncologyPharmacyOutput, projected=True, projection=projection,
            repairable_paths=["pharmacy_assessment.medication_reconciliation"])


def test_repair_transport_failure_retains_completed_candidate_for_diagnostics():
    import core.v9_orchestrator_graph as graph
    from schemas.v6_expert_schemas import OncologyPharmacyOutput

    candidate = _pharmacy_candidate_with_missing_dose_sources()
    with pytest.raises(SchemaContractValidationError) as captured:
        validate_specialist_output(candidate, OncologyPharmacyOutput)
    error = captured.value
    error.repair_candidate = candidate

    class Model:
        def with_structured_output(self, schema):
            assert schema is SchemaRepairEnvelope
            return SimpleNamespace(invoke=lambda messages: (_ for _ in ()).throw(
                ConnectionError("synthetic transport loss")))

    with pytest.raises(ConnectionError, match="synthetic transport loss") as transport:
        graph._repair_completed_candidate(
            Model(), "repair", graph.PHARMACY_AGENT, [], OncologyPharmacyOutput, error)
    assert transport.value.repair_candidate is candidate
    diagnostic = graph._schema_repair_failure_diagnostic(transport.value)
    assert diagnostic["candidate_sha256"]


def test_full_rebuild_canonicalizes_invalid_prior_draft_obligation_ids():
    from copy import deepcopy
    import core.v9_orchestrator_graph as graph
    from core.pharmacy_output_hydration import (
        reject_new_unattempted_obligations, validate_obligation_withdrawals,
    )
    from core.schema_repair import validate_specialist_output
    from schemas.v6_expert_schemas import OncologyPharmacyOutput

    prior = _pharmacy_candidate_with_missing_dose_sources()
    for row in prior["pharmacy_assessment"]["medication_reconciliation"]:
        row["fact_ref"] = "patient-record/medications"
    prior["pharmacy_assessment"]["evidence_obligations"] = [{
        "option_ids": ["o1"], "drug_or_regimen": "recorded drug one", "purpose": "safety",
        "explanation": "existing draft obligation",
    }]
    candidate = deepcopy(prior)
    candidate["pharmacy_assessment"]["evidence_obligations"][0].update({
        "obligation_id": "P-01", "status": "attempted_failed",
        "receipt_ids": ["receipt-existing"],
    })
    candidate = validate_specialist_output(candidate, OncologyPharmacyOutput)
    canonical_prior = graph._canonicalize_pharmacy_revision_prior(prior)
    assert prior["pharmacy_assessment"]["evidence_obligations"][0].get("obligation_id") is None
    assert canonical_prior["pharmacy_assessment"]["evidence_obligations"][0][
        "obligation_id"] == "P-01"
    validate_obligation_withdrawals(
        canonical_prior, candidate, authorized=True, upstream_outputs=[], source_options=[])
    reject_new_unattempted_obligations(canonical_prior, candidate)
    unchanged = deepcopy(prior)
    assert graph._canonicalize_pharmacy_revision_prior(canonical_prior) == canonical_prior
    assert prior == unchanged


def test_pharmacy_candidate_completes_only_fact_checks_and_actual_source_option_reviews():
    from copy import deepcopy
    import core.v9_orchestrator_graph as graph
    from core.schema_repair import (
        PharmacyEvidenceSupportMatrixCompletion, PharmacyFactChecksCompletion,
        PharmacyOptionReviewsCompletion,
    )
    from schemas.v6_expert_schemas import OncologyPharmacyOutput

    candidate = _pharmacy_candidate_with_missing_dose_sources()
    for row in candidate["pharmacy_assessment"]["medication_reconciliation"]:
        row["fact_ref"] = "patient-record/medications"
    original = deepcopy(candidate)
    candidate["pharmacy_assessment"]["fact_checks"] = []
    candidate["pharmacy_assessment"]["option_reviews"] = []
    error = SchemaContractValidationError("incomplete clinical candidate")
    error.repair_candidate = candidate
    source_options = [
        {"option_id": "o1", "title": "first actual upstream option", "rationale": "R" * 3000},
        {"option_id": "o2", "title": "second actual upstream option", "limitations": "L" * 3000},
    ]
    calls = []

    class Model:
        def with_structured_output(self, schema, **kwargs):
            def invoke(messages):
                calls.append((schema, messages[-1].content))
                if schema is PharmacyFactChecksCompletion:
                    return PharmacyFactChecksCompletion(
                        fact_checks=original["pharmacy_assessment"]["fact_checks"])
                if schema is PharmacyOptionReviewsCompletion:
                    return PharmacyOptionReviewsCompletion(option_reviews=[{
                        "source_option_id": option_id, "status": "conditional",
                        "assessment": "Reviewed against the supplied source option.",
                        "limitations": "No additional evidence claimed.", "evidence_ids": [],
                    } for option_id in ("o1", "o2")])
                if schema is PharmacyEvidenceSupportMatrixCompletion:
                    return PharmacyEvidenceSupportMatrixCompletion(evidence_support_matrix=[{
                        "clinical_question": f"Evidence for {option_id}", "option_ids": [option_id],
                        "evidence_ids": [], "support": "unsupported",
                        "patient_applicability": "No additional evidence is available.",
                        "limitations_and_next_step": "Review source evidence before use.",
                    } for option_id in ("o1", "o2")])
                raise AssertionError("targeted clinical completion must not regenerate the full Output")
            return SimpleNamespace(invoke=invoke)

    recovered, kind = graph._recover_completed_candidate(
        Model(), "pharmacy", graph.PHARMACY_AGENT, [], OncologyPharmacyOutput, error,
        "original patient record", {"review_source_options": source_options})
    assert kind == "clinical_completion"
    assert [schema for schema, _ in calls] == [
        PharmacyFactChecksCompletion, PharmacyOptionReviewsCompletion,
        PharmacyEvidenceSupportMatrixCompletion]
    assert "original patient record" in calls[0][1]
    assert "second actual upstream option" in calls[1][1]
    assert "ph_existing" in calls[2][1]
    assert [row["source_option_id"] for row in recovered["pharmacy_assessment"][
        "option_reviews"]] == ["o1", "o2"]
    assert {option_id for row in recovered["pharmacy_assessment"]["evidence_support_matrix"]
            for option_id in row["option_ids"]} == {"o1", "o2"}
    normalized = OncologyPharmacyOutput.model_validate(original).model_dump()
    for field, value in normalized["pharmacy_assessment"].items():
        if field not in {"fact_checks", "option_reviews", "evidence_support_matrix"}:
            assert recovered["pharmacy_assessment"][field] == value



def _source_options_and_matrix():
    source_options = [
        {"option_id": "o1", "title": "first actual upstream option"},
        {"option_id": "o2", "title": "second actual upstream option"},
    ]
    matrix = [{
        "clinical_question": f"Evidence for {option_id}", "option_ids": [option_id],
        "evidence_ids": [], "support": "unsupported",
        "patient_applicability": "No additional evidence is available.",
        "limitations_and_next_step": "Review source evidence before use.",
    } for option_id in ("o1", "o2")]
    return source_options, matrix


def _completed_option_reviews():
    from core.schema_repair import PharmacyOptionReviewsCompletion
    return PharmacyOptionReviewsCompletion(option_reviews=[{
        "source_option_id": option_id, "status": "conditional",
        "assessment": "Reviewed against the supplied source option.",
        "limitations": "No additional evidence claimed.", "evidence_ids": [],
    } for option_id in ("o1", "o2")])


def test_structurally_valid_partial_option_reviews_still_require_execution_coverage():
    import core.v9_orchestrator_graph as graph
    from core.schema_repair import PharmacyOptionReviewsCompletion
    from schemas.v6_expert_schemas import OncologyPharmacyOutput

    candidate = _pharmacy_candidate_with_missing_dose_sources()
    for row in candidate["pharmacy_assessment"]["medication_reconciliation"]:
        row["fact_ref"] = "patient-record/medications"
    source_options, matrix = _source_options_and_matrix()
    candidate["pharmacy_assessment"]["evidence_support_matrix"] = matrix
    candidate["pharmacy_assessment"]["option_reviews"] = (
        candidate["pharmacy_assessment"]["option_reviews"][:1])
    error = SchemaContractValidationError("source option coverage changed")
    error.repair_candidate = candidate
    calls = []

    class Model:
        def with_structured_output(self, schema, **kwargs):
            assert schema is PharmacyOptionReviewsCompletion
            calls.append(schema)
            return SimpleNamespace(invoke=lambda messages: _completed_option_reviews())

    recovered, kind = graph._recover_completed_candidate(
        Model(), "pharmacy", graph.PHARMACY_AGENT, [], OncologyPharmacyOutput, error,
        "patient", {"review_source_options": source_options})
    assert kind == "clinical_completion"
    assert calls == [PharmacyOptionReviewsCompletion]
    assert {row["source_option_id"] for row in recovered["pharmacy_assessment"][
        "option_reviews"]} == {"o1", "o2"}


def test_unavailable_source_options_cannot_admit_partial_targeted_completion():
    import core.v9_orchestrator_graph as graph
    from schemas.v6_expert_schemas import OncologyPharmacyOutput

    candidate = _pharmacy_candidate_with_missing_dose_sources()
    candidate["pharmacy_assessment"]["fact_checks"] = []
    candidate["pharmacy_assessment"]["option_reviews"] = []
    error = SchemaContractValidationError("incomplete clinical candidate")
    error.repair_candidate = candidate

    class Model:
        def with_structured_output(self, schema, **kwargs):
            from core.schema_repair import PharmacyFactChecksCompletion
            assert schema is PharmacyFactChecksCompletion
            return SimpleNamespace(invoke=lambda messages: PharmacyFactChecksCompletion(
                fact_checks=_pharmacy_candidate_with_missing_dose_sources()[
                    "pharmacy_assessment"]["fact_checks"]))

    assert graph._recover_completed_candidate(
        Model(), "pharmacy", graph.PHARMACY_AGENT, [], OncologyPharmacyOutput, error,
        "patient", {}) is None


def test_second_targeted_transport_error_retains_latest_completed_candidate():
    import core.v9_orchestrator_graph as graph
    from core.schema_repair import PharmacyFactChecksCompletion
    from schemas.v6_expert_schemas import OncologyPharmacyOutput

    candidate = _pharmacy_candidate_with_missing_dose_sources()
    expected_facts = PharmacyFactChecksCompletion(
        fact_checks=candidate["pharmacy_assessment"]["fact_checks"]).model_dump()["fact_checks"]
    candidate["pharmacy_assessment"]["fact_checks"] = []
    candidate["pharmacy_assessment"]["option_reviews"] = []

    class Model:
        def with_structured_output(self, schema, **kwargs):
            if schema is PharmacyFactChecksCompletion:
                return SimpleNamespace(invoke=lambda messages: PharmacyFactChecksCompletion(
                    fact_checks=expected_facts))
            return SimpleNamespace(invoke=lambda messages: (_ for _ in ()).throw(
                ConnectionError("option completion transport lost")))

    with pytest.raises(ConnectionError, match="option completion transport lost") as captured:
        graph._complete_targeted_pharmacy_fields(
            Model(), "pharmacy", graph.PHARMACY_AGENT, OncologyPharmacyOutput,
            "patient", {"review_source_options": _source_options_and_matrix()[0]}, candidate)
    retained = captured.value.repair_candidate
    assert retained["pharmacy_assessment"]["fact_checks"] == expected_facts
    assert retained["pharmacy_assessment"]["option_reviews"] == []


def test_full_clinical_completion_success_cannot_bypass_source_option_coverage():
    import core.v9_orchestrator_graph as graph
    from core.schema_repair import PharmacyOptionReviewsCompletion
    from schemas.v6_expert_schemas import OncologyPharmacyOutput

    candidate = _pharmacy_candidate_with_missing_dose_sources()
    for row in candidate["pharmacy_assessment"]["medication_reconciliation"]:
        row["fact_ref"] = "patient-record/medications"
    source_options, matrix = _source_options_and_matrix()
    candidate["pharmacy_assessment"]["evidence_support_matrix"] = matrix
    candidate["pharmacy_assessment"]["option_reviews"] = (
        candidate["pharmacy_assessment"]["option_reviews"][:1])
    calls = []

    class Model:
        def with_structured_output(self, schema, **kwargs):
            calls.append(schema)
            if schema is OncologyPharmacyOutput:
                return SimpleNamespace(invoke=lambda messages: OncologyPharmacyOutput.model_validate(
                    candidate))
            assert schema is PharmacyOptionReviewsCompletion
            return SimpleNamespace(invoke=lambda messages: _completed_option_reviews())

    recovered = graph._run_bounded_clinical_structured_completion(
        Model(), "pharmacy", graph.PHARMACY_AGENT, OncologyPharmacyOutput, "patient",
        {"review_source_options": source_options}, [], [], False, "", "",
        {"pharmacy_assessment": "malformed"}, None)
    assert calls == [OncologyPharmacyOutput, PharmacyOptionReviewsCompletion]
    assert {row["source_option_id"] for row in recovered["pharmacy_assessment"][
        "option_reviews"]} == {"o1", "o2"}


def test_three_targeted_fields_leave_at_most_one_nested_schema_repair():
    from copy import deepcopy
    import core.v9_orchestrator_graph as graph
    from core.schema_repair import (
        PharmacyEvidenceSupportMatrixCompletion, PharmacyFactChecksCompletion,
        PharmacyOptionReviewsCompletion,
    )
    from schemas.v6_expert_schemas import OncologyPharmacyOutput

    candidate = _pharmacy_candidate_with_missing_dose_sources()
    original = deepcopy(candidate)
    candidate["pharmacy_assessment"]["fact_checks"] = []
    candidate["pharmacy_assessment"]["option_reviews"] = []
    candidate["pharmacy_assessment"]["evidence_support_matrix"] = []
    source_options, matrix = _source_options_and_matrix()
    error = SchemaContractValidationError("incomplete clinical candidate")
    error.repair_candidate = candidate
    calls = []

    class Model:
        def with_structured_output(self, schema, **kwargs):
            calls.append(schema)
            if schema is PharmacyFactChecksCompletion:
                return SimpleNamespace(invoke=lambda messages: PharmacyFactChecksCompletion(
                    fact_checks=original["pharmacy_assessment"]["fact_checks"]))
            if schema is PharmacyOptionReviewsCompletion:
                return SimpleNamespace(invoke=lambda messages: _completed_option_reviews())
            if schema is PharmacyEvidenceSupportMatrixCompletion:
                return SimpleNamespace(invoke=lambda messages: (
                    PharmacyEvidenceSupportMatrixCompletion(evidence_support_matrix=matrix)))
            assert schema is SchemaRepairEnvelope

            def invoke(messages):
                rows = deepcopy(original["pharmacy_assessment"]["medication_reconciliation"])
                for index, row in enumerate(rows):
                    row["fact_ref"] = f"patient-record/medications/{index}"
                return SchemaRepairEnvelope(output={
                    "pharmacy_assessment": {"medication_reconciliation": rows}})
            return SimpleNamespace(invoke=invoke)

    recovered, kind = graph._recover_completed_candidate(
        Model(), "pharmacy", graph.PHARMACY_AGENT, [], OncologyPharmacyOutput, error,
        "patient", {"review_source_options": source_options})
    assert kind == "schema_repair"
    assert calls == [
        PharmacyFactChecksCompletion, PharmacyOptionReviewsCompletion,
        PharmacyEvidenceSupportMatrixCompletion, SchemaRepairEnvelope]
    assert all(row.get("fact_ref") for row in recovered["pharmacy_assessment"][
        "medication_reconciliation"])


def test_nested_schema_repair_cannot_bypass_actual_read_evidence(monkeypatch):
    from copy import deepcopy
    import core.v9_orchestrator_graph as graph
    from schemas.v6_expert_schemas import OncologyPharmacyOutput

    candidate = _pharmacy_candidate_with_missing_dose_sources()
    assessment = candidate["pharmacy_assessment"]
    source_options, matrix = _source_options_and_matrix()
    assessment["evidence_support_matrix"] = matrix
    assessment["option_reviews"] = _completed_option_reviews().model_dump()["option_reviews"]
    assessment["evidence_obligations"] = []
    for row in assessment["evidence_support_matrix"]:
        row["support"] = "uncertain"
        row["evidence_ids"] = []
    for field, key in (
            ("option_reviews", "evidence_ids"),
            ("eligibility_and_safety", "rule_evidence_ids"),
            ("monitoring_and_reassessment", "evidence_ids"),
            ("findings", "evidence_ids")):
        for row in assessment.get(field) or []:
            row[key] = []
    error = SchemaContractValidationError("schema repair required")
    error.repair_candidate = candidate
    messages = [ToolMessage(content=json.dumps({
        "status": "success", "evidence_handle": "E-pharmacy-read", "offset": 0,
        "continuation_handle": "E-label:section:dosage_administration",
        "text": "Actual label text", "next_read": None,
    }), tool_call_id="read-1", name="fetch_evidence_receipt")]
    monkeypatch.setattr(graph, "_complete_targeted_pharmacy_fields", lambda *args: candidate)

    def reject_schema(*args):
        raise SchemaContractValidationError("schema repair required")

    monkeypatch.setattr(graph, "validate_specialist_output", reject_schema)
    repaired = deepcopy(candidate)
    repaired["reasoning"] = "latest repaired candidate"
    monkeypatch.setattr(graph, "_repair_completed_candidate", lambda *args, **kwargs: repaired)
    with pytest.raises(SchemaContractValidationError, match="used no actual read claims") as rejected:
        graph._recover_completed_candidate(
            object(), "pharmacy", graph.PHARMACY_AGENT, messages, OncologyPharmacyOutput,
            error, "patient", {"review_source_options": source_options})
    assert rejected.value.repair_candidate is repaired
    assert rejected.value.schema_repair_attempted is True


def test_initial_checkpoint_cannot_schema_repair_partial_option_coverage(monkeypatch):
    from copy import deepcopy
    import core.v9_orchestrator_graph as graph
    from core.schema_repair import (
        PharmacyEvidenceSupportMatrixCompletion, PharmacyOptionReviewsCompletion,
    )
    from schemas.v6_expert_schemas import OncologyPharmacyOutput

    candidate = _pharmacy_candidate_with_missing_dose_sources()
    candidate["pharmacy_assessment"]["medication_reconciliation"][1][
        "fact_ref"] = "patient-record/medications/1"
    source_options, matrix = _source_options_and_matrix()
    candidate["pharmacy_assessment"]["evidence_support_matrix"] = matrix[:1]
    candidate["pharmacy_assessment"]["option_reviews"] = (
        candidate["pharmacy_assessment"]["option_reviews"][:1])
    messages = [
        AIMessage(content="", tool_calls=[{
            "id": "checkpoint-partial-options", "name": "OncologyPharmacyOutput",
            "args": candidate,
        }]),
        ToolMessage(content="Error: deterministic checkpoint rejection",
                    tool_call_id="checkpoint-partial-options"),
    ]

    class Agent:
        def get_state(self, config):
            return SimpleNamespace(values={"messages": messages})

        def stream(self, *args, **kwargs):
            raise AssertionError("checkpoint recovery must not restart the clinical agent")

    calls = []

    class Model:
        def with_structured_output(self, schema, **kwargs):
            calls.append(schema)
            if schema is PharmacyOptionReviewsCompletion:
                return SimpleNamespace(invoke=lambda messages: _completed_option_reviews())
            if schema is PharmacyEvidenceSupportMatrixCompletion:
                return SimpleNamespace(invoke=lambda messages: (
                    PharmacyEvidenceSupportMatrixCompletion(evidence_support_matrix=matrix)))
            assert schema is SchemaRepairEnvelope

            def invoke(messages):
                rows = deepcopy(candidate["pharmacy_assessment"]["medication_reconciliation"])
                for index, row in enumerate(rows):
                    row["fact_ref"] = f"patient-record/medications/{index}"
                return SchemaRepairEnvelope(output={"pharmacy_assessment": {
                    "medication_reconciliation": rows}})
            return SimpleNamespace(invoke=invoke)

    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: Agent())
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": Model(), "system_prompt": "repair",
        "response_format": SimpleNamespace(schema=OncologyPharmacyOutput)})
    record = graph.call_specialist({
        "agent_name": graph.PHARMACY_AGENT, "patient_input": "patient",
        "review_source_options": source_options,
    })["sa_outputs"][0]
    assert record["status"] == "success"
    assert calls == [
        PharmacyOptionReviewsCompletion, PharmacyEvidenceSupportMatrixCompletion,
        SchemaRepairEnvelope]
    assert {row["source_option_id"] for row in record["output"]["pharmacy_assessment"][
        "option_reviews"]} == {"o1", "o2"}
    assert {option_id for row in record["output"]["pharmacy_assessment"][
        "evidence_support_matrix"] for option_id in row["option_ids"]} == {"o1", "o2"}



def test_schema_only_post_targeted_validation_retains_latest_rejected_candidate(monkeypatch):
    from copy import deepcopy
    import core.v9_orchestrator_graph as graph
    from core.schema_repair import (
        PharmacyEvidenceSupportMatrixCompletion, PharmacyOptionReviewsCompletion,
    )
    from schemas.v6_expert_schemas import OncologyPharmacyOutput

    candidate = _pharmacy_candidate_with_missing_dose_sources()
    candidate["pharmacy_assessment"]["medication_reconciliation"][1][
        "fact_ref"] = "patient-record/medications/1"
    source_options, matrix = _source_options_and_matrix()
    candidate["pharmacy_assessment"]["evidence_support_matrix"] = matrix[:1]
    candidate["pharmacy_assessment"]["option_reviews"] = (
        candidate["pharmacy_assessment"]["option_reviews"][:1])
    messages = [
        AIMessage(content="", tool_calls=[{
            "id": "schema-only-latest-candidate", "name": "OncologyPharmacyOutput",
            "args": candidate,
        }]),
        ToolMessage(content="Error: deterministic checkpoint rejection",
                    tool_call_id="schema-only-latest-candidate"),
    ]

    class Agent:
        def get_state(self, config):
            return SimpleNamespace(values={"messages": messages})

        def stream(self, *args, **kwargs):
            raise AssertionError("schema-only recovery must not restart the clinical agent")

    class Model:
        def with_structured_output(self, schema, **kwargs):
            if schema is SchemaRepairEnvelope:
                def invoke(messages):
                    rows = deepcopy(candidate["pharmacy_assessment"]["medication_reconciliation"])
                    for index, row in enumerate(rows):
                        row["fact_ref"] = f"patient-record/medications/{index}"
                    return SchemaRepairEnvelope(output={"pharmacy_assessment": {
                        "medication_reconciliation": rows}})
                return SimpleNamespace(invoke=invoke)
            if schema is PharmacyOptionReviewsCompletion:
                return SimpleNamespace(invoke=lambda messages: _completed_option_reviews())
            assert schema is PharmacyEvidenceSupportMatrixCompletion
            forged = deepcopy(matrix)
            forged[0]["evidence_ids"] = ["ph_forged"]
            return SimpleNamespace(invoke=lambda messages: (
                PharmacyEvidenceSupportMatrixCompletion(evidence_support_matrix=forged)))

    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: Agent())
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": Model(), "system_prompt": "repair",
        "response_format": SimpleNamespace(schema=OncologyPharmacyOutput)})
    record = graph.call_specialist({
        "agent_name": graph.PHARMACY_AGENT, "patient_input": "patient",
        "review_source_options": source_options,
        "revision_tasks": [{"target_field": "structured_output"}],
    })["sa_outputs"][0]
    assert record["status"] == "failed"
    retained = record["output"]["pharmacy_assessment"]
    assert {row["source_option_id"] for row in retained["option_reviews"]} == {"o1", "o2"}
    assert len(retained["evidence_support_matrix"]) == 2
    assert retained["evidence_support_matrix"][0]["evidence_ids"] == ["ph_forged"]
    assert record["schema_repair_diagnostic"]["candidate_sha256"]
