"""Early formal repair, transport classification and exact request telemetry."""
import json
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from pydantic import BaseModel, Field, ValidationError

from core.schema_repair import (
    clinical_completion_required, project_rejected_output_for_repair,
    repair_specialist_output, schema_repair_checkpoint_context,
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


def test_large_rejected_output_uses_bounded_error_projection_and_restores_omitted_fields():
    class Bundle(BaseModel):
        field: str
        large: str
        note: str | None = None
        citations: list[dict] = Field(default_factory=list)

    invalid = {"field": 1, "large": "x" * 130000}
    try:
        Bundle.model_validate(invalid)
    except ValidationError as exc:
        projected = project_rejected_output_for_repair(invalid, exc, Bundle)
    else:
        raise AssertionError("fixture must fail schema validation")
    assert projected == {"field": 1}
    repaired = repair_specialist_output(
        {"field": "corrected", "large": "rewritten", "note": "INJECTED",
         "citations": [{"claim_id": "FABRICATED"}]}, invalid, Bundle,
        projected=True, projection=projected)
    assert repaired == {
        "field": "corrected", "large": invalid["large"], "note": None, "citations": []}


def test_repair_restores_omitted_fields_inside_equal_length_object_lists():
    from typing import Literal

    class Item(BaseModel):
        episode_id: str
        status: Literal["valid"]
        note: str | None = None

    class Assessment(BaseModel):
        history: list[Item]

    class Bundle(BaseModel):
        assessment: Assessment

    invalid = {"assessment": {"history": [
        {"episode_id": "EP-01", "status": "bad", "note": "FIRST ORIGINAL"},
        {"episode_id": "EP-02", "status": "valid", "note": "SECOND ORIGINAL"},
    ]}}
    try:
        Bundle.model_validate(invalid)
    except ValidationError as exc:
        projected = project_rejected_output_for_repair(invalid, exc, Bundle)
    else:
        raise AssertionError("fixture must fail schema validation")
    repaired = repair_specialist_output(
        {"assessment": {"history": [
            {"episode_id": "EP-01", "status": "valid"},
            {"episode_id": "EP-02", "status": "valid"},
        ]}}, invalid, Bundle, projected=True, projection=projected,
        repairable_keys=["assessment"])
    assert [row["note"] for row in repaired["assessment"]["history"]] == [
        "FIRST ORIGINAL", "SECOND ORIGINAL"]
    with pytest.raises(ValueError, match="reorder or mix"):
        repair_specialist_output(
            {"assessment": {"history": [
                {"episode_id": "EP-02", "status": "valid"},
                {"episode_id": "EP-01", "status": "valid"},
            ]}}, invalid, Bundle, projected=True, projection=projected,
            repairable_keys=["assessment"])
    with pytest.raises(ValueError, match="add, remove"):
        repair_specialist_output(
            {"assessment": {"history": []}}, invalid, Bundle,
            projected=True, projection=projected, repairable_keys=["assessment"])


def test_repair_can_link_existing_gaps_without_creating_clinical_list_items():
    from typing import Literal
    from pydantic import model_validator

    class Gap(BaseModel):
        gap_id: str

    class Coverage(BaseModel):
        slot: str
        status: Literal["answered", "conditional", "unresolved"]
        rationale: str
        gap_ids: list[str] = Field(default_factory=list)

    class Assessment(BaseModel):
        decision_gaps: list[Gap]
        coverage_review: list[Coverage]

        @model_validator(mode="after")
        def check_references(self):
            known = {gap.gap_id for gap in self.decision_gaps}
            for item in self.coverage_review:
                if not set(item.gap_ids).issubset(known):
                    raise ValueError("Unknown gap reference")
                if item.status in {"conditional", "unresolved"} and not item.gap_ids:
                    raise ValueError("Conditional/unresolved coverage needs actionable gaps")
            return self

    class Bundle(BaseModel):
        systemic_assessment: Assessment

    invalid = {"systemic_assessment": {
        "decision_gaps": [{"gap_id": "dg_regimen_continuation"}, {"gap_id": "dg_labs_safety"}],
        "coverage_review": [
            {"slot": "current_regimen", "status": "conditional",
             "rationale": "Current regimen continuation is unknown.", "gap_ids": []},
            {"slot": "prior_failure", "status": "answered",
             "rationale": "Prior failure is recorded.", "gap_ids": []},
        ],
    }}
    coverage = invalid["systemic_assessment"]["coverage_review"]
    repaired_coverage = [
        {**coverage[0], "gap_ids": ["dg_regimen_continuation"]}, coverage[1]]
    repaired = repair_specialist_output(
        {"systemic_assessment": {"coverage_review": repaired_coverage}},
        invalid, Bundle, projected=True, projection=invalid,
        repairable_keys=["systemic_assessment"])
    assert repaired["systemic_assessment"]["coverage_review"][0]["gap_ids"] == [
        "dg_regimen_continuation"]

    from copy import deepcopy
    unknown_invalid = deepcopy(invalid)
    unknown_coverage = unknown_invalid["systemic_assessment"]["coverage_review"]
    unknown_coverage[0]["gap_ids"] = ["dg_regimen_continuation"]
    unknown_coverage[1]["gap_ids"] = ["dg_undeclared"]
    pruned = repair_specialist_output(
        {"systemic_assessment": {"coverage_review": [
            unknown_coverage[0], {**unknown_coverage[1], "gap_ids": []}]}},
        unknown_invalid, Bundle, projected=True, projection=unknown_invalid,
        repairable_keys=["systemic_assessment"])
    assert pruned["systemic_assessment"]["coverage_review"][1]["gap_ids"] == []

    with pytest.raises(ValueError, match="add, remove"):
        repair_specialist_output(
            {"systemic_assessment": {"coverage_review": [
                unknown_coverage[0], {**unknown_coverage[1], "gap_ids": ["dg_labs_safety"]}]}},
            unknown_invalid, Bundle, projected=True, projection=unknown_invalid,
            repairable_keys=["systemic_assessment"])

    second_rejected = deepcopy(repaired)
    second_rejected["systemic_assessment"]["coverage_review"][1]["gap_ids"] = ["dg_undeclared"]
    second_coverage = deepcopy(second_rejected["systemic_assessment"]["coverage_review"])
    second_coverage[0]["gap_ids"] = ["dg_labs_safety"]
    second_coverage[1]["gap_ids"] = []
    with pytest.raises(ValueError, match="add, remove"):
        repair_specialist_output(
            {"systemic_assessment": {"coverage_review": second_coverage}},
            second_rejected, Bundle, projected=True, projection=second_rejected,
            repairable_keys=["systemic_assessment"])

    duplicate_rejected = deepcopy(repaired)
    duplicate_rejected["systemic_assessment"]["coverage_review"][0]["gap_ids"] = [
        "dg_regimen_continuation", "dg_labs_safety"]
    duplicate_coverage = deepcopy(duplicate_rejected["systemic_assessment"]["coverage_review"])
    duplicate_coverage[0]["gap_ids"] = ["dg_regimen_continuation", "dg_regimen_continuation"]
    with pytest.raises(ValueError, match="add, remove"):
        repair_specialist_output(
            {"systemic_assessment": {"coverage_review": duplicate_coverage}},
            duplicate_rejected, Bundle, projected=True, projection=duplicate_rejected,
            repairable_keys=["systemic_assessment"])

    absent_invalid = deepcopy(invalid)
    absent_coverage = absent_invalid["systemic_assessment"]["coverage_review"]
    for item in absent_coverage:
        del item["gap_ids"]
    absent_repair = [
        {**absent_coverage[0], "gap_ids": ["dg_regimen_continuation"]},
        absent_coverage[1],
    ]
    absent = repair_specialist_output(
        {"systemic_assessment": {"coverage_review": absent_repair}},
        absent_invalid, Bundle, projected=True, projection=absent_invalid,
        repairable_keys=["systemic_assessment"])
    assert absent["systemic_assessment"]["coverage_review"][0]["gap_ids"] == [
        "dg_regimen_continuation"]
    assert absent["systemic_assessment"]["coverage_review"][1]["gap_ids"] == []
    with pytest.raises(ValueError, match="add, remove"):
        repair_specialist_output(
            {"systemic_assessment": {"coverage_review": [
                absent_repair[0], {**absent_coverage[1], "gap_ids": ["dg_labs_safety"]}]}},
            absent_invalid, Bundle, projected=True, projection=absent_invalid,
            repairable_keys=["systemic_assessment"])

    with pytest.raises(ValueError, match="Unknown gap reference"):
        repair_specialist_output(
            {"systemic_assessment": {"coverage_review": [
                {**coverage[0], "gap_ids": ["dg_fabricated"]}, coverage[1]]}},
            invalid, Bundle, projected=True, projection=invalid,
            repairable_keys=["systemic_assessment"])
    with pytest.raises(ValueError, match="add, remove"):
        repair_specialist_output(
            {"systemic_assessment": {"coverage_review": [
                repaired_coverage[0], {**coverage[1], "gap_ids": ["dg_regimen_continuation"]}]}},
            invalid, Bundle, projected=True, projection=invalid,
            repairable_keys=["systemic_assessment"])
    with pytest.raises(ValueError, match="add, remove"):
        repair_specialist_output(
            {"systemic_assessment": {
                "decision_gaps": [*invalid["systemic_assessment"]["decision_gaps"],
                                  {"gap_id": "dg_new"}],
                "coverage_review": repaired_coverage,
            }}, invalid, Bundle, projected=True, projection=invalid,
            repairable_keys=["systemic_assessment"])


def test_reference_pruning_is_exact_and_never_removes_valid_claims():
    class Bundle(BaseModel):
        assessment: dict
        pharmacy_citations: list[dict] = Field(default_factory=list)

    rejected = {
        "assessment": {
            "option_reviews": [{"evidence_ids": ["ph_keep", "wv_identity", "ph_also_keep"]}],
            "rules": [{"rule_evidence_ids": ["ph_keep", "finding_not_claim"]}],
        },
        "pharmacy_citations": [{"claim_id": "ph_keep"}, {"claim_id": "ph_also_keep"}],
    }
    repaired = repair_specialist_output({"assessment": {
        "option_reviews": [{"evidence_ids": ["ph_keep", "ph_also_keep"]}],
        "rules": [{"rule_evidence_ids": ["ph_keep"]}],
    }}, rejected, Bundle)
    assert repaired["assessment"]["option_reviews"][0]["evidence_ids"] == ["ph_keep", "ph_also_keep"]
    assert repaired["assessment"]["rules"][0]["rule_evidence_ids"] == ["ph_keep"]
    for invalid in (["ph_keep"], ["ph_also_keep", "ph_keep"], ["ph_keep", "ph_new", "ph_also_keep"]):
        with pytest.raises(ValueError, match="assessment.option_reviews.0.evidence_ids"):
            repair_specialist_output({"assessment": {
                "option_reviews": [{"evidence_ids": invalid}],
                "rules": [{"rule_evidence_ids": ["ph_keep"]}],
            }}, rejected, Bundle)


def test_repair_cannot_rename_scalar_clinical_list_values():
    class Bundle(BaseModel):
        assessment: dict

    rejected = {"assessment": {"option_ids": ["OPT_UNKNOWN_WRONG"], "components": ["pemetrexed"]}}
    with pytest.raises(ValueError, match="assessment.option_ids"):
        repair_specialist_output({"assessment": {
            "option_ids": ["o1"], "components": ["pemetrexed"],
        }}, rejected, Bundle)
    with pytest.raises(ValueError, match="assessment.components"):
        repair_specialist_output({"assessment": {
            "option_ids": ["OPT_UNKNOWN_WRONG"], "components": ["cisplatin"],
        }}, rejected, Bundle)
    assert repair_specialist_output({"assessment": {
        "option_ids": ["OPT_UNKNOWN_WRONG"], "components": ["pemetrexed"],
    }}, rejected, Bundle) == rejected
    with pytest.raises(ValueError, match="assessment.option_ids"):
        repair_specialist_output({"assessment": {"option_ids": ["o1"]}},
                                 {"assessment": {"option_ids": "OPT_UNKNOWN_WRONG"}}, Bundle)
    with pytest.raises(ValueError, match="assessment.findings"):
        repair_specialist_output({"assessment": {"findings": [{"option_ids": ["o1"]}]}},
                                 {"assessment": {}}, Bundle)
    with pytest.raises(ValueError, match="assessment.nested.rows"):
        repair_specialist_output({"assessment": {"nested": {"rows": [{"option_ids": ["o1"]}]}}},
                                 {"assessment": {}}, Bundle)
    with pytest.raises(ValueError, match="assessment.systemic_options"):
        repair_specialist_output({"assessment": {"systemic_options": [{"option_id": "o_hold"}]}},
                                 {}, Bundle)
    assert repair_specialist_output({"assessment": {"findings": []}},
                                    {"assessment": {}}, Bundle) == {"assessment": {"findings": []}}
    assert repair_specialist_output({"assessment": {}}, {}, Bundle) == {"assessment": {}}


@pytest.mark.parametrize("include_contract", [True, False])
def test_schema_repair_preserves_external_safety_claims_and_prunes_only_unknown_local_ids(include_contract):
    from core.schema_repair import schema_repair_output_context

    class Bundle(BaseModel):
        contract_id: str = "TTBM-MDT-PHARMACY"
        pharmacy_assessment: dict
        pharmacy_citations: list[dict] = Field(default_factory=list)

    rejected = {
        **({"contract_id": "TTBM-MDT-PHARMACY"} if include_contract else {}),
        "pharmacy_assessment": {"eligibility_and_safety": [{
            "condition_id": "c1", "rule_evidence_ids": ["cl_upstream", "ph_missing", "ph_keep"],
        }]},
        "pharmacy_citations": [{"claim_id": "ph_keep"}],
    }
    context = schema_repair_output_context(rejected, None, Bundle, tool_error="Error: unknown local ID")
    assert context["dangling_evidence_references"] == [{
        "path": "pharmacy_assessment.eligibility_and_safety.0.rule_evidence_ids",
        "unknown_claim_ids": ["ph_missing"],
    }]
    repaired = repair_specialist_output({"pharmacy_assessment": {
        "eligibility_and_safety": [{"condition_id": "c1", "rule_evidence_ids": ["cl_upstream", "ph_keep"]}],
    }}, rejected, Bundle)
    assert repaired["pharmacy_assessment"]["eligibility_and_safety"][0]["rule_evidence_ids"] == [
        "cl_upstream", "ph_keep"]


def test_repair_context_enumerates_all_dangling_reference_paths():
    class Bundle(BaseModel):
        assessment: dict
        pharmacy_citations: list[dict] = Field(default_factory=list)

    rejected = {"assessment": {
        "options": [{"evidence_ids": ["missing_one", "missing_two"]}],
        "rules": [{"rule_evidence_ids": ["missing_three"]}],
    }, "pharmacy_citations": [{"claim_id": "ph_keep"}]}
    try:
        Bundle.model_validate(rejected)
    except ValidationError as exc:
        raise AssertionError("fixture schema itself must accept the dangling IDs") from exc
    context = __import__("core.schema_repair", fromlist=[
        "schema_repair_output_context"]).schema_repair_output_context(
            rejected, None, Bundle, tool_error="Error: unknown evidence IDs")
    assert context["dangling_evidence_references"] == [
        {"path": "assessment.options.0.evidence_ids",
         "unknown_claim_ids": ["missing_one", "missing_two"]},
        {"path": "assessment.rules.0.rule_evidence_ids", "unknown_claim_ids": ["missing_three"]},
    ]


@pytest.mark.parametrize("assessment", [
    "bad", 42,
    {"fact_checks": [], "option_reviews": "bad"},
    {"fact_checks": [], "option_reviews": {"unexpected": True}},
    {"fact_checks": [], "option_reviews": 42},
])
def test_invalid_clinical_container_types_require_full_completion(assessment):
    from schemas.v6_expert_schemas import OncologyPharmacyOutput
    reason = clinical_completion_required({"pharmacy_assessment": assessment}, OncologyPharmacyOutput)
    assert reason is not None
    assert "formal schema repair" in reason


def test_oversized_projection_fails_closed_instead_of_truncating_structure():
    class Bundle(BaseModel):
        assessment: dict

    invalid = {"assessment": ["x" * 5000] * 20}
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
