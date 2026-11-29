from types import SimpleNamespace
from typing import get_args

from langchain_core.messages import AIMessage, ToolMessage
import pytest

from core.evidence_policy import evidence_context, validate_context
from core.evidence_receipts import ReceiptStore, _fetch_v1
from core.schema_utils import make_tool_strategy
from schemas.v6_expert_schemas import OncologyPharmacyOutput
from skills.evidence_reliability.scripts.handoff import receipt_handle
from skills_sa.oncology_pharmacy_sa.tests.fixtures import pharmacy_output


@pytest.mark.parametrize("obligation_ids", [(None,), ("P", "P")])
def test_stable_draft_uses_replayed_reads_for_deterministic_hydration(monkeypatch, obligation_ids):
    import core.v9_orchestrator_graph as graph
    import core.trace_recorder as trace_recorder

    context = validate_context({
        "evidence_handoff_version": "1.0.0",
        "evidence_policy": "standard",
        "pharmacy_review_v1": True,
        "pharmacy_execution_mode": "stable_v1",
        "receipt_run_id": "synthetic",
    })
    scope = f"synthetic/{graph.PHARMACY_AGENT}"
    store = ReceiptStore(context, scope)
    source = store.record("pharmacy_label_lookup", {
        "drug_name": "osimertinib",
        "expected_route": "oral",
        "required_sections": "warnings_precautions",
    }, {
        "status": "success",
        "retrieval_status": "content_available",
        "identity": {
            "canonical_name": "osimertinib",
            "active_ingredients": ["OSIMERTINIB"],
            "route": "oral",
            "jurisdiction": "US",
        },
        "safety_sections": {"warnings_precautions": "synthetic label warning"},
    })
    read_result = _fetch_v1(
        store, context, receipt_handle(source) + ":section:warnings_precautions",
        0, 6000, "")
    read_call = {
        "id": "read-1",
        "name": "fetch_evidence_receipt",
        "args": {
            "receipt_id": receipt_handle(source) + ":section:warnings_precautions",
            "offset": 0,
            "max_chars": 6000,
        },
    }

    options = [{
        "option_id": "o1",
        "action": "contingent",
        "title": "synthetic option",
        "components": [{"drug_name": "osimertinib", "route": "oral"}],
    }]
    upstream = [{
        "agent": "primary-oncology-specialist",
        "output_id": "synthetic/primary/0",
        "source_revision": 0,
        "status": "success",
        "extraction_method": "structured_response",
        "output": {"systemic_assessment": {"systemic_options": options}},
    }]
    draft = pharmacy_output(upstream)
    assessment = draft["pharmacy_assessment"]
    assessment["evidence_support_matrix"] = [{
        "clinical_question": "synthetic implementation question",
        "option_ids": ["o1"],
        "evidence_ids": [],
        "support": "uncertain",
        "patient_applicability": "synthetic only",
        "limitations_and_next_step": "synthetic only",
    }]
    assessment["evidence_obligations"] = [{
        **({"obligation_id": obligation_id} if obligation_id is not None else {}),
        "option_ids": ["o1"],
        "drug_or_regimen": "osimertinib",
        "purpose": "safety",
        "explanation": "synthetic clinical explanation",
    } for obligation_id in obligation_ids]
    output_call = {
        "id": "output-1",
        "name": "OncologyPharmacyOutput",
        "args": draft,
    }
    messages = [
        AIMessage(content="", tool_calls=[read_call]),
        ToolMessage(content=read_result, name="fetch_evidence_receipt",
                    tool_call_id="read-1"),
        AIMessage(content="", tool_calls=[output_call]),
        ToolMessage(content="Success", tool_call_id="output-1"),
    ]

    class Agent:
        def __init__(self):
            self.reads = 0

        def get_state(self, config):
            self.reads += 1
            return SimpleNamespace(values={} if self.reads == 1 else {"messages": messages})

        def stream(self, payload, **kwargs):
            yield {"messages": messages}

    captured = {}
    original_strategy = make_tool_strategy(OncologyPharmacyOutput)
    config = {
        "model": None,
        "system_prompt": "pharmacy",
        "response_format": original_strategy,
    }

    def create(**kwargs):
        captured.update(kwargs)
        return Agent()

    monkeypatch.setattr(graph, "create_deep_agent", create)
    monkeypatch.setattr(graph, "configure_clinical_model_profile", lambda model: None)
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: config)
    monkeypatch.setattr(trace_recorder, "get_sa_checkpointer", lambda *args: object())
    trace_recorder._SA_CHECKPOINTER_CACHE.clear()

    with evidence_context(context):
        result = graph.call_specialist({
            "agent_name": graph.PHARMACY_AGENT,
            "patient_input": "synthetic",
            "run_contract_context": context,
            "evidence_receipts": [source],
            "review_context_sha256": "a" * 64,
            "review_option_ids": ["o1"],
            "review_source_options": options,
            "review_upstream_outputs": upstream,
        }, {"configurable": {"thread_id": "synthetic", "trace_run_dir": "synthetic"}})

    schema = captured["response_format"].schema
    assert schema.__name__ == "OncologyPharmacyOutput"
    assert schema is not OncologyPharmacyOutput
    draft_assessment = schema.model_fields["pharmacy_assessment"].annotation
    obligation_schema = get_args(
        draft_assessment.model_fields["evidence_obligations"].annotation)[0]
    matrix_schema = get_args(
        draft_assessment.model_fields["evidence_support_matrix"].annotation)[0]
    assert set(obligation_schema.model_fields) == {
        "obligation_id", "option_ids", "drug_or_regimen", "purpose", "explanation",
    }
    assert not obligation_schema.model_fields["obligation_id"].is_required()
    assert "component_names" not in matrix_schema.model_fields
    assert config["response_format"] is original_strategy

    record = result["sa_outputs"][0]
    assert record["status"] == "success", record.get("error_message")
    for index, obligation in enumerate(record["output"]["pharmacy_assessment"]["evidence_obligations"], start=1):
        assert obligation["obligation_id"] == f"P-{index:02d}"
        assert obligation["status"] == "fulfilled"
        assert obligation["regimen_components"] == ["osimertinib"]
        assert obligation["required_sections"] == ["warnings_precautions"]
        assert len(obligation["receipt_ids"]) == 2
    replayed_read = result["evidence_receipts"][0]
    assert record["replayed_read_receipt_ids"] == [replayed_read["receipt_id"]]
    assert obligation["receipt_ids"][-1] == receipt_handle(replayed_read)
    assert record["output"]["pharmacy_assessment"]["evidence_support_matrix"][0][
        "component_names"] == ["osimertinib"]


def test_initial_draft_assigns_execution_owned_obligation_ids_without_mutating_input():
    from schemas.pharmacy import EvidenceObligationDraft
    from schemas.v6_expert_schemas import pharmacy_output_draft_schema

    draft = pharmacy_output()
    draft["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "P",
        "option_ids": ["o1"],
        "drug_or_regimen": "synthetic-first",
        "purpose": "safety",
        "explanation": "First clinical obligation",
    }, {
        "obligation_id": "P",
        "option_ids": ["o1"],
        "drug_or_regimen": "synthetic-second",
        "purpose": "implementation",
        "explanation": "Second clinical obligation",
    }]

    validated = pharmacy_output_draft_schema().model_validate(draft)
    rows = validated.pharmacy_assessment.evidence_obligations
    assert [row.obligation_id for row in rows] == ["P-01", "P-02"]
    assert [row["obligation_id"] for row in draft["pharmacy_assessment"]["evidence_obligations"]] == ["P", "P"]
    with pytest.raises(ValueError):
        EvidenceObligationDraft.model_validate({
            "option_ids": ["o1"],
            "drug_or_regimen": "synthetic-revision",
            "purpose": "safety",
            "explanation": "Stable revisions must identify their existing target",
        })


def test_draft_preserves_unique_revision_identities_and_rejects_ambiguous_references():
    from schemas.v6_expert_schemas import pharmacy_output_draft_schema

    draft = pharmacy_output()
    draft["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": obligation_id,
        "option_ids": ["o1"],
        "drug_or_regimen": "synthetic-" + obligation_id,
        "purpose": "safety",
        "explanation": "Preserve this object across a complete revision",
    } for obligation_id in ("OB-1", "OB-2")]
    draft["pharmacy_assessment"]["findings"] = [{
        "finding_id": "F-1",
        "kind": "missing_evidence",
        "owner": "oncology-pharmacy-specialist",
        "location": "evidence_obligations.OB-1",
        "description": "Synthetic limitation",
        "repair_instruction": "Read the required source",
        "option_ids": ["o1"],
    }]
    validated = pharmacy_output_draft_schema().model_validate(draft)
    assert [row.obligation_id for row in validated.pharmacy_assessment.evidence_obligations] == ["OB-1", "OB-2"]
    assert validated.pharmacy_assessment.findings[0].location == "evidence_obligations.OB-1"

    draft["pharmacy_assessment"]["evidence_obligations"][1]["obligation_id"] = "OB-1"
    for location in (
            "evidence_obligations.OB-1",
            "pharmacy_assessment.evidence_obligations.OB-1",
            "pharmacy_assessment.evidence_obligations.OB-1.explanation"):
        draft["pharmacy_assessment"]["findings"][0]["location"] = location
        with pytest.raises(ValueError, match="Ambiguous pharmacy obligation reference"):
            pharmacy_output_draft_schema().model_validate(draft)

    draft["pharmacy_assessment"]["evidence_obligations"][0]["obligation_id"] = " OB-1 "
    draft["pharmacy_assessment"]["evidence_obligations"][1]["obligation_id"] = "OB-2"
    with pytest.raises(ValueError, match="surrounding whitespace"):
        pharmacy_output_draft_schema().model_validate(draft)
