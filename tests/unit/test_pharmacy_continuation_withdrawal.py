"""Pharmacy continuation and withdrawn-submission execution boundaries."""
from copy import deepcopy
import json

from core.evidence_receipts import ReceiptStore, _fetch_v1, bind_claim_receipts
from core.local_pharmacy_patch import (
    complete_label_section_reads, eligible_pharmacy_patch_task,
    pharmacy_patch_prompt, require_complete_withdrawal_disclosure,
)
from skills.evidence_reliability.scripts.handoff import receipt_handle


def _partial_label_context():
    context = {"evidence_handoff_version": "1.0.0", "evidence_policy": "standard",
               "pharmacy_review_v1": True, "receipt_run_id": "synthetic"}
    store = ReceiptStore(context, "synthetic/oncology-pharmacy-specialist")
    source = store.record("pharmacy_label_lookup", {"drug_name": "synthetic"}, {
        "status": "partial", "retrieval_status": "partial_content",
        "safety_sections": {"dosage_administration": "0123456789" * 1400},
    })
    result = _fetch_v1(store, context,
                       receipt_handle(source) + ":section:dosage_administration",
                       0, 6000, "")
    first = next(row for row in store.rows()
                 if row["tool_name"] == "fetch_evidence_receipt")
    claim = {"claim_id": "ph_1", "claim": "synthetic dose rule",
             "citation": "synthetic label", "evidence_level": "Drug label",
             "source_core_summary": "synthetic", "evidence_handle": receipt_handle(first)}
    record = {"agent": "oncology-pharmacy-specialist", "output_id": "synthetic/oncology-pharmacy-specialist/0",
              "source_revision": 0, "status": "success", "extraction_method": "tool_calls",
              "output": {"pharmacy_assessment": {}, "pharmacy_citations": [claim]}}
    return context, store, record


def test_partial_label_read_is_completed_before_local_model_patch():
    context, store, record = _partial_label_context()
    claim = record["output"]["pharmacy_citations"][0]
    assert bind_claim_receipts([claim], store.rows(), context)
    added = complete_label_section_reads(store, context, [claim])
    assert len(added) == 3
    offsets = [json.loads(row["result_json"])["offset"] for row in added]
    assert offsets == [0, 6000, 12000]
    assert not bind_claim_receipts([claim], store.rows(), context)
    task = {"finding_id": "binding_ph_1", "target_field": "ph_1", "acceptance_checks": []}
    assert eligible_pharmacy_patch_task(task, record) == "evidence_handle"
    kind, prompt = pharmacy_patch_prompt(task, record, "synthetic", store.rows())
    assert len(prompt) < 25000


def test_withdrawn_claim_cannot_be_silently_deleted_from_review():
    disclosure = require_complete_withdrawal_disclosure(
        {"pharmacy_assessment": {"limitations": ""}}, "ph_17")
    assert disclosure["complete"] is False
    assert disclosure["reason"] == "withdrawal_disclosure_required"
    disclosure = require_complete_withdrawal_disclosure({
        "pharmacy_assessment": {"limitations": (
            "Withdraw ph_17: the prior source did not support the recommendation. "
            "The claim remains unsupported; re-evaluate only with direct evidence.")},
    }, "ph_17")
    assert disclosure["complete"] is True


def test_withdrawn_task_has_no_nonexistent_claim_review():
    from core.revision_review import review_submitted_revisions
    task = {
        "owner": "oncology-pharmacy-specialist", "finding_id": "binding_ph_17",
        "target_field": "ph_17", "status": "awaiting_clinical_review",
        "checked_output_id": "synthetic/oncology-pharmacy-specialist/2",
        "checked_revision": 2, "withdrawn_claim_ids": ["ph_17"],
        "required_action": "Read support or withdraw with disclosure",
        "acceptance_checks": [{"kind": "bound_claims", "claim_ids": ["ph_17"]}],
    }
    record = {"agent": "oncology-pharmacy-specialist", "output_id": task["checked_output_id"],
              "source_revision": 2, "status": "success", "extraction_method": "tool_calls",
              "output": {"pharmacy_assessment": {"limitations": ""}, "pharmacy_citations": []}}
    review = review_submitted_revisions(
        {"sa_outputs": [record], "sa_revision_tasks": {"x": task}},
        auditor_config={"model": None}, invoke=lambda *args, **kwargs: None)
    assert review["status"] == "incomplete"
    assert any("withdrawal_disclosure_required" in error for error in review["errors"])
    assert review["sa_revision_tasks"]["x"]["status"] == "awaiting_clinical_review"
