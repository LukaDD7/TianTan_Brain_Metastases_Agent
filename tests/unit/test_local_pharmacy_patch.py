"""Local evidence repair preserves clinical output and exact review boundaries."""
from copy import deepcopy
import json

import pytest

from core.evidence_receipts import ReceiptStore, _fetch_v1
from core.local_pharmacy_patch import (
    apply_pharmacy_evidence_patch, eligible_pharmacy_patch_task, pharmacy_patch_prompt,
)
from skills.evidence_reliability.scripts.handoff import receipt_handle


def fixture():
    context = {"evidence_handoff_version": "1.0.0", "evidence_policy": "standard",
               "pharmacy_review_v1": True, "receipt_run_id": "synthetic"}
    store = ReceiptStore(context, "synthetic/oncology-pharmacy-specialist")
    source = store.record("pharmacy_label_lookup", {"drug_name": "synthetic"}, {
        "status": "success", "retrieval_status": "content_available",
        "safety_sections": {"warnings_precautions": "synthetic warning text"},
    })
    result = _fetch_v1(store, context, receipt_handle(source) + ":section:warnings_precautions", 0, 6000, "")
    read = next(row for row in store.rows() if row["tool_name"] == "fetch_evidence_receipt")
    record = {
        "agent": "oncology-pharmacy-specialist", "output_id": "synthetic/oncology-pharmacy-specialist/3",
        "source_revision": 3, "status": "success", "extraction_method": "tool_calls",
        "output": {
            "reasoning": "synthetic execution fixture",
            "pharmacy_assessment": {"fact_checks": [{"parameter": parameter,
                "status": "missing", "source_quote": None,
                "assessment": "No synthetic fact supplied."}
                for parameter in ("hepatic_function", "neutrophils", "patient_preferences",
                                  "platelets", "prior_toxicity", "renal_function")] + [{
                "parameter": "current_medications", "status": "uncertain",
                "source_quote": "prefixed field label",
                "assessment": "No actual current medication list is supplied."}],
            "medication_reconciliation": [], "option_reviews": [],
            "eligibility_and_safety": [], "monitoring_and_reassessment": [],
            "evidence_obligations": [], "findings": [], "limitations": "synthetic only"},
            "pharmacy_citations": [{"claim_id": "ph_1", "claim": "synthetic warning",
                "citation": "synthetic label", "evidence_level": "Drug label",
                "source_core_summary": "synthetic warning text", "evidence_handle": "Eunknown"}],
        },
    }
    return context, store, read, record


def test_handle_patch_preserves_other_output_and_requires_exact_review():
    context, store, read, record = fixture()
    context["_receipt_store"] = store
    task = {"finding_id": "binding_ph_1", "target_field": "ph_1", "acceptance_checks": []}
    assert eligible_pharmacy_patch_task(task, record) == "evidence_handle"
    kind, prompt = pharmacy_patch_prompt(task, record, "synthetic record", store.rows())
    assert kind == "evidence_handle"
    assert len(prompt) < 2000
    updated = apply_pharmacy_evidence_patch(
        record, task, {"evidence_handle": receipt_handle(read),
                       "evidence_receipt_id": read["receipt_id"]},
        "synthetic record", store.rows(), context)
    assert updated["source_revision"] == 4
    for key in ("medication_reconciliation", "option_reviews", "eligibility_and_safety",
                "monitoring_and_reassessment", "evidence_obligations", "findings", "limitations"):
        assert updated["output"]["pharmacy_assessment"][key] == record["output"]["pharmacy_assessment"][key]
    assert updated["output"]["pharmacy_assessment"]["fact_checks"][-1]["assessment"] == record["output"]["pharmacy_assessment"]["fact_checks"][-1]["assessment"]
    assert updated["output"]["pharmacy_citations"][0]["claim"] == "synthetic warning"
    assert updated["binding_findings"] == []
    assert record["output"]["pharmacy_citations"][0]["evidence_handle"] == "Eunknown"


def test_quote_patch_is_verbatim_and_does_not_rewrite_assessment():
    context, store, _, record = fixture()
    task = {"finding_id": "wv_quote", "target_field": "fact_checks.current_medications",
            "acceptance_checks": []}
    kind, prompt = pharmacy_patch_prompt(task, record, "actual patient medication text", [])
    assert kind == "source_quote"
    assert len(prompt) < 2000
    updated = apply_pharmacy_evidence_patch(
        record, task, {"source_quote": "actual patient medication"},
        "actual patient medication text", store.rows(), context)
    fact = updated["output"]["pharmacy_assessment"]["fact_checks"][-1]
    assert fact["source_quote"] == "actual patient medication"
    assert fact["status"] == "uncertain"
    with pytest.raises(ValueError, match="verbatim"):
        apply_pharmacy_evidence_patch(record, task, {"source_quote": "invented"},
                                      "actual patient medication text", store.rows(), context)


def test_live_local_patch_node_uses_single_small_prompt_and_exact_submission(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from core.evidence_policy import evidence_context
    from core.revision_tracking import evaluate_tasks
    from core.local_pharmacy_patch import PharmacyEvidencePatch
    from langchain_core.messages import HumanMessage
    context, store, read, record = fixture()
    task = {"owner": "oncology-pharmacy-specialist", "finding_id": "binding_ph_1",
            "target_field": "ph_1", "status": "unresolved", "baseline_revision": 2,
            "baseline_output_id": "old", "acceptance_checks": [
                {"kind": "bound_claims", "path": "", "claim_ids": ["ph_1"]}]}
    record["binding_findings"] = [{"claim_id": "ph_1", "reason": "unknown_or_ambiguous_run_handle",
                                  "source_handle": "Eunknown", "recovery": "read exact receipt"}]
    ledger = {"oncology-pharmacy-specialist:binding_ph_1": task}
    prompts = []

    class Model:
        def with_structured_output(self, schema):
            assert schema is PharmacyEvidencePatch
            return self

        def invoke(self, messages):
            prompts.append(messages[-1].content)
            return PharmacyEvidencePatch(kind="evidence_handle",
                                         evidence_handle=receipt_handle(read),
                                         evidence_receipt_id=read["receipt_id"])

    monkeypatch.setattr(graph, "get_subagent_client_langchain", lambda: Model())
    with evidence_context(context):
        result = graph.node_local_pharmacy_evidence_patch({
            "patient_input": "synthetic", "run_contract_context": context,
            "sa_outputs": [record], "sa_revision_tasks": ledger,
            "evidence_receipts": store.rows(), "workflow_validation": {"findings": []},
        }, {"configurable": {"thread_id": "synthetic", "trace_run_dir": "synthetic"}})
    assert len(prompts) == 1 and len(prompts[0]) < 2000
    updated = result["sa_outputs"][0]
    task = result["sa_revision_tasks"]["oncology-pharmacy-specialist:binding_ph_1"]
    assert updated["source_revision"] == 4
    assert updated["binding_findings"] == []
    assert task["status"] == "awaiting_clinical_review"
    assert task["checked_revision"] == 4
    assert result["sa_revision_requests"] == []


def test_bad_handle_and_clinical_rewrite_are_rejected():
    context, store, _, record = fixture()
    task = {"finding_id": "binding_ph_1", "target_field": "ph_1", "acceptance_checks": []}
    with pytest.raises(ValueError, match="actual evidence_handle"):
        apply_pharmacy_evidence_patch(record, task, {}, "record", store.rows(), context)
    updated = apply_pharmacy_evidence_patch(
        record, task, {"evidence_handle": "Eunknown"}, "record", store.rows(), context)
    assert updated["binding_findings"][0]["reason"] == "unknown_or_ambiguous_run_handle"
