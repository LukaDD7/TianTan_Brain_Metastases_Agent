"""Stable pharmacy revisions cannot rewrite unrelated clinical objects."""
from copy import deepcopy
import json
from typing import get_args

import pytest

from core.stable_pharmacy_revision import (
    OncologyPharmacyRecoveryOutput,
    StablePharmacyRevisionOutput,
    apply_stable_pharmacy_revision,
    pharmacy_recovery_output_schema,
    project_full_pharmacy_revision,
    revision_scope,
    stable_pharmacy_revision_schema, stable_revision_prompt,
)
from core.schema_repair import SchemaRepairEnvelope
from schemas.pharmacy import PharmacyAssessment
from schemas.v6_expert_schemas import OncologyPharmacyOutput, pharmacy_output_draft_schema
from tests.unit.test_local_pharmacy_patch import fixture


def _normalized(record):
    return OncologyPharmacyOutput.model_validate(record["output"]).model_dump()


def test_bounded_revision_requires_a_valid_prior_output():
    import core.v9_orchestrator_graph as graph

    _, _, _, record = fixture()
    base = {
        "agent_name": graph.PHARMACY_AGENT,
        "run_contract_context": {
            "pharmacy_review_v1": True,
            "pharmacy_execution_mode": "stable_v1",
        },
        "is_revision": True,
    }
    assert graph._stable_pharmacy_bounded_revision({
        **base, "prior_output": record["output"],
    }) is True
    assert graph._stable_pharmacy_bounded_revision({
        **base, "prior_output": {"raw_text": "invalid", "_note": "schema recovery failed"},
    }) is False

    draft_record, _ = _hydratable_record()
    draft = deepcopy(draft_record["output"])
    for row in draft["pharmacy_assessment"]["evidence_obligations"]:
        for field in ("status", "canonical_drug", "expected_route", "jurisdiction",
                      "regimen_components", "required_sections", "receipt_ids"):
            row.pop(field, None)
    with pytest.raises(ValueError):
        OncologyPharmacyOutput.model_validate(draft)
    pharmacy_output_draft_schema().model_validate(draft)
    assert graph._stable_pharmacy_bounded_revision({
        **base, "prior_output": draft,
    }) is False
    assert graph._stable_pharmacy_bounded_revision({
        **base, "prior_output": draft, "revision_tasks": [_task("pharmacy_assessment")],
    }) is True
    broken = deepcopy(draft)
    broken["pharmacy_assessment"]["evidence_support_matrix"][0]["evidence_ids"] = ["ph_missing"]
    assert graph._stable_pharmacy_bounded_revision({
        **base, "prior_output": broken, "revision_tasks": [_task("pharmacy_assessment")],
    }) is False


def _patch(**values):
    return StablePharmacyRevisionOutput(
        revision_note=values.pop("revision_note", "Repair only the authorized task."),
        **values,
    ).model_dump(exclude_none=True)


def _legacy_patch(**values):
    return {
        "revision_note": values.pop("revision_note", "Repair only the authorized task."),
        **values,
    }


def _task(target):
    return {"finding_id": "wv_test", "target_field": target}


def test_claim_upsert_preserves_unmentioned_claims_and_all_clinical_fields():
    _, _, _, record = fixture()
    second = deepcopy(record["output"]["pharmacy_citations"][0])
    second["claim_id"] = "ph_2"
    second["claim"] = "A separate claim that must remain byte-identical"
    record["output"]["pharmacy_citations"].append(second)
    original = deepcopy(record["output"])
    before = _normalized(record)
    changed = deepcopy(record["output"]["pharmacy_citations"][0])
    changed["evidence_handle"] = "Eactual"
    changed["evidence_receipt_id"] = "er_actual"

    merged, metadata = apply_stable_pharmacy_revision(
        record, _patch(pharmacy_citations=[changed]), [_task("ph_1")])

    assert merged["pharmacy_citations"][0]["evidence_handle"] == "Eactual"
    assert merged["pharmacy_citations"][1] == before["pharmacy_citations"][1]
    assert merged["pharmacy_assessment"] == before["pharmacy_assessment"]
    assert metadata["changed_fields"] == ["pharmacy_citations"]
    assert record["output"] == original


def test_unauthorized_claim_identity_is_rejected_instead_of_merged():
    _, _, _, record = fixture()
    changed = deepcopy(record["output"]["pharmacy_citations"][0])
    changed["claim_id"] = "ph_unauthorized"
    with pytest.raises(ValueError, match="Unauthorized stable pharmacy revision identity"):
        apply_stable_pharmacy_revision(
            record, _patch(pharmacy_citations=[changed]), [_task("ph_1")])


def test_obligation_upsert_preserves_other_obligations_and_matrix_is_explicit():
    _, _, _, record = fixture()
    assessment = record["output"]["pharmacy_assessment"]
    assessment["evidence_obligations"] = [{
        "obligation_id": obligation_id,
        "option_ids": [],
        "drug_or_regimen": "synthetic",
        "purpose": "safety",
        "status": "not_attempted",
        "canonical_drug": "synthetic",
        "expected_route": None,
        "jurisdiction": None,
        "regimen_components": ["synthetic"],
        "required_sections": [],
        "receipt_ids": [],
        "explanation": "Original execution state",
    } for obligation_id in ("OB-1", "OB-2")]
    assessment["evidence_support_matrix"] = []
    changed = deepcopy(assessment["evidence_obligations"][0])
    changed["status"] = "attempted_failed"
    changed["explanation"] = "The real lookup failed"
    matrix = [{
        "clinical_question": "Synthetic question",
        "option_ids": [],
        "component_names": [],
        "evidence_ids": ["ph_1"],
        "support": "uncertain",
        "patient_applicability": "Unknown",
        "limitations_and_next_step": "Read the actual source",
    }]
    tasks = [_task("evidence_obligations.OB-1"), _task("evidence_support_matrix")]
    baseline = _normalized(record)["pharmacy_assessment"]

    merged, metadata = apply_stable_pharmacy_revision(
        record, _legacy_patch(evidence_obligations=[changed], evidence_support_matrix=matrix), tasks)

    obligations = merged["pharmacy_assessment"]["evidence_obligations"]
    assert obligations[0]["status"] == "attempted_failed"
    assert obligations[1] == baseline["evidence_obligations"][1]
    assert merged["pharmacy_assessment"]["evidence_support_matrix"] == matrix
    assert set(metadata["changed_fields"]) == {"evidence_obligations", "evidence_support_matrix"}


def _hydratable_record():
    from core.evidence_policy import validate_context

    _, _, _, record = fixture()
    options = [{
        "option_id": "o1",
        "action": "contingent",
        "title": "Synthetic option",
        "components": [{"drug_name": "synthetic", "route": "oral", "status": "current"}],
    }]
    assessment = record["output"]["pharmacy_assessment"]
    assessment["option_reviews"] = [{
        "source_option_id": "o1", "status": "reviewed",
        "assessment": "Synthetic review", "limitations": "None", "evidence_ids": [],
    }]
    assessment["evidence_support_matrix"] = [{
        "clinical_question": "Unsubmitted prior matrix",
        "option_ids": ["o1"],
        "component_names": ["prior mechanical component"],
        "evidence_ids": [],
        "support": "uncertain",
        "patient_applicability": "Prior text",
        "limitations_and_next_step": "Prior next step",
    }]
    assessment["evidence_obligations"] = [{
        "obligation_id": obligation_id,
        "option_ids": ["o1"],
        "drug_or_regimen": "synthetic",
        "purpose": "safety",
        "status": "not_attempted",
        "canonical_drug": "prior mechanical identity " + obligation_id,
        "expected_route": "intrathecal",
        "jurisdiction": "prior jurisdiction",
        "regimen_components": ["prior mechanical component " + obligation_id],
        "required_sections": ["prior mechanical section"],
        "receipt_ids": [],
        "explanation": "Prior clinical explanation " + obligation_id,
    } for obligation_id in ("OB-1", "OB-2")]
    upstream = [{
        "agent": "primary-oncology-specialist",
        "output_id": "synthetic/primary/0",
        "source_revision": 0,
        "status": "success",
        "extraction_method": "structured_response",
        "output": {"systemic_assessment": {"systemic_options": options}},
    }]
    hydration_context = {
        "upstream_outputs": upstream,
        "source_options": options,
        "receipts": [],
        "context": validate_context({
            "pharmacy_review_v1": True,
            "evidence_handoff_version": "1.0.0",
            "receipt_run_id": "synthetic",
        }),
        "pharmacy_scope": "synthetic/oncology-pharmacy-specialist",
    }
    return record, hydration_context


def test_r5_unhydrated_prior_preserves_claims_during_scoped_revision():
    record, hydration_context = _hydratable_record()
    assessment = record["output"]["pharmacy_assessment"]
    obligation_drafts = []
    for row in assessment["evidence_obligations"]:
        draft = {key: deepcopy(value) for key, value in row.items() if key in {
            "obligation_id", "option_ids", "drug_or_regimen", "purpose", "explanation",
        }}
        draft["explanation"] = "Corrected after deterministic hydration rejected the prior row."
        obligation_drafts.append(draft)
    assessment["evidence_obligations"] = deepcopy(obligation_drafts)
    for row in assessment["evidence_support_matrix"]:
        row.pop("component_names", None)
    original = deepcopy(record["output"])

    merged, metadata = apply_stable_pharmacy_revision(
        record, _patch(evidence_obligations=obligation_drafts),
        [_task("pharmacy_assessment")], hydration_context=hydration_context)

    assert merged["pharmacy_citations"] == pharmacy_output_draft_schema().model_validate(
        original).model_dump()["pharmacy_citations"]
    assert merged["pharmacy_assessment"]["option_reviews"] == (
        original["pharmacy_assessment"]["option_reviews"])
    assert merged["pharmacy_assessment"]["evidence_support_matrix"][0]["evidence_ids"] == (
        original["pharmacy_assessment"]["evidence_support_matrix"][0]["evidence_ids"])
    assert merged["pharmacy_assessment"]["evidence_support_matrix"][0]["component_names"] == [
        "synthetic"]
    assert [row["status"] for row in merged["pharmacy_assessment"]["evidence_obligations"]] == [
        "not_attempted", "not_attempted"]
    assert metadata["changed_fields"] == ["evidence_obligations"]
    assert record["output"] == original


@pytest.mark.parametrize("remaining", [[], ["OB-1"]])
def test_unhydrated_prior_cannot_delete_safety_obligations(remaining):
    record, hydration_context = _hydratable_record()
    drafts = []
    for row in record["output"]["pharmacy_assessment"]["evidence_obligations"]:
        drafts.append({key: deepcopy(value) for key, value in row.items() if key in {
            "obligation_id", "option_ids", "drug_or_regimen", "purpose", "explanation",
        }})
    record["output"]["pharmacy_assessment"]["evidence_obligations"] = deepcopy(drafts)
    submitted = [row for row in drafts if row["obligation_id"] in remaining]

    with pytest.raises(ValueError, match="evidence_obligation_withdrawal_requires_unmatched_source_component"):
        apply_stable_pharmacy_revision(
            record, _patch(evidence_obligations=submitted),
            [_task("pharmacy_assessment")], hydration_context=hydration_context)


def test_unhydrated_prior_allows_only_explicit_authorized_obligation_withdrawal():
    record, hydration_context = _hydratable_record()
    drafts = [{key: deepcopy(value) for key, value in row.items() if key in {
        "obligation_id", "option_ids", "drug_or_regimen", "purpose", "explanation",
    }} for row in record["output"]["pharmacy_assessment"]["evidence_obligations"]]
    drafts[1]["drug_or_regimen"] = "not_a_source_component"
    record["output"]["pharmacy_assessment"]["evidence_obligations"] = deepcopy(drafts)
    disclosure = (
        "Withdraw OB-2 because its prior obligation is unsupported by the current source option; "
        "remaining limitation: no obligation-specific evidence is asserted, next step is to reassess "
        "if a future source option explicitly adds that component.")

    task = _task("evidence_obligations")
    assert revision_scope([task], record["output"])["limitations"] == "*"
    merged, metadata = apply_stable_pharmacy_revision(
        record, _patch(evidence_obligations=[drafts[0]], limitations=disclosure),
        [task], hydration_context=hydration_context)

    assert [row["obligation_id"] for row in merged["pharmacy_assessment"][
        "evidence_obligations"]] == ["OB-1"]
    assert disclosure in merged["pharmacy_assessment"]["limitations"]
    assert set(metadata["changed_fields"]) == {"evidence_obligations", "limitations"}

    recovery = deepcopy(record["output"])
    recovery["pharmacy_assessment"]["evidence_obligations"] = [drafts[0]]
    recovery["pharmacy_assessment"]["limitations"] = disclosure
    projected = project_full_pharmacy_revision(
        recovery, record["output"], [task])
    assert projected["limitations"] == disclosure
    projected_merged, _ = apply_stable_pharmacy_revision(
        record, projected, [task], hydration_context=hydration_context)
    assert [row["obligation_id"] for row in projected_merged["pharmacy_assessment"][
        "evidence_obligations"]] == ["OB-1"]

    revised_record = {**record, "output": merged}
    with pytest.raises(ValueError, match="withdrawal_disclosure_must_remain_visible:OB-2"):
        apply_stable_pharmacy_revision(
            revised_record, _patch(limitations="No remaining limitations or next steps."),
            [task], hydration_context=hydration_context)

    minimal, _ = apply_stable_pharmacy_revision(
        record, _patch(evidence_obligations=[drafts[0]], limitations="Withdraw OB-2."),
        [_task("pharmacy_assessment")], hydration_context=hydration_context)
    assert [row["obligation_id"] for row in minimal["pharmacy_assessment"][
        "evidence_obligations"]] == ["OB-1"]

    from core.local_pharmacy_patch import require_complete_withdrawal_disclosure
    clinically_relevant = deepcopy(record["output"])
    clinically_relevant["pharmacy_assessment"]["limitations"] = (
        "Withdraw ph_1 because the cited source is unrelated to this patient and provides "
        "no support; remaining limitation: no patient-specific direct evidence; "
        "next step: seek patient-specific evidence.")
    assert require_complete_withdrawal_disclosure(clinically_relevant, "ph_1")["complete"] is True

    narrow_record, narrow_context = _hydratable_record()
    narrow_draft = {key: deepcopy(value) for key, value in narrow_record["output"][
        "pharmacy_assessment"]["evidence_obligations"][0].items() if key in {
            "obligation_id", "option_ids", "drug_or_regimen", "purpose", "explanation",
        }}
    narrow, _ = apply_stable_pharmacy_revision(
        narrow_record, _patch(evidence_obligations=[narrow_draft]),
        [_task("evidence_obligations.OB-1")], hydration_context=narrow_context)
    assert [row["obligation_id"] for row in narrow["pharmacy_assessment"][
        "evidence_obligations"]] == ["OB-1", "OB-2"]


def test_legacy_withdrawal_disclosure_does_not_block_narrow_revision():
    record, _ = _hydratable_record()
    assessment = record["output"]["pharmacy_assessment"]
    assessment["evidence_obligations"] = [deepcopy(assessment["evidence_obligations"][0])]
    assessment["limitations"] = "Withdraw OB-2 because unsupported; reassess with direct evidence."
    changed_fact = deepcopy(assessment["fact_checks"][0])
    changed_fact["assessment"] = "Update only the authorized patient fact."

    merged, metadata = apply_stable_pharmacy_revision(
        record, _patch(fact_checks=[changed_fact]),
        [_task("fact_checks." + changed_fact["parameter"])])

    assert metadata["changed_fields"] == ["fact_checks"]
    assert merged["pharmacy_assessment"]["limitations"] == assessment["limitations"]


def test_full_prior_cannot_delete_source_matched_obligations():
    record, hydration_context = _hydratable_record()
    with pytest.raises(ValueError, match="evidence_obligation_withdrawal_requires_unmatched_source_component"):
        apply_stable_pharmacy_revision(
            record, _patch(evidence_obligations=[]),
            [_task("pharmacy_assessment")], hydration_context=hydration_context)


@pytest.mark.parametrize("obligation_id,error", [
    ("", "invalid_pharmacy_obligation_id:prior"),
    ("   ", "invalid_pharmacy_obligation_id:prior"),
    ("OB-1", "duplicate_pharmacy_obligation_id:prior:OB-1"),
])
def test_withdrawal_validation_rejects_invalid_prior_obligation_identities(
        obligation_id, error):
    from core.pharmacy_output_hydration import validate_obligation_withdrawals

    record, hydration_context = _hydratable_record()
    record["output"]["pharmacy_assessment"]["evidence_obligations"][1][
        "obligation_id"] = obligation_id
    candidate = deepcopy(record["output"])
    candidate["pharmacy_assessment"]["evidence_obligations"] = [
        deepcopy(record["output"]["pharmacy_assessment"]["evidence_obligations"][0])]
    with pytest.raises(ValueError, match=error):
        validate_obligation_withdrawals(
            record["output"], candidate, authorized=True,
            upstream_outputs=hydration_context["upstream_outputs"],
            source_options=hydration_context["source_options"])


@pytest.mark.parametrize("draft_prior", [False, True])
@pytest.mark.parametrize("obligation_id", ["", "   ", "OB-1"])
def test_stable_revision_rejects_invalid_prior_obligation_identities(
        draft_prior, obligation_id):
    record, hydration_context = _hydratable_record()
    obligations = record["output"]["pharmacy_assessment"]["evidence_obligations"]
    obligations[1]["obligation_id"] = obligation_id
    if draft_prior:
        for row in obligations:
            for field in ("status", "canonical_drug", "expected_route", "jurisdiction",
                          "regimen_components", "required_sections", "receipt_ids"):
                row.pop(field, None)
    with pytest.raises(ValueError, match="obligation_id|Duplicate pharmacy evidence obligation"):
        apply_stable_pharmacy_revision(
            record, _patch(evidence_obligations=[deepcopy(obligations[0])]),
            [_task("pharmacy_assessment")], hydration_context=hydration_context)


def test_unhydrated_prior_cannot_skip_obligation_repair():
    record, hydration_context = _hydratable_record()
    for row in record["output"]["pharmacy_assessment"]["evidence_obligations"]:
        for field in ("status", "canonical_drug", "expected_route", "jurisdiction",
                      "regimen_components", "required_sections", "receipt_ids"):
            row.pop(field, None)
    changed_fact = deepcopy(record["output"]["pharmacy_assessment"]["fact_checks"][0])
    changed_fact["assessment"] = "Unrelated updates cannot admit a partially hydrated prior."
    import core.v9_orchestrator_graph as graph
    worker = {
        "agent_name": graph.PHARMACY_AGENT,
        "run_contract_context": {
            "pharmacy_review_v1": True, "pharmacy_execution_mode": "stable_v1",
        },
        "is_revision": True,
        "prior_output": record["output"],
        "revision_tasks": [_task("fact_checks." + changed_fact["parameter"])],
    }
    assert graph._stable_pharmacy_bounded_revision(worker) is False

    with pytest.raises(ValueError, match="Draft pharmacy prior requires authorized evidence_obligations"):
        apply_stable_pharmacy_revision(
            record, _patch(fact_checks=[changed_fact]),
            [_task("fact_checks." + changed_fact["parameter"])],
            hydration_context=hydration_context)


def test_sparse_obligation_hydration_preserves_unsubmitted_prior_rows():
    record, hydration_context = _hydratable_record()
    before = deepcopy(record["output"])
    draft = {
        "obligation_id": "OB-1",
        "option_ids": ["o1"],
        "drug_or_regimen": "synthetic",
        "purpose": "safety",
        "explanation": "Updated clinical explanation",
    }
    merged, metadata = apply_stable_pharmacy_revision(
        record, _patch(evidence_obligations=[draft]),
        [_task("evidence_obligations.OB-1")], hydration_context=hydration_context)

    assessment = merged["pharmacy_assessment"]
    updated = next(row for row in assessment["evidence_obligations"]
                   if row["obligation_id"] == "OB-1")
    assert updated["status"] == "not_attempted"
    assert updated["canonical_drug"] == "synthetic"
    assert updated["expected_route"] == "oral"
    assert updated["regimen_components"] == ["synthetic"]
    assert updated["required_sections"] == []
    assert updated["receipt_ids"] == []
    assert updated["explanation"] == "Updated clinical explanation"
    assert next(row for row in assessment["evidence_obligations"]
                if row["obligation_id"] == "OB-2") == (
                    before["pharmacy_assessment"]["evidence_obligations"][1])
    assert assessment["evidence_support_matrix"] == before["pharmacy_assessment"][
        "evidence_support_matrix"]
    assert record["output"] == before
    assert metadata["changed_fields"] == ["evidence_obligations"]


def test_whole_list_revision_rejects_new_unattempted_obligation():
    record, hydration_context = _hydratable_record()
    drafts = [{
        "obligation_id": "OB-1", "option_ids": ["o1"],
        "drug_or_regimen": "synthetic", "purpose": "safety",
        "explanation": "Update the existing task.",
    }, {
        "obligation_id": "OB-NEW", "option_ids": ["o1"],
        "drug_or_regimen": "synthetic", "purpose": "monitoring",
        "explanation": "Do not create a new task merely to explain a gap.",
    }, {
        "obligation_id": "OB-2", "option_ids": ["o1"],
        "drug_or_regimen": "synthetic", "purpose": "safety",
        "explanation": "Retain the unrelated existing obligation.",
    }]
    with pytest.raises(
            ValueError, match="revision_introduces_unexecuted_obligations:OB-NEW"):
        apply_stable_pharmacy_revision(
            record, _patch(evidence_obligations=drafts),
            [_task("evidence_obligations")], hydration_context=hydration_context)


def test_revision_cannot_redefine_existing_id_as_a_new_unattempted_task():
    record, hydration_context = _hydratable_record()
    draft = {
        "obligation_id": "OB-1", "option_ids": ["o1"],
        "drug_or_regimen": "synthetic", "purpose": "interaction",
        "explanation": "The same ID now names a different clinical evidence question.",
    }
    unchanged = {
        "obligation_id": "OB-2", "option_ids": ["o1"],
        "drug_or_regimen": "synthetic", "purpose": "safety",
        "explanation": "Retain the unrelated existing obligation.",
    }
    with pytest.raises(
            ValueError, match="revision_introduces_unexecuted_obligations:OB-1"):
        apply_stable_pharmacy_revision(
            record, _patch(evidence_obligations=[draft, unchanged]),
            [_task("evidence_obligations")], hydration_context=hydration_context)


@pytest.mark.parametrize("execution_status", ["attempted_failed", "partial_content"])
def test_revision_does_not_reject_new_obligation_with_real_execution(
        execution_status):
    from core.evidence_receipts import ReceiptStore

    record, hydration_context = _hydratable_record()
    context = hydration_context["context"]
    store = ReceiptStore(context, hydration_context["pharmacy_scope"])
    failed = execution_status == "attempted_failed"
    store.record("pharmacy_label_lookup", {
        "drug_name": "synthetic", "expected_route": "oral",
        "required_sections": "warnings_precautions",
    }, {
        "status": "error" if failed else "success",
        "retrieval_status": "error" if failed else "content_available",
        "identity": {"canonical_name": "synthetic", "route": "oral"},
        "safety_sections": {} if failed else {"warnings_precautions": "unread body"},
    })
    hydration_context["receipts"] = store.rows()
    draft = {
        "obligation_id": "OB-NEW", "option_ids": ["o1"],
        "drug_or_regimen": "synthetic", "purpose": "safety",
        "explanation": "Execution owns the disclosed failed or partial state.",
    }
    retained = [{
        "obligation_id": obligation_id, "option_ids": ["o1"],
        "drug_or_regimen": "synthetic", "purpose": "safety",
        "explanation": "Retain the unrelated existing obligation.",
    } for obligation_id in ("OB-1", "OB-2")]
    merged, _ = apply_stable_pharmacy_revision(
        record, _patch(evidence_obligations=[draft, *retained]),
        [_task("evidence_obligations")], hydration_context=hydration_context)
    assert merged["pharmacy_assessment"]["evidence_obligations"][0]["status"] == (
        execution_status)


def test_recovery_projection_uses_same_sparse_matrix_hydration_and_preserves_prior():
    record, hydration_context = _hydratable_record()
    before = deepcopy(record["output"])
    draft = {
        "clinical_question": "Updated clinical matrix question",
        "option_ids": ["o1"],
        "evidence_ids": [],
        "support": "uncertain",
        "patient_applicability": "Updated applicability",
        "limitations_and_next_step": "Updated next step",
    }
    complete = deepcopy(record["output"])
    complete["pharmacy_assessment"]["evidence_support_matrix"] = [draft]
    recovery = OncologyPharmacyRecoveryOutput.model_validate(complete).model_dump()
    task = _task("evidence_support_matrix")
    patch = project_full_pharmacy_revision(recovery, record["output"], [task])
    assert "component_names" not in patch["evidence_support_matrix"][0]
    merged, metadata = apply_stable_pharmacy_revision(
        record, patch, [task], hydration_context=hydration_context)

    assessment = merged["pharmacy_assessment"]
    assert assessment["evidence_support_matrix"][0]["component_names"] == ["synthetic"]
    assert assessment["evidence_obligations"] == before["pharmacy_assessment"][
        "evidence_obligations"]
    assert record["output"] == before
    assert metadata["changed_fields"] == ["evidence_support_matrix"]


@pytest.mark.parametrize("handoff", [True, False])
@pytest.mark.parametrize("matrix", [
    [],
    [{
        "clinical_question": "Cross-cutting question without option coverage",
        "option_ids": [], "evidence_ids": [], "support": "uncertain",
        "patient_applicability": "Synthetic", "limitations_and_next_step": "Read evidence",
    }],
])
def test_stable_matrix_patch_cannot_submit_incomplete_coverage(
        matrix, handoff):
    from core.evidence_policy import validate_context

    record, hydration_context = _hydratable_record()
    if not handoff:
        hydration_context["context"] = validate_context({
            key: value for key, value in hydration_context["context"].items()
            if key != "evidence_handoff_version"
        })
    with pytest.raises(ValueError, match="evidence_support_matrix_missing_options:o1"):
        apply_stable_pharmacy_revision(
            record, _patch(evidence_support_matrix=matrix),
            [_task("evidence_support_matrix")], hydration_context=hydration_context)


def test_sparse_hydration_validates_against_claims_added_in_the_same_patch():
    record, hydration_context = _hydratable_record()
    claim = deepcopy(record["output"]["pharmacy_citations"][0])
    claim["claim_id"] = "ph_new"
    row = {
        "clinical_question": "Matrix supported by a same-patch claim",
        "option_ids": ["o1"],
        "evidence_ids": ["ph_new"],
        "support": "direct",
        "patient_applicability": "Synthetic",
        "limitations_and_next_step": "Synthetic",
    }
    merged, _ = apply_stable_pharmacy_revision(
        record, _patch(pharmacy_citations=[claim], evidence_support_matrix=[row]),
        [_task("evidence_support_matrix")], hydration_context=hydration_context)
    assert merged["pharmacy_assessment"]["evidence_support_matrix"][0]["evidence_ids"] == [
        "ph_new"]
    assert merged["pharmacy_assessment"]["evidence_support_matrix"][0]["component_names"] == [
        "synthetic"]
    assert {row["claim_id"] for row in merged["pharmacy_citations"]} == {"ph_1", "ph_new"}


def test_stable_revision_does_not_fulfil_explicitly_partial_parent_after_raw_read():
    from core.evidence_policy import evidence_context
    from core.evidence_receipts import ReceiptStore, fetch_evidence_receipt
    from skills.evidence_reliability.scripts.handoff import receipt_handle
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import source_context

    record, hydration_context = _hydratable_record()
    options = deepcopy(hydration_context["source_options"])
    options[0].update(action="hold", components=[{
        "drug_name": "暂缓系统治疗（o1）", "component_kind": "non_drug_placeholder",
        "route": None, "status": "held",
    }])
    hydration_context["source_options"] = options
    hydration_context["upstream_outputs"][0]["output"]["systemic_assessment"]["systemic_options"] = options
    context_digest = source_context(hydration_context["upstream_outputs"], "")["source_context_sha256"]
    record["review_context_sha256"] = context_digest
    assessment = record["output"]["pharmacy_assessment"]
    assessment["source_context_sha256"] = context_digest
    assessment["evidence_support_matrix"] = []
    context = hydration_context["context"]
    store = ReceiptStore(context, hydration_context["pharmacy_scope"])
    context["_receipt_store"] = store
    parent = store.record("search_evidence", {"query": "monitoring thresholds"}, {
        "status": "success", "retrieval_status": "partial_content",
        "hits": [{"text": "explicitly partial parent result"}],
    })
    with evidence_context(context):
        read = json.loads(fetch_evidence_receipt(receipt_handle(parent), max_chars=12000))
    assert read["status"] == "success" and read["continuation_offset"] is None
    hydration_context["receipts"] = store.rows()
    draft = {
        "obligation_id": "OB-1", "option_ids": ["o1"],
        "drug_or_regimen": "non_drug_hold_monitoring", "purpose": "monitoring",
        "explanation": "An explicitly partial parent cannot be fulfilled by reading its preview.",
    }
    merged, _ = apply_stable_pharmacy_revision(
        record, _patch(evidence_obligations=[draft]),
        [_task("evidence_obligations.OB-1")], hydration_context=hydration_context)
    obligation = next(row for row in merged["pharmacy_assessment"]["evidence_obligations"]
                      if row["obligation_id"] == "OB-1")
    assert obligation["status"] == "partial_content"


@pytest.mark.parametrize("field", ["evidence_support_matrix", "evidence_obligations"])
def test_sparse_draft_without_hydration_context_fails_explicitly(field):
    record, _ = _hydratable_record()
    if field == "evidence_support_matrix":
        row = {
            "clinical_question": "Draft without execution fields",
            "option_ids": ["o1"], "evidence_ids": [], "support": "uncertain",
            "patient_applicability": "Synthetic", "limitations_and_next_step": "Read evidence",
        }
        target = field
    else:
        row = {
            "obligation_id": "OB-1", "option_ids": ["o1"],
            "drug_or_regimen": "synthetic", "purpose": "safety",
            "explanation": "Draft without execution fields",
        }
        target = field + ".OB-1"
    with pytest.raises(ValueError, match="requires hydration_context.*" + field):
        apply_stable_pharmacy_revision(
            record, _legacy_patch(**{field: [row]}), [_task(target)])


def test_fact_upsert_does_not_rewrite_other_fact_checks():
    _, _, _, record = fixture()
    before = _normalized(record)["pharmacy_assessment"]["fact_checks"]
    changed = next(row for row in deepcopy(before) if row["parameter"] == "prior_toxicity")
    changed["assessment"] = "No prior toxicity is recorded in the synthetic source."

    merged, _ = apply_stable_pharmacy_revision(
        record, _patch(fact_checks=[changed]), [_task("fact_checks.prior_toxicity")])

    facts = merged["pharmacy_assessment"]["fact_checks"]
    assert next(row for row in facts if row["parameter"] == "prior_toxicity")["assessment"] == changed["assessment"]
    assert next(row for row in facts if row["parameter"] == "current_medications") == next(
        row for row in before if row["parameter"] == "current_medications")


def test_new_claim_must_be_linked_from_the_authorized_revision():
    _, _, _, record = fixture()
    new_claim = deepcopy(record["output"]["pharmacy_citations"][0])
    new_claim["claim_id"] = "ph_new"
    matrix = [{
        "clinical_question": "Synthetic question",
        "option_ids": [],
        "component_names": [],
        "evidence_ids": ["ph_new"],
        "support": "direct",
        "patient_applicability": "Applicable",
        "limitations_and_next_step": "None",
    }]
    merged, _ = apply_stable_pharmacy_revision(
        record, _legacy_patch(pharmacy_citations=[new_claim], evidence_support_matrix=matrix),
        [_task("evidence_support_matrix")])
    assert len(merged["pharmacy_citations"]) == 2
    assert merged["pharmacy_citations"][0]["claim_id"] == "ph_1"

    with pytest.raises(ValueError, match="must be linked"):
        apply_stable_pharmacy_revision(
            record, _patch(pharmacy_citations=[new_claim], evidence_support_matrix=[]),
            [_task("evidence_support_matrix")])


def test_scope_and_prompt_expose_only_authorized_identities():
    tasks = [
        _task("ph_carbo_label"),
        _task("pharmacy_assessment.evidence_obligations.OB-OSI-LABEL"),
        _task("fact_checks.prior_toxicity"),
        _task("pharmacy_assessment.evidence_support_matrix"),
    ]
    scope = revision_scope(tasks)
    assert scope["pharmacy_citations"] == {"ph_carbo_label", "<new_claim_id>"}
    assert scope["evidence_obligations"] == {"OB-OSI-LABEL"}
    assert scope["fact_checks"] == {"prior_toxicity"}
    assert scope["evidence_support_matrix"] == "*"
    prompt = stable_revision_prompt(tasks)
    assert "StablePharmacyRevisionOutput" in prompt
    assert "ph_carbo_label" in prompt
    assert "OB-OSI-LABEL" in prompt
    assert "Python derives component names, execution status" in prompt
    assert "actual execution receipts" in prompt
    assert "do not copy or invent those mechanical fields" in prompt
    assert "copy the exact evidence_handle" not in prompt


def test_recovery_schema_requires_exactly_the_task_authorized_assessment_fields():
    _, _, _, record = fixture()
    tasks = [_task("eligibility_and_safety.ec_08"),
             _task("evidence_obligations.ob_pemetrexed_impl")]
    schema = pharmacy_recovery_output_schema(tasks, record["output"])
    assessment_schema = schema.model_fields["pharmacy_assessment"].annotation
    assert set(assessment_schema.model_json_schema()["required"]) == {
        "eligibility_and_safety", "evidence_obligations",
    }
    assert "fact_checks" not in assessment_schema.model_json_schema().get("required", [])
    with pytest.raises(ValueError, match="eligibility_and_safety"):
        schema.model_validate({"pharmacy_assessment": {"evidence_obligations": []}})


def test_stable_schema_requires_authorized_fields_and_rejects_note_only():
    _, _, _, record = fixture()
    task = _task("fact_checks.prior_toxicity")
    schema = stable_pharmacy_revision_schema([task], record["output"])
    assert schema.__name__ == StablePharmacyRevisionOutput.__name__
    assert schema.model_fields["fact_checks"].is_required()
    assert schema.model_fields["pharmacy_citations"].is_required()
    assert not schema.model_fields["limitations"].is_required()
    with pytest.raises(ValueError, match="fact_checks"):
        schema.model_validate({
            "revision_note": "Narrate the repair without submitting the authorized fact.",
            "withdraw_claim_ids": [],
        })
    with pytest.raises(ValueError, match="fact_checks"):
        schema.model_validate({
            "revision_note": "Required keys are present but null.",
            "fact_checks": None,
            "pharmacy_citations": [],
            "withdraw_claim_ids": [],
        })


def test_agent_facing_pharmacy_draft_preserves_final_contract_and_validators():
    _, _, _, record = fixture()
    payload = deepcopy(record["output"])
    payload["pharmacy_assessment"]["evidence_support_matrix"] = [{
        "clinical_question": "Draft only",
        "option_ids": [],
        "evidence_ids": ["ph_1"],
        "support": "uncertain",
        "patient_applicability": "Synthetic",
        "limitations_and_next_step": "Read evidence",
    }]
    schema = pharmacy_output_draft_schema()
    assert schema.__name__ == "OncologyPharmacyOutput"
    assert schema is not OncologyPharmacyOutput
    assert OncologyPharmacyOutput.model_fields["pharmacy_assessment"].annotation is PharmacyAssessment
    assessment_schema = schema.model_fields["pharmacy_assessment"].annotation
    matrix_schema = get_args(assessment_schema.model_fields[
        "evidence_support_matrix"].annotation)[0]
    obligation_schema = get_args(assessment_schema.model_fields[
        "evidence_obligations"].annotation)[0]
    assert "component_names" not in matrix_schema.model_fields
    assert set(obligation_schema.model_fields) == {
        "obligation_id", "option_ids", "drug_or_regimen", "purpose", "explanation",
    }
    validated = schema.model_validate(payload).model_dump()
    assert "component_names" not in validated["pharmacy_assessment"]["evidence_support_matrix"][0]
    payload["pharmacy_assessment"]["fact_checks"] = []
    with pytest.raises(ValueError, match="fact_checks must cover"):
        schema.model_validate(payload)


def test_stable_and_recovery_schemas_hide_and_ignore_checkpoint_derived_fields():
    old_checkpoint_patch = {
        "revision_note": "Repair the clinical draft only.",
        "legacy_checkpoint_extension": "ignored",
        "evidence_support_matrix": [{
            "clinical_question": "Draft only",
            "option_ids": [],
            "component_names": ["stale component"],
            "evidence_ids": [],
            "support": "uncertain",
            "patient_applicability": "Synthetic",
            "limitations_and_next_step": "Read evidence",
        }],
        "evidence_obligations": [{
            "obligation_id": "OB-1",
            "option_ids": [],
            "drug_or_regimen": "synthetic",
            "purpose": "safety",
            "status": "fulfilled",
            "canonical_drug": "stale identity",
            "expected_route": "IV",
            "jurisdiction": "US",
            "regimen_components": ["stale component"],
            "required_sections": ["stale section"],
            "receipt_ids": ["stale receipt"],
            "explanation": "Preserve clinical explanation",
        }],
    }
    dumped = StablePharmacyRevisionOutput.model_validate(old_checkpoint_patch).model_dump()
    assert StablePharmacyRevisionOutput.__name__ == "StablePharmacyRevisionOutput"
    assert StablePharmacyRevisionOutput.model_config["extra"] == "ignore"
    assert "legacy_checkpoint_extension" not in dumped
    assert "component_names" not in dumped["evidence_support_matrix"][0]
    assert set(dumped["evidence_obligations"][0]) == {
        "obligation_id", "option_ids", "drug_or_regimen", "purpose", "explanation",
    }
    schema_text = json.dumps(StablePharmacyRevisionOutput.model_json_schema())
    for derived_field in ("component_names", "canonical_drug", "regimen_components",
                          "required_sections", "receipt_ids"):
        assert derived_field not in schema_text

    _, _, _, record = fixture()
    recovery = pharmacy_recovery_output_schema(
        [_task("evidence_support_matrix"), _task("evidence_obligations")], record["output"])
    assert recovery.__name__ == "OncologyPharmacyRecoveryOutput"
    assessment_schema = recovery.model_fields["pharmacy_assessment"].annotation
    for field in ("evidence_support_matrix", "evidence_obligations"):
        list_annotation = get_args(assessment_schema.model_fields[field].annotation)[0]
        row_schema = get_args(list_annotation)[0]
        assert row_schema in {
            get_args(get_args(StablePharmacyRevisionOutput.model_fields[
                "evidence_support_matrix"].annotation)[0])[0],
            get_args(get_args(StablePharmacyRevisionOutput.model_fields[
                "evidence_obligations"].annotation)[0])[0],
        }


def test_unlinked_safety_rule_authorizes_only_the_disclosed_fallback_fields():
    _, _, _, record = fixture()
    task = {
        "finding_id": "wv_unlinked_rule",
        "target_field": "eligibility_and_safety.ES-1",
        "required_action": ("链接实际claim；查不到时将来源限制移入fact_checks/findings/limitations，"
                            "不在其他安全字段保留无来源规则。"),
    }
    scope = revision_scope([task], record["output"])
    expected_parameters = {
        row["parameter"] for row in record["output"]["pharmacy_assessment"]["fact_checks"]
    }
    assert scope["fact_checks"] == expected_parameters
    assert scope["findings"] == "*"
    assert scope["limitations"] == "*"
    assert "option_reviews" not in scope
    assert "evidence_obligations" not in scope
    whole_scope = _task("source_context_sha256")
    assert revision_scope([whole_scope, task], record["output"])["fact_checks"] == "*"
    assert revision_scope([task, whole_scope], record["output"])["fact_checks"] == "*"

    changed_fact = deepcopy(record["output"]["pharmacy_assessment"]["fact_checks"][0])
    changed_fact["assessment"] = "The executed sources do not support the prior safety threshold."
    findings = deepcopy(record["output"]["pharmacy_assessment"]["findings"])
    findings.append({
        "finding_id": "ph_fallback_1", "kind": "missing_evidence",
        "owner": "oncology-pharmacy-specialist", "location": "eligibility_and_safety.ES-1",
        "description": "The prior safety rule has no supporting claim.",
        "repair_instruction": "Use only a directly supported rule after new evidence is read.",
        "option_ids": [], "evidence_ids": [],
    })
    merged, metadata = apply_stable_pharmacy_revision(record, _patch(
        fact_checks=[changed_fact], findings=findings,
        limitations="The unsupported safety threshold is withdrawn pending direct evidence."), [task])
    assert merged["pharmacy_assessment"]["fact_checks"][0]["assessment"] == changed_fact["assessment"]
    assert merged["pharmacy_assessment"]["findings"][-1]["finding_id"] == "ph_fallback_1"
    assert set(metadata["changed_fields"]) == {"fact_checks", "findings", "limitations"}

    without_fallback = _task("eligibility_and_safety.ES-1")
    assert "limitations" not in revision_scope([without_fallback], record["output"])
    with pytest.raises(ValueError, match="Unauthorized stable pharmacy revision field"):
        apply_stable_pharmacy_revision(
            record, _patch(limitations="Not authorized by this task"), [without_fallback])


def test_full_output_recovery_projects_only_task_authorized_changes():
    _, _, _, record = fixture()
    complete = deepcopy(record["output"])
    facts = complete["pharmacy_assessment"]["fact_checks"]
    changed = next(row for row in facts if row["parameter"] == "prior_toxicity")
    unchanged = next(row for row in facts if row["parameter"] == "current_medications")
    original_assessment = unchanged["assessment"]
    changed["assessment"] = "Updated only the authorized toxicity review."
    unchanged["assessment"] = "This unauthorized rewrite must not enter the patch."
    complete["pharmacy_assessment"]["limitations"] = "Unauthorized limitations rewrite."

    patch = project_full_pharmacy_revision(
        complete, record["output"], [_task("fact_checks.prior_toxicity")])
    assert [row["parameter"] for row in patch["fact_checks"]] == ["prior_toxicity"]
    assert "limitations" not in patch
    assert "pharmacy_citations" not in patch
    merged, metadata = apply_stable_pharmacy_revision(
        record, patch, [_task("fact_checks.prior_toxicity")])
    merged_facts = merged["pharmacy_assessment"]["fact_checks"]
    assert next(row for row in merged_facts if row["parameter"] == "prior_toxicity")["assessment"] == (
        "Updated only the authorized toxicity review.")
    assert next(row for row in merged_facts if row["parameter"] == "current_medications")["assessment"] == (
        original_assessment)
    assert metadata["changed_fields"] == ["fact_checks"]


def test_full_output_recovery_defers_bundle_links_until_authorized_projection():
    _, _, _, record = fixture()
    complete = deepcopy(record["output"])
    complete["pharmacy_assessment"]["evidence_support_matrix"] = [{
        "clinical_question": "Unauthorized bundle edit must be projected out.",
        "option_ids": [], "component_names": [], "evidence_ids": ["ph_1", "MOL-SAFE-01"],
        "support": "partial", "patient_applicability": "Synthetic recovery fixture.",
        "limitations_and_next_step": "The recovery projection must discard this row.",
    }]
    changed = next(row for row in complete["pharmacy_assessment"]["fact_checks"]
                   if row["parameter"] == "prior_toxicity")
    changed["assessment"] = "Updated only the authorized toxicity review."
    with pytest.raises(ValueError, match="Unknown evidence claim_id in systemic bundle"):
        OncologyPharmacyOutput.model_validate(complete)
    validated = OncologyPharmacyRecoveryOutput.model_validate(complete)

    task = _task("fact_checks.prior_toxicity")
    patch = project_full_pharmacy_revision(validated.model_dump(), record["output"], [task])
    merged, metadata = apply_stable_pharmacy_revision(record, patch, [task])
    assert metadata["changed_fields"] == ["fact_checks"]
    assert all("MOL-SAFE-01" not in row["evidence_ids"]
               for row in merged["pharmacy_assessment"]["evidence_support_matrix"])


def test_full_output_recovery_accepts_partial_assessment_before_projection():
    _, _, _, record = fixture()
    changed = deepcopy(next(row for row in record["output"]["pharmacy_assessment"]["fact_checks"]
                            if row["parameter"] == "prior_toxicity"))
    changed["assessment"] = "Updated from the r8-style partial recovery assessment."
    complete = {
        "reasoning": "Submit only the task-authorized clinical field.",
        "pharmacy_assessment": {"fact_checks": [changed]},
        "pharmacy_citations": [],
    }
    with pytest.raises(ValueError):
        OncologyPharmacyOutput.model_validate(complete)
    validated = OncologyPharmacyRecoveryOutput.model_validate(complete).model_dump()

    task = _task("fact_checks.prior_toxicity")
    patch = project_full_pharmacy_revision(validated, record["output"], [task])
    merged, metadata = apply_stable_pharmacy_revision(record, patch, [task])
    assert metadata["changed_fields"] == ["fact_checks"]
    assert next(row for row in merged["pharmacy_assessment"]["fact_checks"]
                if row["parameter"] == "prior_toxicity")["assessment"] == changed["assessment"]


def test_stable_revision_rejects_empty_and_identical_clinical_submissions():
    _, _, _, record = fixture()
    task = _task("fact_checks.prior_toxicity")
    with pytest.raises(ValueError, match="no authorized clinical changes"):
        apply_stable_pharmacy_revision(record, _patch(fact_checks=[]), [task])

    unchanged = deepcopy(record["output"])
    patch = project_full_pharmacy_revision(unchanged, record["output"], [task])
    with pytest.raises(ValueError, match="no authorized clinical changes"):
        apply_stable_pharmacy_revision(record, patch, [task])


def test_duplicate_citation_rows_cannot_hide_a_final_no_op():
    _, _, _, record = fixture()
    original = deepcopy(record["output"]["pharmacy_citations"][0])
    modified = deepcopy(original)
    modified["claim"] = "Transient wording that is restored by the second row."
    complete = deepcopy(record["output"])
    complete["pharmacy_citations"] = [modified, original]
    validated = OncologyPharmacyRecoveryOutput.model_validate(complete).model_dump()
    task = _task("ph_1")
    patch = project_full_pharmacy_revision(validated, record["output"], [task])
    assert len(patch["pharmacy_citations"]) == 2
    with pytest.raises(ValueError, match="no authorized clinical changes"):
        apply_stable_pharmacy_revision(record, patch, [task])


def test_note_only_patch_requires_clinical_completion_but_withdrawal_does_not():
    from core.schema_repair import clinical_completion_required

    note_only = {
        "revision_note": "Narrate the attempted repair without changing a clinical field",
        "withdraw_claim_ids": [],
        "withdrawal_disclosure": None,
    }
    reason = clinical_completion_required(note_only, StablePharmacyRevisionOutput)
    assert reason is not None
    assert "clinical completion" in reason
    assert clinical_completion_required({
        **note_only,
        "withdraw_claim_ids": ["ph_1"],
        "withdrawal_disclosure": "Withdraw ph_1 because unsupported; reassess with direct evidence.",
    }, StablePharmacyRevisionOutput) is None
    assert clinical_completion_required({
        **note_only, "limitations": "The executed evidence remains insufficient.",
    }, StablePharmacyRevisionOutput) is None


def test_empty_or_unauthorized_revision_fails_closed():
    _, _, _, record = fixture()
    with pytest.raises(ValueError, match="requires a clinical field update or claim withdrawal"):
        StablePharmacyRevisionOutput(
            revision_note="Narrate attempted_failed repairs without submitting their fields",
            withdraw_claim_ids=[],
        )
    with pytest.raises(ValueError, match="no authorized clinical changes"):
        apply_stable_pharmacy_revision(
            record, {"revision_note": "note only"}, [_task("ph_1")])
    with pytest.raises(ValueError, match="Unauthorized stable pharmacy revision field"):
        apply_stable_pharmacy_revision(
            record, _patch(limitations="rewrite"), [_task("ph_1")])


def test_source_context_scope_requires_clinical_review_not_a_hash_only_patch():
    _, _, _, record = fixture()
    scope = revision_scope([_task("source_context_sha256")])
    assert scope["option_reviews"] == "*"
    assert scope["evidence_support_matrix"] == "*"
    with pytest.raises(ValueError, match="no authorized clinical changes"):
        apply_stable_pharmacy_revision(
            record, {"revision_note": "hash only"}, [_task("source_context_sha256")])


def test_whole_option_list_scope_can_remove_stale_members_but_id_scope_preserves():
    _, _, _, record = fixture()
    assessment = record["output"]["pharmacy_assessment"]
    first = {
        "source_option_id": "current_option", "status": "reviewed",
        "assessment": "Original review", "limitations": "None", "evidence_ids": [],
    }
    assessment["option_reviews"] = [deepcopy(first)]
    stale = deepcopy(first)
    stale["source_option_id"] = "stale_option"
    stale["assessment"] = "This source option was removed upstream."
    assessment["option_reviews"].append(stale)
    option_id = first["source_option_id"]
    first["assessment"] = "Reviewed against the current source plan."

    merged, _ = apply_stable_pharmacy_revision(
        record, _patch(option_reviews=[first]), [_task("option_reviews")])
    assert [row["source_option_id"] for row in merged["pharmacy_assessment"]["option_reviews"]] == [option_id]

    merged, _ = apply_stable_pharmacy_revision(
        record, _patch(option_reviews=[first]), [_task("option_reviews." + option_id)])
    assert [row["source_option_id"] for row in merged["pharmacy_assessment"]["option_reviews"]] == [
        option_id, "stale_option"]


def test_single_claim_withdrawal_appends_disclosure_and_only_authorizes_references():
    _, _, _, record = fixture()
    assessment = record["output"]["pharmacy_assessment"]
    assessment["evidence_support_matrix"] = [{
        "clinical_question": "Claim support", "option_ids": [], "component_names": [],
        "evidence_ids": ["ph_1"], "support": "direct", "patient_applicability": "Applicable",
        "limitations_and_next_step": "None",
    }]
    assessment["eligibility_and_safety"] = [{
        "condition_id": "safe-1", "option_ids": [], "parameter": "synthetic",
        "patient_fact": {"statement": "Unknown"}, "rule_statement": "Synthetic rule",
        "prerequisite_action": "Check", "toxicity_adjustment_or_support": "Monitor",
        "rule_evidence_ids": ["ph_1"],
    }]
    scope = revision_scope([_task("ph_1")], record["output"])
    assert scope["evidence_support_matrix"] == "*"
    assert scope["eligibility_and_safety"] == {"safe-1"}
    assert "limitations" not in scope

    disclosure = ("Withdraw ph_1 because the prior source did not support the wording; "
                  "remaining limitation: reassess only with direct evidence.")
    cleaned_condition = deepcopy(assessment["eligibility_and_safety"][0])
    cleaned_condition["rule_evidence_ids"] = []
    merged, metadata = apply_stable_pharmacy_revision(record, _patch(
        withdraw_claim_ids=["ph_1"], withdrawal_disclosure=disclosure,
        evidence_support_matrix=[], eligibility_and_safety=[cleaned_condition]), [_task("ph_1")])
    assert merged["pharmacy_citations"] == []
    assert merged["pharmacy_assessment"]["evidence_support_matrix"] == []
    assert merged["pharmacy_assessment"]["eligibility_and_safety"][0]["rule_evidence_ids"] == []
    assert merged["pharmacy_assessment"]["limitations"].startswith("synthetic only\n")
    assert disclosure in merged["pharmacy_assessment"]["limitations"]
    assert set(metadata["changed_fields"]) == {
        "pharmacy_citations", "evidence_support_matrix", "eligibility_and_safety", "limitations"}


def test_withdrawal_fails_closed_without_disclosure_or_with_dangling_reference():
    _, _, _, record = fixture()
    record["output"]["pharmacy_assessment"]["evidence_support_matrix"] = [{
        "clinical_question": "Claim support", "option_ids": [], "component_names": [],
        "evidence_ids": ["ph_1"], "support": "direct", "patient_applicability": "Applicable",
        "limitations_and_next_step": "None",
    }]
    with pytest.raises(ValueError, match="Complete withdrawal disclosure"):
        apply_stable_pharmacy_revision(record, _patch(
            withdraw_claim_ids=["ph_1"], evidence_support_matrix=[]), [_task("ph_1")])
    with pytest.raises(ValueError, match="remain referenced"):
        apply_stable_pharmacy_revision(record, _patch(
            withdraw_claim_ids=["ph_1"],
            withdrawal_disclosure=("Withdraw ph_1 because unsupported; "
                                   "remaining limitation: reassess with direct evidence.")),
            [_task("ph_1")])
    with pytest.raises(ValueError, match="requires an authorized claim withdrawal"):
        apply_stable_pharmacy_revision(record, _patch(
            withdrawal_disclosure="ph_1 withdrawn because unsupported; reassess later.",
            limitations="unrelated rewrite"), [_task("source_context_sha256")])


def _reviewable_records(record, upstream_change="after"):
    from skills.evidence_reliability.scripts.handoff import receipt_handle
    primary = {
        "agent": "primary-oncology-specialist", "output_id": "synthetic/primary/0",
        "source_revision": 0, "status": "success", "extraction_method": "structured_response",
        "output": {"primary_tumor_type": upstream_change,
                   "systemic_assessment": {"systemic_options": []}},
    }
    return primary, record


def _review_with_verdict(state, verdict):
    from core.revision_review import review_submitted_revisions, submitted_review_audit_update
    from tests.unit.test_submitted_revision_routing import Auditor, raw_response, resolutions
    from core.revision_tracking import open_tasks
    tasks = open_tasks(state["sa_revision_tasks"])
    auditor = Auditor([raw_response(resolutions(tasks, status=verdict))])
    review = review_submitted_revisions(
        state, auditor_config={"model": auditor},
        invoke=lambda call, messages, **kwargs: call(messages))
    return review, submitted_review_audit_update({}, review), auditor


def test_identical_field_resubmission_cannot_close_stale_context_review():
    from core.revision_tracking import evaluate_tasks
    from core.run_artifacts import stable_pharmacy_admission
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import source_context
    from skills.evidence_reliability.scripts.handoff import receipt_handle

    context, store, read, prior = fixture()
    claim = prior["output"]["pharmacy_citations"][0]
    claim.update(evidence_handle=receipt_handle(read), evidence_receipt_id=read["receipt_id"])
    primary, prior = _reviewable_records(prior, "before")
    patient = "prefixed field label"
    old_hash = source_context([primary, prior], patient)["source_context_sha256"]
    prior["review_context_sha256"] = old_hash
    prior["output"]["pharmacy_assessment"]["source_context_sha256"] = old_hash
    prior["binding_findings"] = []
    primary["output"]["primary_tumor_type"] = "after"
    merged, _ = apply_stable_pharmacy_revision(prior, _patch(
        limitations=prior["output"]["pharmacy_assessment"]["limitations"]),
        [_task("source_context_sha256")])
    current = deepcopy(prior)
    current.update(output_id="synthetic/oncology-pharmacy-specialist/4", source_revision=4,
                   output=merged, stable_revision={"changed_fields": ["limitations"]})
    new_hash = source_context([primary, current], patient)["source_context_sha256"]
    current["review_context_sha256"] = new_hash
    current["output"]["pharmacy_assessment"]["source_context_sha256"] = new_hash
    finding = next(row for row in __import__(
        "skills_sa.oncology_pharmacy_sa.scripts.review_contract", fromlist=["validate_review"]
    ).validate_review(patient, [primary, prior], store.rows(), context)["findings"]
                   if row["location"] == "source_context_sha256")
    assert finding["closure_policy"] == "clinical_review"
    key = "oncology-pharmacy-specialist:" + finding["finding_id"]
    task = {"owner": "oncology-pharmacy-specialist", "finding_id": finding["finding_id"],
            "target_field": "source_context_sha256", "status": "pending",
            "baseline_output_id": prior["output_id"], "baseline_revision": 3,
            "required_action": "Reassess current upstream", "description": "Stale review",
            "acceptance_checks": [], "closure_policy": "clinical_review", "attempts": 0}
    state = {"patient_input": patient, "run_contract_context": {
                 **context, "pharmacy_execution_mode": "stable_v1"},
             "sa_outputs": [primary, prior, current], "evidence_receipts": store.rows(),
             "sa_revision_tasks": evaluate_tasks({key: task}, [primary, current])}

    review, audit, auditor = _review_with_verdict(state, "unresolved")
    assert review["status"] == "complete"
    assert audit["sa_revision_tasks"][key]["status"] == "unresolved"
    assert stable_pharmacy_admission({**state, **audit, "final_report": None})["current"] is False
    prompt = auditor.calls[0][-1].content
    assert "current_upstream" in prompt and "clinical_differences" in prompt
    assert "prior_pharmacy_output" in prompt and "current_pharmacy_output" in prompt

    review, audit, _ = _review_with_verdict(state, "resolved")
    assert review["status"] == "complete"
    assert audit["sa_revision_tasks"][key]["status"] == "resolved"
    admission = stable_pharmacy_admission({**state, **audit, "final_report": None})
    assert admission["current"] is True

    historical_key = "oncology-pharmacy-specialist:historical_closed"
    audit["sa_revision_tasks"][historical_key] = {
        **deepcopy(audit["sa_revision_tasks"][key]),
        "finding_id": "historical_closed", "status": "resolved",
        "checked_output_id": prior["output_id"], "checked_revision": 3,
    }
    assert stable_pharmacy_admission({**state, **audit, "final_report": None})["current"] is True
    audit["sa_revision_tasks"][historical_key]["status"] = "unresolved"
    assert stable_pharmacy_admission({**state, **audit, "final_report": None})["current"] is False


def test_single_claim_withdrawal_closes_through_evaluation_review_and_admission():
    from core.revision_tracking import evaluate_tasks
    from core.run_artifacts import stable_pharmacy_admission
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import source_context

    context, store, read, prior = fixture()
    prior["output"]["pharmacy_assessment"]["evidence_support_matrix"] = [{
        "clinical_question": "Claim support", "option_ids": [], "component_names": [],
        "evidence_ids": ["ph_1"], "support": "direct", "patient_applicability": "Applicable",
        "limitations_and_next_step": "None",
    }]
    merged, _ = apply_stable_pharmacy_revision(prior, _patch(
        withdraw_claim_ids=["ph_1"],
        withdrawal_disclosure=("Withdraw ph_1 because the prior source did not support it; "
                               "remaining limitation: reassess only with direct evidence."),
        evidence_support_matrix=[]), [_task("ph_1")])
    primary, _ = _reviewable_records(prior)
    current = deepcopy(prior)
    current.update(output_id="synthetic/oncology-pharmacy-specialist/4", source_revision=4,
                   output=merged, binding_findings=[])
    patient = "prefixed field label"
    current_hash = source_context([primary, current], patient)["source_context_sha256"]
    current["review_context_sha256"] = current_hash
    current["output"]["pharmacy_assessment"]["source_context_sha256"] = current_hash
    key = "oncology-pharmacy-specialist:binding_ph_1"
    task = {"owner": "oncology-pharmacy-specialist", "finding_id": "binding_ph_1",
            "target_field": "ph_1", "status": "pending", "baseline_output_id": prior["output_id"],
            "baseline_revision": 3, "required_action": "Bind or withdraw ph_1",
            "description": "Unbound claim", "acceptance_checks": [
                {"kind": "bound_claims", "path": "", "claim_ids": ["ph_1"]}],
            "closure_policy": "mechanical_absence", "attempts": 0}
    ledger = evaluate_tasks({key: task}, [primary, current], {"status": "clear", "findings": []})
    assert ledger[key]["status"] == "awaiting_clinical_review"
    assert ledger[key]["withdrawn_claim_ids"] == ["ph_1"]
    state = {"patient_input": patient, "run_contract_context": {
                 **context, "pharmacy_execution_mode": "stable_v1"},
             "sa_outputs": [primary, prior, current], "evidence_receipts": store.rows(),
             "sa_revision_tasks": ledger}
    review, audit, _ = _review_with_verdict(state, "resolved")
    assert review["status"] == "complete"
    assert audit["sa_revision_tasks"][key]["status"] == "resolved"
    assert stable_pharmacy_admission({**state, **audit, "final_report": None})["current"] is True


def test_formal_failure_gate_routes_unhydrated_draft_by_actual_task_scope():
    import core.v9_orchestrator_graph as graph
    from tests.unit.test_pharmacy_execution_repair import _state, _stable

    record, _ = _hydratable_record()
    drafts = [{key: deepcopy(value) for key, value in row.items() if key in {
        "obligation_id", "option_ids", "drug_or_regimen", "purpose", "explanation",
    }} for row in record["output"]["pharmacy_assessment"]["evidence_obligations"]]
    record["output"]["pharmacy_assessment"]["evidence_obligations"] = drafts
    record.update(
        status="failed", error_type="PharmacyContractValidationError",
        error_message="obligation_has_no_selected_source_component:OB-1",
        source_revision=0, output_id="synthetic/oncology-pharmacy-specialist/0")
    state = _stable(_state())
    state.update(sa_outputs=[record], stage_2_agents=[graph.PHARMACY_AGENT])

    gate = graph.node_sa_completion_gate(state)
    assert "target_field" not in gate["sa_revision_requests"][0]
    prepared = graph.node_prepare_sa_revisions({**state, **gate})
    routed = {**state, **gate, **prepared}
    sends = graph.dispatch_sa_revisions(routed)
    assert len(sends) == 1
    assert sends[0].arg["revision_tasks"][0]["target_field"] == ""
    assert graph._stable_pharmacy_bounded_revision(sends[0].arg) is False
    assert "Submit the COMPLETE OncologyPharmacyOutput" in sends[0].arg["revision_reason"]

    wide_gate = deepcopy(gate)
    wide_gate["sa_revision_requests"][0]["target_field"] = "pharmacy_assessment"
    wide_prepared = graph.node_prepare_sa_revisions({**state, **wide_gate})
    wide_sends = graph.dispatch_sa_revisions({**state, **wide_gate, **wide_prepared})
    assert len(wide_sends) == 1
    assert graph._stable_pharmacy_bounded_revision(wide_sends[0].arg) is True
    assert "Submit StablePharmacyRevisionOutput" in wide_sends[0].arg["revision_reason"]


def test_real_repair_instruction_matches_prior_output_validity():
    import core.v9_orchestrator_graph as graph
    from tests.unit.test_pharmacy_execution_repair import _state, _stable

    _, _, _, record = fixture()
    state = _stable(_state())
    state["sa_outputs"][0]["output"] = record["output"]
    request = graph._current_pharmacy_repair_request(state, pending_request=True)
    assert "Submit StablePharmacyRevisionOutput" in request["instruction"]
    decision = graph.node_orchestrator_sa_preflight_review(state)
    prepared = graph.node_prepare_sa_revisions({**state, **decision})
    sends = graph.dispatch_sa_revisions({**state, **decision, **prepared})
    assert len(sends) == 1
    assert "Submit StablePharmacyRevisionOutput" in sends[0].arg["revision_reason"]

    state["sa_outputs"][0]["output"] = {
        "raw_text": "invalid", "_note": "schema recovery failed",
    }
    request = graph._current_pharmacy_repair_request(state, pending_request=True)
    assert "Submit the COMPLETE OncologyPharmacyOutput" in request["instruction"]
    assert "Do not reconstruct the complete prior Output" not in request["instruction"]
    decision = graph.node_orchestrator_sa_preflight_review(state)
    prepared = graph.node_prepare_sa_revisions({**state, **decision})
    sends = graph.dispatch_sa_revisions({**state, **decision, **prepared})
    assert len(sends) == 1
    assert "Submit the COMPLETE OncologyPharmacyOutput" in sends[0].arg["revision_reason"]
    assert graph._stable_pharmacy_bounded_revision(sends[0].arg) is False


def test_call_specialist_executes_patch_schema_then_merges(monkeypatch, tmp_path):
    import core.v9_orchestrator_graph as graph
    from types import SimpleNamespace
    from langchain_core.messages import AIMessage, ToolMessage
    from core.evidence_policy import evidence_context
    from core.schema_utils import make_tool_strategy
    import core.trace_recorder as trace_recorder

    context, store, read, record = fixture()
    context["pharmacy_execution_mode"] = "stable_v1"
    changed = deepcopy(record["output"]["pharmacy_citations"][0])
    changed["evidence_handle"] = "Eactual"
    changed["evidence_receipt_id"] = read["receipt_id"]
    from skills.evidence_reliability.scripts.handoff import receipt_handle
    changed["evidence_handle"] = receipt_handle(read)
    patch = _patch(pharmacy_citations=[changed])
    old_messages = [
        AIMessage(content="", tool_calls=[{
            "id": "old-output", "name": "OncologyPharmacyOutput", "args": record["output"],
        }]),
        ToolMessage(content="Success", tool_call_id="old-output"),
    ]
    new_messages = [*old_messages,
        AIMessage(content="", tool_calls=[{
            "id": "new-output", "name": "StablePharmacyRevisionOutput", "args": patch,
        }]),
        ToolMessage(
            content=("Returning structured response: revision_note='Repair obligations "
                     "whose real execution status is attempted_failed'"),
            tool_call_id="new-output",
        ),
    ]

    class Agent:
        def __init__(self):
            self.messages = old_messages

        def get_state(self, config):
            return SimpleNamespace(values={"messages": self.messages})

        def stream(self, payload, **kwargs):
            assert payload is not None
            self.messages = new_messages
            yield {"messages": self.messages}

    agent = Agent()
    captured = {}

    def create(**kwargs):
        captured.update(kwargs)
        return agent

    monkeypatch.setattr(graph, "create_deep_agent", create)
    monkeypatch.setattr(graph, "configure_clinical_model_profile", lambda model: None)
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": None,
        "system_prompt": "pharmacy",
        "response_format": make_tool_strategy(OncologyPharmacyOutput),
    })
    monkeypatch.setattr(trace_recorder, "get_sa_checkpointer", lambda *args: object())
    trace_recorder._SA_CHECKPOINTER_CACHE.clear()

    with evidence_context(context):
        result = graph.call_specialist({
            "agent_name": graph.PHARMACY_AGENT,
            "patient_input": "synthetic",
            "run_contract_context": context,
            "evidence_receipts": store.rows(),
            "review_context_sha256": "a" * 64,
            "review_option_ids": [],
            "is_revision": True,
            "source_revision": 1,
            "prior_output": record["output"],
            "revision_tasks": [_task("ph_1")],
        }, {"configurable": {"thread_id": "synthetic", "trace_run_dir": str(tmp_path)}})

    output_record = result["sa_outputs"][0]
    revision_schema = captured["response_format"].schema
    assert revision_schema.__name__ == StablePharmacyRevisionOutput.__name__
    assert revision_schema.model_fields["pharmacy_citations"].is_required()
    assert not revision_schema.model_fields["fact_checks"].is_required()
    assert output_record["status"] == "success"
    assert output_record["stable_revision"]["changed_fields"] == ["pharmacy_citations"]
    assert output_record["output"]["pharmacy_citations"][0]["evidence_handle"] == receipt_handle(read)
    assert output_record["output"]["pharmacy_assessment"] == _normalized(record)["pharmacy_assessment"] | {
        "source_context_sha256": "a" * 64,
    }


@pytest.mark.parametrize("completion_kind", ["limitations", "note_only"])
def test_note_only_rejected_patch_uses_bounded_clinical_completion(monkeypatch, tmp_path, completion_kind):
    import core.v9_orchestrator_graph as graph
    from types import SimpleNamespace
    from langchain_core.messages import AIMessage, ToolMessage
    from core.evidence_policy import evidence_context
    from core.schema_utils import make_tool_strategy
    import core.trace_recorder as trace_recorder

    context, store, _, record = fixture()
    context["pharmacy_execution_mode"] = "stable_v1"
    rejected = {
        "revision_note": "The attempted_failed obligation repairs were reviewed",
        "pharmacy_citations": None,
        "withdraw_claim_ids": [],
        "withdrawal_disclosure": None,
        "evidence_support_matrix": None,
        "medication_reconciliation": None,
        "option_reviews": None,
        "eligibility_and_safety": None,
        "monitoring_and_reassessment": None,
        "fact_checks": None,
        "evidence_obligations": None,
        "findings": None,
        "limitations": None,
    }
    messages = [
        AIMessage(content="", tool_calls=[{
            "id": "old-output", "name": "OncologyPharmacyOutput", "args": record["output"],
        }]),
        ToolMessage(content="Success", tool_call_id="old-output"),
        AIMessage(content="", tool_calls=[{
            "id": "note-only-output", "name": "StablePharmacyRevisionOutput", "args": rejected,
        }]),
        ToolMessage(
            content="Error: Stable pharmacy revision requires a clinical field update or claim withdrawal",
            tool_call_id="note-only-output", status="error",
        ),
    ]
    completion = rejected if completion_kind == "note_only" else deepcopy(record["output"])
    if completion_kind == "limitations":
        completion["pharmacy_assessment"]["limitations"] = (
            "The executed evidence remains insufficient; no unsupported regimen was added.")
    requested_schemas = []
    completion_prompts = []

    class Model:
        def with_structured_output(self, schema):
            requested_schemas.append(schema)
            def invoke(payload):
                completion_prompts.append(payload[-1].content)
                return completion
            return SimpleNamespace(invoke=invoke)

    class Agent:
        def __init__(self):
            self.messages = messages[:2]

        def get_state(self, config):
            return SimpleNamespace(values={"messages": self.messages})

        def stream(self, payload, **kwargs):
            self.messages = messages
            yield {"messages": self.messages}

    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: Agent())
    monkeypatch.setattr(graph, "configure_clinical_model_profile", lambda model: None)
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": Model(),
        "system_prompt": "pharmacy",
        "response_format": make_tool_strategy(OncologyPharmacyOutput),
    })
    monkeypatch.setattr(trace_recorder, "get_sa_checkpointer", lambda *args: object())
    trace_recorder._SA_CHECKPOINTER_CACHE.clear()

    with evidence_context(context):
        result = graph.call_specialist({
            "agent_name": graph.PHARMACY_AGENT,
            "patient_input": "synthetic",
            "run_contract_context": context,
            "evidence_receipts": store.rows(),
            "review_context_sha256": "a" * 64,
            "review_option_ids": [],
            "is_revision": True,
            "source_revision": 1,
            "prior_output": record["output"],
            "revision_tasks": [_task("limitations")],
        }, {"configurable": {"thread_id": "synthetic-note-only", "trace_run_dir": str(tmp_path)}})

    output_record = result["sa_outputs"][0]
    assert len(requested_schemas) == 1
    assert requested_schemas[0].__name__ == OncologyPharmacyRecoveryOutput.__name__
    recovery_assessment = requested_schemas[0].model_fields["pharmacy_assessment"].annotation
    assert recovery_assessment.model_fields["limitations"].is_required()
    assert not recovery_assessment.model_fields["fact_checks"].is_required()
    assert "reasoning" not in requested_schemas[0].model_json_schema()["properties"]
    prompt_payload = json.loads(completion_prompts[0].split(
        "Do not call tools or reconstruct conversation-history artifacts.\n\n", 1)[1])
    assert "COMPLETE OncologyPharmacyOutput" in prompt_payload["clinical_submission_limit"]
    assert "only narrated intended changes" in prompt_payload["clinical_submission_limit"]
    assert "no reasoning field" in prompt_payload["clinical_submission_limit"]
    assert "must be linked from evidence_ids or rule_evidence_ids" in prompt_payload["clinical_submission_limit"]
    assert "Python derives" in prompt_payload["clinical_submission_limit"]
    assert "receipt_ids from actual" in prompt_payload["clinical_submission_limit"]
    assert "including failed or policy-blocked attempts" in prompt_payload["clinical_submission_limit"]
    assert output_record["path"] == "deepagent+direct_structured_completion"
    assert output_record["formal_repair_attempted"] is False
    if completion_kind == "limitations":
        assert output_record["status"] == "success"
        assert output_record["stable_revision"]["changed_fields"] == ["limitations"]
        assert output_record["output"]["pharmacy_assessment"]["limitations"] == (
            completion["pharmacy_assessment"]["limitations"])
    else:
        assert output_record["status"] == "failed"
        assert output_record["error_type"] == "PharmacyContractValidationError"


@pytest.mark.parametrize("valid_completion", [True, False])
@pytest.mark.parametrize("introduce_unattempted", [False, True])
@pytest.mark.parametrize("empty_matrix_with_options", [False, True])
def test_invalid_prior_output_uses_complete_structured_rebuild(
        monkeypatch, tmp_path, valid_completion, introduce_unattempted, empty_matrix_with_options):
    import core.v9_orchestrator_graph as graph
    from types import SimpleNamespace
    from langchain_core.messages import AIMessage, ToolMessage
    from core.evidence_policy import evidence_context
    from core.schema_utils import make_tool_strategy
    from core.schema_repair import SchemaContractValidationError
    import core.trace_recorder as trace_recorder

    context, store, _, record = fixture()
    context["pharmacy_execution_mode"] = "stable_v1"
    completion = deepcopy(record["output"]) if valid_completion else {
        "raw_text": "still not a valid pharmacy Output",
    }
    if valid_completion:
        completion["pharmacy_assessment"]["evidence_obligations"] = [{
            "obligation_id": "ob_existing_patient_gap", "option_ids": [],
            "drug_or_regimen": "给药前安全参数核验", "purpose": "monitoring",
            "explanation": "The invalid prior output already declared this patient-data gap.",
        }]
    if valid_completion and introduce_unattempted:
        completion["pharmacy_assessment"]["evidence_obligations"].append({
            "obligation_id": "ob_new_patient_gap", "option_ids": [],
            "drug_or_regimen": "给药前安全参数核验", "purpose": "monitoring",
            "explanation": "A patient-data gap must not become a new external evidence task.",
        })
    options = []
    upstream = []
    if valid_completion and empty_matrix_with_options:
        options = [{
            "option_id": "o1", "action": "contingent", "title": "Synthetic option",
            "components": [{"drug_name": "synthetic", "route": "oral"}],
        }]
        upstream = [{
            "agent": "primary-oncology-specialist",
            "output_id": "synthetic/primary/0", "source_revision": 0,
            "status": "success", "extraction_method": "structured_response",
            "output": {"systemic_assessment": {"systemic_options": options}},
        }]
        completion["pharmacy_assessment"]["option_reviews"] = [{
            "source_option_id": "o1", "status": "reviewed",
            "assessment": "Synthetic review", "limitations": "None", "evidence_ids": [],
        }]
        completion["pharmacy_assessment"]["evidence_support_matrix"] = []
    messages = [
        AIMessage(content="", tool_calls=[{
            "id": "rebuilt-output", "name": "OncologyPharmacyOutput", "args": completion,
        }]),
        ToolMessage(
            content="Success" if valid_completion else "Output schema validation failed",
            tool_call_id="rebuilt-output",
            status="success" if valid_completion else "error",
        ),
    ]

    class RejectingStructuredCall:
        def invoke(self, payload):
            raise SchemaContractValidationError("Rebuild still violates the Output schema")

    class Model:
        def with_structured_output(self, schema):
            return RejectingStructuredCall()

    class Agent:
        def get_state(self, config):
            return SimpleNamespace(values={"messages": []})

        def stream(self, payload, **kwargs):
            yield {"messages": messages}

    captured = {}

    def create(**kwargs):
        captured.update(kwargs)
        return Agent()

    monkeypatch.setattr(graph, "create_deep_agent", create)
    monkeypatch.setattr(graph, "configure_clinical_model_profile", lambda model: None)
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": Model(),
        "system_prompt": "pharmacy",
        "response_format": make_tool_strategy(OncologyPharmacyOutput),
    })
    monkeypatch.setattr(trace_recorder, "get_sa_checkpointer", lambda *args: object())
    trace_recorder._SA_CHECKPOINTER_CACHE.clear()

    with evidence_context(context):
        result = graph.call_specialist({
            "agent_name": graph.PHARMACY_AGENT,
            "patient_input": "synthetic",
            "run_contract_context": context,
            "evidence_receipts": store.rows(),
            "review_context_sha256": "a" * 64,
            "review_option_ids": [option["option_id"] for option in options],
            "review_source_options": options,
            "review_upstream_outputs": upstream,
            "is_revision": True,
            "source_revision": 1,
            "prior_output": {
                "raw_text": "invalid", "_note": "schema recovery failed",
                "pharmacy_assessment": {"evidence_obligations": [{
                    "obligation_id": "ob_existing_patient_gap", "option_ids": [],
                    "drug_or_regimen": "给药前安全参数核验", "purpose": "monitoring",
                }]},
            },
            "revision_tasks": [_task("ph_1")],
        }, {"configurable": {"thread_id": "synthetic-rebuild", "trace_run_dir": str(tmp_path)}})

    output_record = result["sa_outputs"][0]
    assert captured["response_format"].schema.__name__ == OncologyPharmacyOutput.__name__
    assert captured["response_format"].schema is not OncologyPharmacyOutput
    assert "stable_revision" not in output_record
    if valid_completion and not introduce_unattempted and not empty_matrix_with_options:
        assert output_record["status"] == "success"
        assert output_record["output"]["pharmacy_assessment"]["source_context_sha256"] == "a" * 64
    elif valid_completion and empty_matrix_with_options:
        assert output_record["status"] == "failed"
        assert output_record["error_type"] == "PharmacyContractValidationError"
        assert output_record["error_message"] == "evidence_support_matrix_missing_options:o1"
        assert graph._stable_pharmacy_revision_exhausted({
            "run_contract_context": context, "sa_outputs": [output_record],
        }) is True
    elif valid_completion:
        assert output_record["status"] == "failed"
        assert output_record["error_type"] == "PharmacyContractValidationError"
        assert "revision_introduces_unexecuted_obligations:ob_new_patient_gap" in (
            output_record["error_message"])
    else:
        assert output_record["status"] == "failed"
        assert output_record["extraction_method"] == "error"


def test_stable_pharmacy_never_falls_back_to_raw_direct_llm(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from core.evidence_policy import evidence_context

    context, _, _, record = fixture()
    context["pharmacy_execution_mode"] = "stable_v1"
    monkeypatch.setattr(graph, "create_deep_agent", None)
    monkeypatch.setattr(graph, "_DEEPAGENTS_AVAILABLE", False)
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: pytest.fail(
        "Stable pharmacy must not purchase an unstructured direct-LLM fallback"))
    with evidence_context(context):
        result = graph.call_specialist({
            "agent_name": graph.PHARMACY_AGENT,
            "patient_input": "synthetic",
            "run_contract_context": context,
            "evidence_receipts": [],
            "review_context_sha256": "a" * 64,
            "review_option_ids": [],
        }, {"configurable": {"thread_id": "synthetic"}})
    output_record = result["sa_outputs"][0]
    assert output_record["status"] == "failed"
    assert output_record["path"] == "stable_structured_only"
    assert output_record["extraction_method"] == "error"


def test_stable_patch_rejects_duplicate_obligation_ids():
    row = {
        "obligation_id": "P", "option_ids": ["o1"],
        "drug_or_regimen": "synthetic", "purpose": "safety",
        "explanation": "Real payload shape from the failed revision.",
    }
    with pytest.raises(ValueError, match="Duplicate stable pharmacy evidence obligation"):
        StablePharmacyRevisionOutput(
            revision_note="Repair duplicate identities",
            evidence_obligations=[row, deepcopy(row)],
        )


def _run_stable_contract_recovery_case(
        monkeypatch, *, duplicate_ids, recovery_succeeds=True,
        completion_output=None, recovery_error=None, raw_completion=False,
        distinct_purposes=False):
    import tempfile
    import core.v9_orchestrator_graph as graph
    from types import SimpleNamespace
    from langchain_core.messages import AIMessage, ToolMessage
    from core.evidence_policy import evidence_context
    from core.schema_utils import make_tool_strategy
    import core.trace_recorder as trace_recorder

    record, hydration = _hydratable_record()
    if distinct_purposes:
        record["output"]["pharmacy_assessment"]["evidence_obligations"][0]["purpose"] = "implementation"
    context = deepcopy(hydration["context"])
    context["pharmacy_execution_mode"] = "stable_v1"
    rejected_output = deepcopy(record["output"])
    for row in rejected_output["pharmacy_assessment"]["evidence_obligations"]:
        if duplicate_ids:
            row["obligation_id"] = "P"
        else:
            row["drug_or_regimen"] = "english_only_synthetic"
    tasks = [_task("pharmacy_assessment")]
    rejected_patch = project_full_pharmacy_revision(
        rejected_output, record["output"], tasks)
    old_messages = [
        AIMessage(content="", tool_calls=[{
            "id": "old-output", "name": "OncologyPharmacyOutput", "args": record["output"],
        }]),
        ToolMessage(content="Success", tool_call_id="old-output"),
    ]
    messages = [*old_messages,
        AIMessage(content="", tool_calls=[{
            "id": "rejected-stable-output", "name": "StablePharmacyRevisionOutput",
            "args": rejected_patch,
        }]),
        ToolMessage(
            content=("Error: Duplicate stable pharmacy evidence obligation" if duplicate_ids
                     else "Returning structured response: revision_note='Repair only the authorized task.'"),
            tool_call_id="rejected-stable-output",
            status="error" if duplicate_ids else "success",
        ),
    ]
    if raw_completion:
        messages = [*old_messages, AIMessage(content="Execution stopped before a structured submission.")]
    requested_schemas = []
    prompts = []

    class Model:
        def with_structured_output(self, schema):
            requested_schemas.append(schema)

            def invoke(payload):
                prompts.append(payload[-1].content)
                if recovery_error is not None:
                    raise recovery_error
                if completion_output is not None:
                    return deepcopy(completion_output)
                return deepcopy(record["output"] if recovery_succeeds else rejected_output)

            return SimpleNamespace(invoke=invoke)

    class Agent:
        def __init__(self):
            self.messages = old_messages

        def get_state(self, config):
            return SimpleNamespace(values={"messages": self.messages})

        def stream(self, payload, **kwargs):
            self.messages = messages
            yield {"messages": self.messages}

    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: Agent())
    monkeypatch.setattr(graph, "configure_clinical_model_profile", lambda model: None)
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": Model(), "system_prompt": "pharmacy",
        "response_format": make_tool_strategy(OncologyPharmacyOutput),
    })
    retry_calls = []
    original_invoke_with_retry = graph._invoke_llm_with_retry

    def capture_retry(*args, **kwargs):
        retry_calls.append(kwargs)
        return original_invoke_with_retry(*args, **kwargs)

    monkeypatch.setattr(graph, "_invoke_llm_with_retry", capture_retry)
    monkeypatch.setattr(trace_recorder, "get_sa_checkpointer", lambda *args: object())
    trace_recorder._SA_CHECKPOINTER_CACHE.clear()

    with tempfile.TemporaryDirectory() as trace_run_dir, evidence_context(context):
        result = graph.call_specialist({
            "agent_name": graph.PHARMACY_AGENT, "patient_input": "synthetic",
            "run_contract_context": context, "evidence_receipts": [],
            "review_context_sha256": "a" * 64, "review_option_ids": ["o1"],
            "review_source_options": hydration["source_options"],
            "review_upstream_outputs": hydration["upstream_outputs"],
            "is_revision": True, "source_revision": 1,
            "prior_output": record["output"], "revision_tasks": tasks,
        }, {"configurable": {"thread_id": "synthetic-contract-recovery",
                             "trace_run_dir": trace_run_dir}})
    return result["sa_outputs"][0], requested_schemas, prompts, retry_calls


def test_duplicate_stable_ids_use_full_completion_not_identity_preserving_repair(monkeypatch):
    record, schemas, _, _ = _run_stable_contract_recovery_case(monkeypatch, duplicate_ids=True)
    assert record["status"] == "success"
    assert [row["obligation_id"]
            for row in record["output"]["pharmacy_assessment"]["evidence_obligations"]] == [
                "OB-1", "OB-2"]
    assert schemas[0].__name__ == OncologyPharmacyRecoveryOutput.__name__
    assert all(schema is not SchemaRepairEnvelope for schema in schemas)


def test_hydration_failure_gets_one_same_call_identity_correction(monkeypatch):
    record, schemas, prompts, retry_calls = _run_stable_contract_recovery_case(
        monkeypatch, duplicate_ids=False)
    assert record["status"] == "success"
    assert record["path"] == "deepagent+direct_stable_contract_repair"
    assert record["formal_repair_attempted"] is True
    assert record["source_revision"] == 1
    assert len(prompts) == 1
    assert "obligation_has_no_selected_source_component:OB-1" in prompts[0]
    assert "english_only_synthetic" in prompts[0]
    assert '"drug_name": "synthetic"' in prompts[0]
    assert len(schemas) == 1
    assert schemas[0].__name__ == OncologyPharmacyRecoveryOutput.__name__
    assert retry_calls == [{
        "node_label": "oncology-pharmacy-specialist:stable_contract_repair",
        "max_attempts": 0, "transport_retry": False,
    }]
    assert record["tool_calls_made"] == []


def test_failed_stable_contract_correction_is_not_purchased_twice(monkeypatch):
    record, schemas, prompts, retry_calls = _run_stable_contract_recovery_case(
        monkeypatch, duplicate_ids=False, recovery_succeeds=False)
    assert record["status"] == "failed"
    assert record["error_type"] == "PharmacyContractValidationError"
    assert "obligation_has_no_selected_source_component:OB-1" in record["error_message"]
    assert record["formal_repair_attempted"] is True
    assert record["source_revision"] == 1
    assert record["schema_recovery_available"] is False
    assert len(prompts) == 1
    assert len(schemas) == 1
    assert retry_calls == [{
        "node_label": "oncology-pharmacy-specialist:stable_contract_repair",
        "max_attempts": 0, "transport_retry": False,
    }]
    assert record["tool_calls_made"] == []


def test_r2_identity_payload_is_corrected_without_withdrawing_matched_obligation():
    import core.v9_orchestrator_graph as graph
    from types import SimpleNamespace

    record, hydration = _hydratable_record()
    drug_names = ["贝伐珠单抗", "阿帕替尼", "卡瑞利珠单抗"]
    options = deepcopy(hydration["source_options"])
    options[0]["components"] = [{
        "drug_name": name, "route": "intravenous" if name != "阿帕替尼" else "oral",
        "status": "current", "component_kind": "drug",
    } for name in drug_names]
    hydration["source_options"] = options
    hydration["upstream_outputs"][0]["output"]["systemic_assessment"]["systemic_options"] = options
    obligations = [{
        "obligation_id": f"P-{index:02d}", "option_ids": ["o1"],
        "drug_or_regimen": drug_names[(index - 1) % 3], "purpose": "safety",
        "status": "not_attempted", "canonical_drug": drug_names[(index - 1) % 3],
        "expected_route": "intravenous" if drug_names[(index - 1) % 3] != "阿帕替尼" else "oral",
        "jurisdiction": None, "regimen_components": [drug_names[(index - 1) % 3]],
        "required_sections": [], "receipt_ids": [],
        "explanation": f"Original r2 obligation P-{index:02d}",
    } for index in range(1, 7)]
    record["output"]["pharmacy_assessment"]["evidence_obligations"] = obligations
    tasks = [_task("pharmacy_assessment")]
    rejected_output = deepcopy(record["output"])
    english_names = ["bevacizumab", "apatinib", "camrelizumab"]
    rejected_output["pharmacy_assessment"]["evidence_obligations"] = [{
        **deepcopy(row),
        "obligation_id": "P",
        "drug_or_regimen": english_names[index % 3],
    } for index, row in enumerate(obligations) if row["obligation_id"] != "P-05"]
    duplicate_patch = project_full_pharmacy_revision(
        rejected_output, record["output"], tasks)
    with pytest.raises(ValueError, match="Duplicate stable pharmacy evidence obligation"):
        StablePharmacyRevisionOutput.model_validate(duplicate_patch)

    for index, row in enumerate(rejected_output["pharmacy_assessment"]["evidence_obligations"]):
        row["obligation_id"] = f"P-{index + 1:02d}"
    rejected_patch = project_full_pharmacy_revision(
        rejected_output, record["output"], tasks)
    prior_record = {"output": record["output"], "output_id": "r2/pharmacy/0", "source_revision": 0}
    with pytest.raises(ValueError, match="obligation_has_no_selected_source_component:P-01"):
        apply_stable_pharmacy_revision(
            prior_record, rejected_patch, tasks, hydration_context=hydration)

    prompts = []

    class Model:
        def with_structured_output(self, schema):
            def invoke(payload):
                prompts.append(payload[-1].content)
                return deepcopy(record["output"])
            return SimpleNamespace(invoke=invoke)

    state = {
        "prior_output": record["output"], "revision_tasks": tasks,
        "review_source_options": options,
    }
    corrected = graph._run_bounded_stable_contract_repair(
        Model(), "pharmacy", graph.PHARMACY_AGENT, state, rejected_patch,
        "obligation_has_no_selected_source_component:P-01")
    merged, _ = apply_stable_pharmacy_revision(
        prior_record, corrected, tasks, hydration_context=hydration)
    assert [row["obligation_id"] for row in merged["pharmacy_assessment"][
        "evidence_obligations"]] == [f"P-{index:02d}" for index in range(1, 7)]
    assert len(prompts) == 1
    assert '"drug_name": "贝伐珠单抗"' in prompts[0]
    assert '"drug_name": "阿帕替尼"' in prompts[0]
    assert '"drug_name": "卡瑞利珠单抗"' in prompts[0]
    assert "bevacizumab" in prompts[0]
    assert "P-06" in prompts[0]


def test_direct_completion_and_hydration_repair_share_one_model_budget(monkeypatch):
    record, _ = _hydratable_record()
    incomplete_completion = deepcopy(record["output"])
    for row in incomplete_completion["pharmacy_assessment"]["evidence_obligations"]:
        row["drug_or_regimen"] = "english_only_synthetic"
    output, schemas, prompts, retry_calls = _run_stable_contract_recovery_case(
        monkeypatch, duplicate_ids=True, completion_output=incomplete_completion)
    assert output["status"] == "failed"
    assert output["error_type"] == "PharmacyContractValidationError"
    assert "obligation_has_no_selected_source_component:OB-1" in output["error_message"]
    assert len(prompts) == 1
    assert len(schemas) == 1
    assert [call["node_label"] for call in retry_calls] == [
        "oncology-pharmacy-specialist:structured_completion"]


def test_raw_text_completion_and_hydration_repair_share_one_model_budget(monkeypatch):
    record, _ = _hydratable_record()
    incomplete_completion = deepcopy(record["output"])
    for row in incomplete_completion["pharmacy_assessment"]["evidence_obligations"]:
        row["drug_or_regimen"] = "english_only_synthetic"
    output, schemas, prompts, retry_calls = _run_stable_contract_recovery_case(
        monkeypatch, duplicate_ids=False, completion_output=incomplete_completion,
        raw_completion=True)
    assert output["status"] == "failed"
    assert output["error_type"] == "PharmacyContractValidationError"
    assert "obligation_has_no_selected_source_component:OB-1" in output["error_message"]
    assert len(prompts) == 1
    assert len(schemas) == 1
    assert [call["node_label"] for call in retry_calls] == [
        "oncology-pharmacy-specialist:structured_completion"]


def test_stable_contract_transport_failure_returns_auditable_failed_record(monkeypatch):
    output, schemas, prompts, retry_calls = _run_stable_contract_recovery_case(
        monkeypatch, duplicate_ids=False,
        recovery_error=RuntimeError("synthetic transport outage"))
    assert output["status"] == "failed"
    assert output["error_type"] == "RuntimeError"
    assert output["error_message"] == "synthetic transport outage"
    assert output["formal_repair_attempted"] is True
    assert output["schema_recovery_available"] is False
    assert output["source_revision"] == 1
    assert len(prompts) == 1
    assert len(schemas) == 1
    assert retry_calls == [{
        "node_label": "oncology-pharmacy-specialist:stable_contract_repair",
        "max_attempts": 0, "transport_retry": False,
    }]


def test_r3_full_completion_restores_unambiguous_obligation_ids_without_second_call(monkeypatch):
    record, _ = _hydratable_record()
    record["output"]["pharmacy_assessment"]["evidence_obligations"][0]["purpose"] = "implementation"
    completion_output = deepcopy(record["output"])
    for row in completion_output["pharmacy_assessment"]["evidence_obligations"]:
        row["obligation_id"] = "P"
    output, schemas, prompts, retry_calls = _run_stable_contract_recovery_case(
        monkeypatch, duplicate_ids=True, completion_output=completion_output,
        distinct_purposes=True)
    assert output["status"] == "success"
    assert [row["obligation_id"] for row in output["output"]["pharmacy_assessment"][
        "evidence_obligations"]] == ["OB-1", "OB-2"]
    assert output["path"] == "deepagent+direct_structured_completion"
    assert len(prompts) == 1
    assert len(schemas) == 1
    assert [call["node_label"] for call in retry_calls] == [
        "oncology-pharmacy-specialist:structured_completion"]


def test_r3_identity_alignment_supports_authorized_middle_withdrawal_only():
    from core.stable_pharmacy_revision import restore_recovery_obligation_identities

    record, _ = _hydratable_record()
    purposes = ["implementation", "interaction", "safety"]
    prior = [{
        "obligation_id": obligation_id, "option_ids": ["o1"],
        "drug_or_regimen": "sacituzumab govitecan", "purpose": purpose,
        "explanation": "Original clinical identity",
    } for obligation_id, purpose in zip(("P-01", "P-02", "P-03"), purposes)]
    record["output"]["pharmacy_assessment"]["evidence_obligations"] = deepcopy(prior)
    recovery = deepcopy(record["output"])
    recovery["pharmacy_assessment"]["evidence_obligations"] = [
        {**deepcopy(row), "obligation_id": "P"} for row in (prior[0], prior[2])]

    aligned = restore_recovery_obligation_identities(recovery, record["output"])
    assert [row["obligation_id"] for row in aligned["pharmacy_assessment"][
        "evidence_obligations"]] == ["P-01", "P-03"]
    assert recovery["pharmacy_assessment"]["evidence_obligations"][0]["obligation_id"] == "P"

    ambiguous = deepcopy(recovery)
    ambiguous["pharmacy_assessment"]["evidence_obligations"][1]["purpose"] = "implementation"
    unchanged = restore_recovery_obligation_identities(ambiguous, record["output"])
    assert [row["obligation_id"] for row in unchanged["pharmacy_assessment"][
        "evidence_obligations"]] == ["P", "P"]


def test_unmatched_source_identity_is_a_complete_obligation_withdrawal_reason():
    record, hydration_context = _hydratable_record()
    drafts = [{key: deepcopy(value) for key, value in row.items() if key in {
        "obligation_id", "option_ids", "drug_or_regimen", "purpose", "explanation",
    }} for row in record["output"]["pharmacy_assessment"]["evidence_obligations"]]
    drafts[1]["drug_or_regimen"] = "not_a_source_component"
    record["output"]["pharmacy_assessment"]["evidence_obligations"] = deepcopy(drafts)
    disclosure = (
        "义务删除披露（OB-2 撤回）：OB-2 在当前 source option 中不存在对应组件身份，"
        "按来源匹配规则予以撤回；剩余限制为：该来源组分没有义务专属证据，"
        "下一步为：未来 source option 显式加入该组分时重新评估。")

    merged, _ = apply_stable_pharmacy_revision(
        record, _patch(evidence_obligations=[drafts[0]], limitations=disclosure),
        [_task("evidence_obligations")], hydration_context=hydration_context)
    assert [row["obligation_id"] for row in merged["pharmacy_assessment"][
        "evidence_obligations"]] == ["OB-1"]


@pytest.mark.parametrize("disclosure", [
    ("OB-2 并非在当前 source option 中不存在对应组件身份；撤回 OB-2；"
     "剩余限制：仍需直接证据；下一步：重新评估。"),
    ("OB-2 is not unmatched source component; withdraw OB-2; "
     "remaining limitation: direct evidence is required; next step: reassess."),
    ("OB-2 has no unmatched source component; withdraw OB-2; "
     "remaining limitation: direct evidence is required; next step: reassess."),
    ("OB-2 is without unmatched source component; withdraw OB-2; "
     "remaining limitation: direct evidence is required; next step: reassess."),
    ("It is not true that OB-2 has no matching source component; withdraw OB-2; "
     "remaining limitation: direct evidence is required; next step: reassess."),
    ("It is not true that OB-2 has no selected source component; withdraw OB-2; "
     "remaining limitation: direct evidence is required; next step: reassess."),
    ("It is not true that OB-2 is not present in the current source option; withdraw OB-2; "
     "remaining limitation: direct evidence is required; next step: reassess."),
])
def test_narrative_source_identity_cannot_authorize_matched_withdrawal(disclosure):
    record, hydration_context = _hydratable_record()
    drafts = [{key: deepcopy(value) for key, value in row.items() if key in {
        "obligation_id", "option_ids", "drug_or_regimen", "purpose", "explanation",
    }} for row in record["output"]["pharmacy_assessment"]["evidence_obligations"]]
    record["output"]["pharmacy_assessment"]["evidence_obligations"] = deepcopy(drafts)
    with pytest.raises(
            ValueError, match="evidence_obligation_withdrawal_requires_unmatched_source_component:OB-2"):
        apply_stable_pharmacy_revision(
            record, _patch(evidence_obligations=[drafts[0]], limitations=disclosure),
            [_task("evidence_obligations")], hydration_context=hydration_context)


@pytest.mark.parametrize("reason", [
    "OB-2",
    "OB-2 has no matching source component",
    "OB-2 has no selected source component",
    "OB-2 is not present in the current source option",
    "OB-2 has no evidence and no matching source component",
])
def test_unmatched_source_withdrawal_does_not_depend_on_reason_nlp(reason):
    record, hydration_context = _hydratable_record()
    drafts = [{key: deepcopy(value) for key, value in row.items() if key in {
        "obligation_id", "option_ids", "drug_or_regimen", "purpose", "explanation",
    }} for row in record["output"]["pharmacy_assessment"]["evidence_obligations"]]
    drafts[1]["drug_or_regimen"] = "not_a_source_component"
    record["output"]["pharmacy_assessment"]["evidence_obligations"] = deepcopy(drafts)
    disclosure = (reason + "; withdraw OB-2; remaining limitation: direct evidence is required; "
                  "next step: reassess.")
    merged, _ = apply_stable_pharmacy_revision(
        record, _patch(evidence_obligations=[drafts[0]], limitations=disclosure),
        [_task("evidence_obligations")], hydration_context=hydration_context)
    assert [row["obligation_id"] for row in merged["pharmacy_assessment"][
        "evidence_obligations"]] == ["OB-1"]



@pytest.mark.parametrize("reason", ["OB-2", "OB-2 has no matching source component"])
def test_unmatched_withdrawal_disclosure_remains_valid_across_revisions(reason):
    record, hydration_context = _hydratable_record()
    drafts = [{key: deepcopy(value) for key, value in row.items() if key in {
        "obligation_id", "option_ids", "drug_or_regimen", "purpose", "explanation",
    }} for row in record["output"]["pharmacy_assessment"]["evidence_obligations"]]
    drafts[1]["drug_or_regimen"] = "not_a_source_component"
    record["output"]["pharmacy_assessment"]["evidence_obligations"] = deepcopy(drafts)
    disclosure = (reason + "; withdraw OB-2; remaining limitation: direct evidence is required; "
                  "next step: reassess.")
    task = _task("evidence_obligations")
    merged, _ = apply_stable_pharmacy_revision(
        record, _patch(evidence_obligations=[drafts[0]], limitations=disclosure),
        [task], hydration_context=hydration_context)

    revised, _ = apply_stable_pharmacy_revision(
        {**record, "output": merged},
        _patch(limitations=disclosure + " Updated limitation: direct evidence remains required."),
        [task], hydration_context=hydration_context)
    assert "withdraw OB-2" in revised["pharmacy_assessment"]["limitations"]

    with pytest.raises(ValueError, match="withdrawal_disclosure_must_remain_visible:OB-2"):
        apply_stable_pharmacy_revision(
            {**record, "output": revised},
            _patch(limitations="Withdraw OB-2; remaining limitation: direct evidence is required."),
            [task], hydration_context=hydration_context)



@pytest.mark.parametrize("next_step", ["", "; next step: obtain direct evidence"])
def test_claim_withdrawal_reason_must_remain_visible_across_revisions(next_step):
    _, _, _, record = fixture()
    record["output"]["pharmacy_assessment"]["evidence_support_matrix"] = [{
        "clinical_question": "Claim support", "option_ids": [], "component_names": [],
        "evidence_ids": ["ph_1"], "support": "direct", "patient_applicability": "Applicable",
        "limitations_and_next_step": "None",
    }]
    disclosure = ("Withdraw ph_1 because unsupported; remaining limitation: direct evidence "
                  "is required" + next_step + ".")
    merged, _ = apply_stable_pharmacy_revision(
        record, _patch(
            withdraw_claim_ids=["ph_1"], withdrawal_disclosure=disclosure,
            evidence_support_matrix=[]), [_task("ph_1")])

    with pytest.raises(ValueError, match="withdrawal_disclosure_must_remain_visible:ph_1"):
        apply_stable_pharmacy_revision(
            {**record, "output": merged},
            _patch(limitations="Withdraw ph_1; remaining limitation: direct evidence is required"
                   + next_step + "."), [_task("limitations")])



def test_same_named_claim_cannot_hide_withdrawn_obligation_disclosure():
    record, hydration_context = _hydratable_record()
    drafts = [{key: deepcopy(value) for key, value in row.items() if key in {
        "obligation_id", "option_ids", "drug_or_regimen", "purpose", "explanation",
    }} for row in record["output"]["pharmacy_assessment"]["evidence_obligations"]]
    drafts[1]["obligation_id"] = "ph_1"
    drafts[1]["drug_or_regimen"] = "not_a_source_component"
    record["output"]["pharmacy_assessment"]["evidence_obligations"] = deepcopy(drafts)
    disclosure = ("Withdraw ph_1; remaining limitation: direct evidence is required; "
                  "next step: reassess.")
    task = _task("evidence_obligations")
    merged, _ = apply_stable_pharmacy_revision(
        record, _patch(evidence_obligations=[drafts[0]], limitations=disclosure),
        [task], hydration_context=hydration_context)
    assert [row["claim_id"] for row in merged["pharmacy_citations"]] == ["ph_1"]

    with pytest.raises(ValueError, match="withdrawal_disclosure_must_remain_visible:ph_1"):
        apply_stable_pharmacy_revision(
            {**record, "output": merged}, _patch(limitations="Unrelated updated limitation."),
            [task], hydration_context=hydration_context)



@pytest.mark.parametrize("replacement", [
    "Withdraw ph_1; remaining limitation: direct evidence is required; next step: reassess.",
    "Unrelated updated limitation.",
])
def test_same_named_obligation_cannot_hide_withdrawn_claim_disclosure(replacement):
    record, _ = _hydratable_record()
    record["output"]["pharmacy_assessment"]["evidence_obligations"][1][
        "obligation_id"] = "ph_1"
    record["output"]["pharmacy_assessment"]["evidence_support_matrix"] = [{
        "clinical_question": "Claim support", "option_ids": [], "component_names": [],
        "evidence_ids": ["ph_1"], "support": "direct", "patient_applicability": "Applicable",
        "limitations_and_next_step": "None",
    }]
    disclosure = ("Withdraw ph_1 because unsupported; remaining limitation: direct evidence "
                  "is required; next step: reassess.")
    merged, _ = apply_stable_pharmacy_revision(
        record, _patch(
            withdraw_claim_ids=["ph_1"], withdrawal_disclosure=disclosure,
            evidence_support_matrix=[]), [_task("ph_1")])
    assert [row["obligation_id"] for row in merged["pharmacy_assessment"][
        "evidence_obligations"]] == ["OB-1", "ph_1"]

    with pytest.raises(ValueError, match="withdrawal_disclosure_must_remain_visible:ph_1"):
        apply_stable_pharmacy_revision(
            {**record, "output": merged}, _patch(limitations=replacement),
            [_task("limitations")])
