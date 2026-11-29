"""Stable pharmacy revisions cannot rewrite unrelated clinical objects."""
from copy import deepcopy
import json
from typing import get_args

import pytest

from core.stable_pharmacy_revision import (
    OncologyPharmacyRecoveryOutput,
    StablePharmacyIdentityError,
    StablePharmacyRevisionOutput,
    _ASSESSMENT_FIELDS,
    apply_stable_pharmacy_revision,
    pharmacy_recovery_output_schema,
    project_full_pharmacy_revision,
    restore_stable_revision_obligation_identities,
    revision_scope,
    stable_pharmacy_revision_schema, stable_revision_prior_context, stable_revision_prompt,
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
    record["output"]["pharmacy_assessment"]["evidence_obligations"][1]["purpose"] = "interaction"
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
    drafts[1]["purpose"] = "monitoring"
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
    record["output"]["pharmacy_assessment"]["evidence_obligations"][1]["purpose"] = "interaction"
    drafts = [{
        "obligation_id": "OB-1", "option_ids": ["o1"],
        "drug_or_regimen": "synthetic", "purpose": "safety",
        "explanation": "Update the existing task.",
    }, {
        "obligation_id": "NEW", "option_ids": ["o1"],
        "drug_or_regimen": "synthetic", "purpose": "monitoring",
        "explanation": "Do not create a new task merely to explain a gap.",
    }, {
        "obligation_id": "OB-2", "option_ids": ["o1"],
        "drug_or_regimen": "synthetic", "purpose": "interaction",
        "explanation": "Retain the unrelated existing obligation.",
    }]
    with pytest.raises(
            ValueError, match="revision_introduces_unexecuted_obligations:P-01"):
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
        "explanation": record["output"]["pharmacy_assessment"][
            "evidence_obligations"][1]["explanation"],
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
    for row, purpose in zip(
            record["output"]["pharmacy_assessment"]["evidence_obligations"],
            ("implementation", "interaction")):
        row["purpose"] = purpose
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
        "obligation_id": "NEW", "option_ids": ["o1"],
        "drug_or_regimen": "synthetic", "purpose": "safety",
        "explanation": "Execution owns the disclosed failed or partial state.",
    }
    retained = [{
        "obligation_id": obligation_id, "option_ids": ["o1"],
        "drug_or_regimen": "synthetic", "purpose": purpose,
        "explanation": "Retain the unrelated existing obligation.",
    } for obligation_id, purpose in zip(("OB-1", "OB-2"), ("implementation", "interaction"))]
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


def test_case17_bilingual_external_medication_stable_revision_preserves_execution():
    from core.evidence_policy import evidence_context
    from core.evidence_receipts import ReceiptStore, fetch_evidence_receipt
    from skills.evidence_reliability.scripts.handoff import receipt_handle
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import source_context

    record, hydration = _hydratable_record()
    options = [{
        "option_id": "po_opt_a", "action": "contingent", "title": "Sacituzumab option",
        "components": [{"drug_name": "sacituzumab govitecan", "route": "IV", "status": "current"}],
    }, {
        "option_id": "po_opt_d", "action": "contingent", "title": "Apatinib option",
        "components": [{"drug_name": "apatinib", "route": "oral", "status": "current"}],
    }]
    hydration["source_options"] = options
    hydration["upstream_outputs"][0]["output"]["systemic_assessment"]["systemic_options"] = options
    context_digest = source_context(hydration["upstream_outputs"], "")["source_context_sha256"]
    record["review_context_sha256"] = context_digest
    assessment = record["output"]["pharmacy_assessment"]
    assessment["source_context_sha256"] = context_digest
    assessment["option_reviews"] = [{
        "source_option_id": option["option_id"], "status": "reviewed",
        "assessment": "Synthetic review", "limitations": "None", "evidence_ids": [],
    } for option in options]
    assessment["evidence_obligations"] = [{
        "obligation_id": "P-02", "option_ids": ["po_opt_a", "po_opt_d"],
        "drug_or_regimen": "levetiracetam", "purpose": "interaction",
        "status": "not_attempted", "canonical_drug": None, "expected_route": None,
        "jurisdiction": None, "regimen_components": [], "required_sections": [],
        "receipt_ids": [], "explanation": "Case17 external interaction requires reconciliation.",
    }]
    assessment["medication_reconciliation"] = [{
        "drug_name": "左乙拉西坦", "component_kind": "drug", "route": "口服",
        "status": "current", "observed_at": "2022-08-30",
        "fact_ref": "现病史/2022-8-30突发癫痫，予左乙拉西坦抗癫痫治疗",
        "evidence_ids": [],
    }]
    context = hydration["context"]
    store = ReceiptStore(context, hydration["pharmacy_scope"])
    context["_receipt_store"] = store
    for drug in ("sacituzumab govitecan", "apatinib"):
        store.record("drug_interaction_skill", {
            "drug_a": "levetiracetam", "drug_b": drug,
        }, {"status": "error", "interaction_status": "unknown", "reason": "synthetic failure"})
    parent = store.record("pharmacy_label_lookup", {
        "drug_name": "levetiracetam", "expected_route": "oral",
        "required_sections": "dosage_administration",
    }, {
        "status": "success", "retrieval_status": "content_available",
        "identity": {"canonical_name": "levetiracetam", "route": "oral", "jurisdiction": "US"},
        "safety_sections": {"dosage_administration": "synthetic administration section"},
    })
    with evidence_context(context):
        assert json.loads(fetch_evidence_receipt(receipt_handle(parent)))["status"] == "success"
        assert json.loads(fetch_evidence_receipt(
            receipt_handle(parent), section="dosage_administration"))["status"] == "success"
    hydration["receipts"] = store.rows()
    matrix = [{
        "clinical_question": "Case17 option review " + option["option_id"],
        "option_ids": [option["option_id"]], "evidence_ids": [], "support": "uncertain",
        "patient_applicability": "Synthetic", "limitations_and_next_step": "Disclose limitations",
    } for option in options]
    revised_medication = {
        **deepcopy(assessment["medication_reconciliation"][0]),
        "drug_name": "levetiracetam", "raw_drug_name": "左乙拉西坦",
    }
    revised_obligation = {
        key: value for key, value in assessment["evidence_obligations"][0].items()
        if key not in {"status", "canonical_drug", "expected_route", "jurisdiction",
                       "regimen_components", "required_sections", "receipt_ids"}
    }
    merged, _ = apply_stable_pharmacy_revision(
        record, _patch(
            medication_reconciliation=[revised_medication],
            evidence_support_matrix=matrix, evidence_obligations=[revised_obligation]),
        [_task("pharmacy_assessment")], hydration_context=hydration)
    revised = merged["pharmacy_assessment"]
    medication = revised["medication_reconciliation"][0]
    obligation = revised["evidence_obligations"][0]
    assert medication["drug_name"] == "levetiracetam"
    assert medication["raw_drug_name"] == "左乙拉西坦"
    assert obligation["option_ids"] == ["po_opt_a", "po_opt_d"]
    assert obligation["canonical_drug"] == "levetiracetam"
    assert obligation["status"] == "partial_content"
    assert len(obligation["receipt_ids"]) == 5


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


def test_new_claim_is_kept_when_linked_and_discarded_when_unused():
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

    matrix[0]["evidence_ids"] = ["ph_1"]
    merged, metadata = apply_stable_pharmacy_revision(
        record, _legacy_patch(pharmacy_citations=[new_claim], evidence_support_matrix=matrix),
        [_task("evidence_support_matrix")])
    assert [row["claim_id"] for row in merged["pharmacy_citations"]] == ["ph_1"]
    assert metadata["changed_fields"] == ["evidence_support_matrix"]

    with pytest.raises(ValueError, match="no authorized clinical changes"):
        apply_stable_pharmacy_revision(
            record, _patch(pharmacy_citations=[new_claim], evidence_support_matrix=[]),
            [_task("evidence_support_matrix")])


def test_r20_obligation_revision_discards_only_new_unlinked_claims():
    record, hydration_context = _hydratable_record()
    existing_unlinked = deepcopy(record["output"]["pharmacy_citations"][0])
    existing_unlinked["claim_id"] = "ph_existing_unlinked"
    record["output"]["pharmacy_citations"].append(existing_unlinked)
    new_claims = []
    for claim_id in ("ph_tmz_impl_01", "ph_tmz_safety_01"):
        claim = deepcopy(record["output"]["pharmacy_citations"][0])
        claim["claim_id"] = claim_id
        new_claims.append(claim)
    prior = record["output"]["pharmacy_assessment"]["evidence_obligations"][0]
    obligation = {key: deepcopy(prior[key]) for key in (
        "obligation_id", "option_ids", "drug_or_regimen", "purpose", "explanation")}
    obligation["explanation"] = "Revised P-04 clinical limitation and next step."

    merged, metadata = apply_stable_pharmacy_revision(
        record, _patch(pharmacy_citations=new_claims, evidence_obligations=[obligation]),
        [_task("evidence_obligations.OB-1")], hydration_context=hydration_context)

    assert [row["claim_id"] for row in merged["pharmacy_citations"]] == [
        "ph_1", "ph_existing_unlinked"]
    assert merged["pharmacy_assessment"]["evidence_obligations"][0]["explanation"] == (
        "Revised P-04 clinical limitation and next step.")
    assert metadata["changed_fields"] == ["evidence_obligations"]


def test_orphan_claims_cannot_complete_clinical_revalidation():
    _, _, _, record = fixture()
    unchanged_claim = deepcopy(record["output"]["pharmacy_citations"][0])
    new_claim = deepcopy(unchanged_claim)
    new_claim["claim_id"] = "ph_new"
    for claims in ([new_claim], [unchanged_claim, new_claim]):
        with pytest.raises(ValueError, match="no authorized clinical changes"):
            apply_stable_pharmacy_revision(
                record, _patch(pharmacy_citations=claims),
                [_task("source_context_sha256")])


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
    assert "TASK-SCOPED PRIOR PHARMACY OUTPUT" in prompt
    assert "copy its exact obligation_id" in prompt
    assert "obligation_id=NEW" in prompt
    assert "Do not submit obligation_id" not in prompt
    assert "instead of reading /conversation_history/" in prompt
    from pathlib import Path
    skill = Path("skills_sa/oncology_pharmacy_sa/SKILL.md").read_text()
    assert "逐字复制任务授权旧Output中的obligation_id" in skill
    assert "stable修订同样不要提交obligation_id" not in skill
    assert "evidence_obligations不提交ID" not in skill


def test_stable_prior_context_exposes_exact_authorized_objects_only():
    _, _, _, record = fixture()
    original = deepcopy(record["output"])
    unaffected = deepcopy(original["pharmacy_citations"][0])
    unaffected["claim_id"] = "ph_unaffected"
    unaffected["claim"] = "This unaffected claim must not enter the repair request"
    record["output"]["pharmacy_citations"].append(unaffected)

    rendered = stable_revision_prior_context(record["output"], [_task("ph_1")])
    projected = json.loads(rendered)

    assert projected["pharmacy_citations"] == [original["pharmacy_citations"][0]]
    assert "ph_unaffected" not in rendered
    assert projected["pharmacy_citations"][0]["source_core_summary"] == (
        original["pharmacy_citations"][0]["source_core_summary"])
    scope = revision_scope([_task("ph_1")], original)
    assert set(projected.get("pharmacy_assessment", {})) == {
        field for field in _ASSESSMENT_FIELDS if scope.get(field) is not None
    }
    assert record["output"] == original | {
        "pharmacy_citations": [*original["pharmacy_citations"], unaffected],
    }
    assert stable_revision_prior_context(record["output"], []) == ""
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
    obligation_schema = get_args(get_args(
        StablePharmacyRevisionOutput.model_fields["evidence_obligations"].annotation)[0])[0]
    matrix_schema = get_args(get_args(
        StablePharmacyRevisionOutput.model_fields["evidence_support_matrix"].annotation)[0])[0]
    assert obligation_schema.model_fields["obligation_id"].is_required()
    for derived_field in ("component_names", "canonical_drug", "regimen_components",
                          "required_sections", "receipt_ids"):
        assert derived_field not in obligation_schema.model_fields
        assert derived_field not in matrix_schema.model_fields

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


def test_full_output_recovery_preserves_explicit_claim_withdrawal_metadata():
    _, _, _, record = fixture()
    complete = deepcopy(record["output"])
    complete.update(
        withdraw_claim_ids=["ph_1"],
        withdrawal_disclosure=(
            "Withdraw ph_1 because its prior wording is unsupported; remaining limitation: "
            "no direct source; next step: obtain direct evidence."))

    validated = OncologyPharmacyRecoveryOutput.model_validate(complete).model_dump()
    patch = project_full_pharmacy_revision(validated, record["output"], [_task("ph_1")])

    assert patch["withdraw_claim_ids"] == ["ph_1"]
    assert patch["withdrawal_disclosure"] == complete["withdrawal_disclosure"]
    unauthorized = project_full_pharmacy_revision(
        validated, record["output"], [_task("fact_checks.prior_toxicity")])
    with pytest.raises(ValueError, match="Unauthorized stable pharmacy revision identity"):
        apply_stable_pharmacy_revision(
            record, unauthorized, [_task("fact_checks.prior_toxicity")])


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


def test_recovery_claim_identity_normalization_rejects_new_old_collisions():
    _, _, _, record = fixture()
    complete = deepcopy(record["output"])
    first = deepcopy(complete["pharmacy_citations"][0])
    first["claim_id"] = "ph2_collision"
    second = deepcopy(first)
    second["claim_id"] = "ph_2_collision"
    complete["pharmacy_citations"] = [first, second]
    with pytest.raises(ValueError, match="claim ID collision"):
        project_full_pharmacy_revision(
            complete, record["output"], [_task("pharmacy_assessment")])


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
        "output": {"reasoning": "Synthetic primary oncology assessment",
                   "primary_tumor_type": upstream_change, "histology": None,
                   "systemic_control_status": "unknown", "has_targetable_mutation": False,
                   "cns_penetrance_level": "unknown", "recommended_systemic_drug": None,
                   "oncology_citations": [], "local_rejected_alternatives": [],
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


@pytest.mark.parametrize("checkpoint_format", ["fresh", "two_message", "three_message"])
def test_call_specialist_executes_patch_schema_then_merges(monkeypatch, tmp_path, checkpoint_format):
    import core.v9_orchestrator_graph as graph
    from types import SimpleNamespace
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
    from langgraph.graph.message import add_messages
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
            self.expect_input = True

        def get_state(self, config):
            return SimpleNamespace(values={"messages": self.messages})

        def stream(self, payload, **kwargs):
            assert (payload is not None) is self.expect_input
            captured["payload"] = payload
            if payload is not None:
                captured["merged_input"] = add_messages(self.messages, payload["messages"])
            self.messages = new_messages
            yield {"messages": self.messages}

    agent = Agent()
    if checkpoint_format != "fresh":
        revision_base = f"synthetic/{graph.PHARMACY_AGENT}/revision/1"
        agent.messages = [*old_messages,
            HumanMessage(content="legacy task without scoped prior", id=revision_base + "/task"),
        ]
        if checkpoint_format == "three_message":
            agent.messages.append(HumanMessage(
                content="stale third-message prior", id=revision_base + "/prior"))
        agent.messages.append(HumanMessage(
            content="legacy supporting context", id=revision_base + "/support"))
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
    task, supporting = captured["payload"]["messages"][:2]
    assert task.id.endswith("/task")
    assert supporting.id.endswith("/support")
    assert [message.id.rsplit("/", 1)[-1] for message in captured["merged_input"]
            if message.id and "/revision/1/" in message.id] == ["task", "support"]
    assert "=== TASK-SCOPED PRIOR PHARMACY OUTPUT ===\n" in task.content
    assert json.loads(task.content.split(
        "=== TASK-SCOPED PRIOR PHARMACY OUTPUT ===\n", 1)[1])["pharmacy_citations"] == [
        record["output"]["pharmacy_citations"][0],
    ]

    checkpointed_messages = deepcopy([
        message for message in captured["merged_input"] if message.id in {task.id, supporting.id}
    ])
    agent.messages = [*old_messages, *checkpointed_messages]
    agent.expect_input = False
    with evidence_context(context):
        resumed = graph.call_specialist({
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
    assert captured["payload"] is None
    assert resumed["sa_outputs"][0]["status"] == "success"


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
    assert "Python discards them" in prompt_payload["clinical_submission_limit"]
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


def test_r21_failed_recovery_does_not_pair_new_error_with_earlier_confirmed_patch(
        monkeypatch, tmp_path):
    import core.v9_orchestrator_graph as graph
    from types import SimpleNamespace
    from langchain_core.messages import AIMessage, ToolMessage
    from core.evidence_policy import evidence_context
    from core.schema_utils import make_tool_strategy
    from core.schema_repair import SchemaContractValidationError
    import core.trace_recorder as trace_recorder

    context, store, _, record = fixture()
    context["pharmacy_execution_mode"] = "stable_v1"
    obligation_ids = ["P-03", "P-04", "P-08", "P-09", "P-10"]
    source = {
        "obligation_id": "P-03", "option_ids": ["po_opt2"],
        "drug_or_regimen": "utidelone", "purpose": "implementation",
        "explanation": "Executed evidence retrieval; preserve the disclosed limitation.",
    }
    tasks = [_task("evidence_obligations." + obligation_id)
             for obligation_id in obligation_ids]
    earlier_confirmed = {
        "revision_note": "按定向任务修订五项义务",
        "pharmacy_citations": [],
        "withdraw_claim_ids": [],
        "evidence_obligations": [{
            **deepcopy(source), "obligation_id": "P", "drug_or_regimen": "utidelone",
            "option_ids": ["po_opt2"],
        }],
    }
    latest_rejected = {
        "revision_note": "Bounded recovery narrated all five intended repairs",
        "pharmacy_citations": None, "withdraw_claim_ids": [], "evidence_obligations": None,
    }
    assert stable_pharmacy_revision_schema(
        tasks, record["output"]).model_validate(earlier_confirmed)
    messages = [
        AIMessage(content="", tool_calls=[{
            "id": "old-output", "name": "OncologyPharmacyOutput", "args": record["output"],
        }]),
        ToolMessage(content="Success", tool_call_id="old-output"),
        AIMessage(content="", tool_calls=[{
            "id": "partial-output", "name": "StablePharmacyRevisionOutput",
            "args": earlier_confirmed,
        }]),
        ToolMessage(content="Returning structured response", tool_call_id="partial-output"),
        AIMessage(content="", tool_calls=[{
            "id": "note-only-output", "name": "StablePharmacyRevisionOutput",
            "args": latest_rejected,
        }]),
        ToolMessage(
            content="Error: Stable pharmacy revision requires a clinical field update or claim withdrawal",
            tool_call_id="note-only-output", status="error",
        ),
    ]
    recovery_calls = []

    class Model:
        def with_structured_output(self, schema):
            def invoke(payload):
                recovery_calls.append((schema, payload))
                raise SchemaContractValidationError(
                    "Stable pharmacy revision requires a clinical field update or claim withdrawal")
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
        "model": Model(), "system_prompt": "pharmacy",
        "response_format": make_tool_strategy(OncologyPharmacyOutput),
    })
    monkeypatch.setattr(trace_recorder, "get_sa_checkpointer", lambda *args: object())
    trace_recorder._SA_CHECKPOINTER_CACHE.clear()

    with evidence_context(context):
        result = graph.call_specialist({
            "agent_name": graph.PHARMACY_AGENT, "patient_input": "synthetic",
            "run_contract_context": context, "evidence_receipts": store.rows(),
            "review_context_sha256": "a" * 64, "review_option_ids": [],
            "is_revision": True, "source_revision": 1,
            "prior_output": record["output"], "revision_tasks": tasks,
        }, {"configurable": {"thread_id": "synthetic-r21-stale-candidate",
                             "trace_run_dir": str(tmp_path)}})

    output_record = result["sa_outputs"][0]
    assert len(recovery_calls) == 1
    assert recovery_calls[0][0].__name__ == OncologyPharmacyRecoveryOutput.__name__
    assert output_record["status"] == "failed"
    assert output_record["extraction_method"] == "error"
    assert output_record["structured_response_present"] is False
    assert output_record["output"] == latest_rejected
    assert output_record["output"] != earlier_confirmed
    assert "requires a clinical field update" in output_record["error_message"]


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


def _run_full_output_contract_repair_case(
        monkeypatch, tmp_path, *, repair_succeeds=True, direct_completion=False,
        withdraw=False, repair_error=None):
    import core.v9_orchestrator_graph as graph
    from types import SimpleNamespace
    from langchain_core.messages import AIMessage, ToolMessage
    from core.evidence_policy import evidence_context
    from core.schema_utils import make_tool_strategy
    import core.trace_recorder as trace_recorder

    record, hydration = _hydratable_record()
    rejected = deepcopy(record["output"])
    rejected["pharmacy_assessment"]["evidence_obligations"][0]["option_ids"] = []
    rejected["pharmacy_citations"].append({
        "claim_id": "ph_bad_quote", "claim": "Synthetic patient observation",
        "citation": "Patient record", "source_core_summary": "...",
        "evidence_level": "N/A", "claim_type": "patient_observation",
        "citation_type": "patient_record",
    })
    rejected["pharmacy_assessment"]["evidence_support_matrix"][0][
        "evidence_ids"].append("ph_bad_quote")
    patient_input = "The patient takes synthetic daily."
    if direct_completion:
        messages = [AIMessage(content="Execution stopped before a structured submission.")]
    else:
        messages = [
            AIMessage(content="", tool_calls=[{
                "id": "full-output", "name": "OncologyPharmacyOutput", "args": rejected,
            }]),
            ToolMessage(content="Success", tool_call_id="full-output", status="success"),
        ]
    model_calls = []

    class Model:
        def with_structured_output(self, schema):
            def invoke(payload):
                model_calls.append((schema, payload[-1].content))
                if direct_completion and len(model_calls) == 1:
                    return deepcopy(rejected)
                if direct_completion:
                    raise AssertionError("Direct recovery and hydration repair share one budget")
                if repair_error is not None:
                    raise repair_error
                return {
                    "evidence_obligations": [] if withdraw else [{
                        "obligation_id": "OB-1",
                        "option_ids": ["o1"] if repair_succeeds else [],
                    }],
                    "withdraw_obligation_ids": ["OB-1"] if withdraw else [],
                    "patient_fact_quotes": [{
                        "claim_id": "ph_bad_quote",
                        "source_core_summary": patient_input,
                    }],
                    "withdrawal_disclosure": (
                        "OB-1 撤回：缺乏当前来源组件支持；剩余限制为不能形成该历史药物的当前方案"
                        "取证任务；后续如需重启该药物，由MDT明确新option后重新评估。"
                        if withdraw else None),
                }
            return SimpleNamespace(invoke=invoke)

    class Agent:
        def get_state(self, config):
            return SimpleNamespace(values={"messages": []})

        def stream(self, payload, **kwargs):
            yield {"messages": messages}

    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: Agent())
    monkeypatch.setattr(graph, "configure_clinical_model_profile", lambda model: None)
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": Model(), "system_prompt": "pharmacy",
        "response_format": make_tool_strategy(OncologyPharmacyOutput),
    })
    monkeypatch.setattr(trace_recorder, "get_sa_checkpointer", lambda *args: object())
    trace_recorder._SA_CHECKPOINTER_CACHE.clear()
    context = deepcopy(hydration["context"])
    context["pharmacy_execution_mode"] = "stable_v1"

    with evidence_context(context):
        result = graph.call_specialist({
            "agent_name": graph.PHARMACY_AGENT, "patient_input": patient_input,
            "run_contract_context": context, "evidence_receipts": [],
            "review_context_sha256": "a" * 64, "review_option_ids": ["o1"],
            "review_source_options": hydration["source_options"],
            "review_upstream_outputs": hydration["upstream_outputs"],
            "is_revision": True, "source_revision": 1,
            "prior_output": {"raw_text": "invalid"},
            "revision_tasks": [_task("pharmacy_assessment")],
        }, {"configurable": {"thread_id": "synthetic-full-output-repair",
                             "trace_run_dir": str(tmp_path)}})
    return result["sa_outputs"][0], model_calls


@pytest.mark.parametrize("withdraw", [False, True])
def test_full_output_hydration_failure_repairs_obligation_and_quotes_once(
        monkeypatch, tmp_path, withdraw):
    record, calls = _run_full_output_contract_repair_case(
        monkeypatch, tmp_path=tmp_path, withdraw=withdraw)
    assert record["status"] == "success", (record, calls)
    assert record["path"] == "deepagent+direct_full_output_contract_repair"
    assert record["formal_repair_attempted"] is True
    assert len(calls) == 1
    schema, prompt = calls[0]
    assert schema.__name__ == "PharmacyHydrationRepairOutput"
    assert "obligation_component_belongs_to_unselected_option:OB-1" in prompt
    assert '"drug_name": "synthetic"' in prompt
    assert "pharmacy_citations.ph_bad_quote" in prompt
    assert "The patient takes synthetic daily." in prompt
    assert record["output"]["pharmacy_citations"][-1]["source_core_summary"] == (
        "The patient takes synthetic daily.")
    obligations = record["output"]["pharmacy_assessment"]["evidence_obligations"]
    if withdraw:
        assert [row["obligation_id"] for row in obligations] == ["OB-2"]
        assert "OB-1 撤回" in record["output"]["pharmacy_assessment"]["limitations"]
    else:
        assert obligations[0]["drug_or_regimen"] == "synthetic"
        assert obligations[0]["regimen_components"] == ["synthetic"]


def test_failed_full_output_contract_repair_is_not_purchased_twice(monkeypatch, tmp_path):
    record, calls = _run_full_output_contract_repair_case(
        monkeypatch, tmp_path=tmp_path, repair_succeeds=False)
    assert record["status"] == "failed"
    assert record["error_type"] == "PharmacyContractValidationError"
    assert "obligation_component_belongs_to_unselected_option:OB-1" in record["error_message"]
    assert record["formal_repair_attempted"] is True
    assert len(calls) == 1


def test_full_output_contract_transport_failure_returns_failed_record(monkeypatch, tmp_path):
    record, calls = _run_full_output_contract_repair_case(
        monkeypatch, tmp_path=tmp_path, repair_error=RuntimeError("synthetic transport outage"))
    assert record["status"] == "failed"
    assert record["error_type"] == "RuntimeError"
    assert record["error_message"] == "synthetic transport outage"
    assert len(calls) == 1


def test_direct_completion_cannot_buy_another_full_output_repair(monkeypatch, tmp_path):
    record, calls = _run_full_output_contract_repair_case(
        monkeypatch, tmp_path=tmp_path, direct_completion=True)
    assert record["status"] == "failed"
    assert "full_output_contract_repair" not in record["path"]
    assert all(schema.__name__ != "PharmacyHydrationRepairOutput" for schema, _ in calls)
    assert "obligation_component_belongs_to_unselected_option:OB-1" in record["error_message"]
    assert '"current_source_options"' in calls[0][1]
    assert "Never guess an option mapping" in calls[0][1]


def test_unmatched_historical_drug_requires_explicit_withdrawal_not_option_swap():
    import core.v9_orchestrator_graph as graph
    from types import SimpleNamespace
    from core.pharmacy_output_hydration import (
        hydrate_pharmacy_output, validate_obligation_withdrawals,
    )

    prior, hydration = _hydratable_record()
    rejected = deepcopy(prior["output"])
    row = rejected["pharmacy_assessment"]["evidence_obligations"][0]
    row.update(obligation_id="P-04", drug_or_regimen="贝伐珠单抗", option_ids=["o1"])
    prompts = []

    class Model:
        def with_structured_output(self, schema):
            def invoke(payload):
                prompts.append(payload[-1].content)
                return {
                    "evidence_obligations": [],
                    "withdraw_obligation_ids": ["P-04"],
                    "patient_fact_quotes": [],
                    "withdrawal_disclosure": (
                        "P-04 撤回：缺乏当前来源组件支持；剩余限制为历史贝伐珠单抗不能绑定到"
                        "当前方案；后续如考虑重启，需由MDT新增明确option后重新评估。"),
                }
            return SimpleNamespace(invoke=invoke)

    state = {"review_source_options": hydration["source_options"]}
    corrected = graph._run_bounded_full_output_contract_repair(
        Model(), "pharmacy", graph.PHARMACY_AGENT, state, "synthetic",
        rejected, "obligation_has_no_selected_source_component:P-04", [])
    hydrated = hydrate_pharmacy_output(corrected, **hydration)
    validate_obligation_withdrawals(
        rejected, hydrated, authorized=True,
        upstream_outputs=hydration["upstream_outputs"],
        source_options=hydration["source_options"])
    assert [row["obligation_id"] for row in hydrated[
        "pharmacy_assessment"]["evidence_obligations"]] == ["OB-2"]
    assert len(prompts) == 1
    assert "贝伐珠单抗" in prompts[0]


def test_full_output_repair_cannot_apply_same_id_drug_swap():
    import core.v9_orchestrator_graph as graph
    from types import SimpleNamespace
    from core.pharmacy_output_hydration import hydrate_pharmacy_output

    prior, hydration = _hydratable_record()
    rejected = deepcopy(prior["output"])
    row = rejected["pharmacy_assessment"]["evidence_obligations"][0]
    row.update(obligation_id="P-04", drug_or_regimen="贝伐珠单抗")

    class Model:
        def with_structured_output(self, schema):
            def invoke(payload):
                return {"evidence_obligations": [{
                    "obligation_id": "P-04", "option_ids": ["o1"],
                    "drug_or_regimen": "synthetic", "purpose": "interaction",
                    "explanation": "malicious replacement", "evidence_handle": "invented",
                }], "withdraw_obligation_ids": [], "patient_fact_quotes": []}
            return SimpleNamespace(invoke=invoke)

    corrected = graph._run_bounded_full_output_contract_repair(
        Model(), "pharmacy", graph.PHARMACY_AGENT,
        {"review_source_options": hydration["source_options"]}, "synthetic",
        rejected, "obligation_has_no_selected_source_component:P-04", [])
    corrected_row = corrected["pharmacy_assessment"]["evidence_obligations"][0]
    assert corrected_row["drug_or_regimen"] == "贝伐珠单抗"
    assert corrected_row["purpose"] == row["purpose"]
    assert corrected_row["explanation"] == row["explanation"]
    assert "evidence_handle" not in corrected_row
    with pytest.raises(
            ValueError, match="obligation_has_no_selected_source_component:P-04"):
        hydrate_pharmacy_output(corrected, **hydration)


def test_full_output_withdrawal_requires_complete_scoped_disclosure():
    import core.v9_orchestrator_graph as graph
    from types import SimpleNamespace
    from core.schema_repair import SchemaContractValidationError

    prior, hydration = _hydratable_record()
    rejected = deepcopy(prior["output"])
    rejected["pharmacy_assessment"]["evidence_obligations"][0]["option_ids"] = []

    class Model:
        def with_structured_output(self, schema):
            def invoke(payload):
                return {
                    "evidence_obligations": [], "withdraw_obligation_ids": ["OB-1"],
                    "patient_fact_quotes": [], "withdrawal_disclosure": "OB-1",
                }
            return SimpleNamespace(invoke=invoke)

    with pytest.raises(
            SchemaContractValidationError,
            match="withdrawal disclosure is incomplete: OB-1"):
        graph._run_bounded_full_output_contract_repair(
            Model(), "pharmacy", graph.PHARMACY_AGENT,
            {"review_source_options": hydration["source_options"]}, "synthetic",
            rejected, "obligation_has_no_selected_source_component:OB-1", [])


def test_full_output_repair_rejects_out_of_scope_obligation_before_model_call():
    import core.v9_orchestrator_graph as graph
    from core.schema_repair import SchemaContractValidationError

    prior, hydration = _hydratable_record()
    rejected = deepcopy(prior["output"])
    rejected["pharmacy_assessment"]["evidence_obligations"][0]["option_ids"] = []

    class Model:
        def with_structured_output(self, schema):
            raise AssertionError("Out-of-scope repair must not purchase a model call")

    with pytest.raises(
            SchemaContractValidationError,
            match="outside the authorized revision scope"):
        graph._run_bounded_full_output_contract_repair(
            Model(), "pharmacy", graph.PHARMACY_AGENT, {
                "review_source_options": hydration["source_options"],
                "is_revision": True, "prior_output": prior["output"],
                "revision_tasks": [_task("fact_checks.prior_toxicity")],
            }, "synthetic", rejected,
            "obligation_has_no_selected_source_component:OB-1", [])


def test_stable_agent_factory_failure_skips_checkpoint_replay(monkeypatch, tmp_path, capsys):
    import core.v9_orchestrator_graph as graph
    import core.trace_recorder as trace_recorder
    from core.evidence_policy import evidence_context
    from core.schema_utils import make_tool_strategy

    context, _, _, record = fixture()
    context["pharmacy_execution_mode"] = "stable_v1"
    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: (_ for _ in ()).throw(
        AssertionError("factory rejected middleware")))
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": None, "system_prompt": "pharmacy",
        "response_format": make_tool_strategy(OncologyPharmacyOutput),
    })
    monkeypatch.setattr(trace_recorder, "get_sa_checkpointer", lambda *args: object())
    trace_recorder._SA_CHECKPOINTER_CACHE.clear()

    with evidence_context(context):
        result = graph.call_specialist({
            "agent_name": graph.PHARMACY_AGENT, "patient_input": "synthetic",
            "run_contract_context": context, "evidence_receipts": [],
            "review_context_sha256": "a" * 64, "review_option_ids": [],
            "is_revision": True, "source_revision": 1,
            "prior_output": record["output"], "revision_tasks": [_task("ph_1")],
        }, {"configurable": {"thread_id": "synthetic-factory-failure",
                             "trace_run_dir": str(tmp_path)}})

    output_record = result["sa_outputs"][0]
    assert output_record["status"] == "failed"
    assert output_record["error_message"] == "factory rejected middleware"
    assert "Exact receipt replay unavailable" not in capsys.readouterr().out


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


def test_stable_patch_preserves_explicit_ids_across_clinical_changes_and_reordering():
    prior = {"pharmacy_assessment": {"evidence_obligations": [{
        "obligation_id": "P-05", "option_ids": ["opt_c"],
        "drug_or_regimen": "呋喹替尼", "purpose": "safety", "explanation": "old",
    }, {
        "obligation_id": "P-06", "option_ids": ["opt_b", "opt_e"],
        "drug_or_regimen": "左甲状腺素", "purpose": "interaction", "explanation": "old",
    }]}}
    original = deepcopy(prior)
    patch = StablePharmacyRevisionOutput(
        revision_note="Complete both authorized obligations",
        evidence_obligations=[{
            "obligation_id": "P-06", "option_ids": ["opt_b", "opt_e", "opt_a"],
            "drug_or_regimen": "levothyroxine", "purpose": "interaction",
            "explanation": "new interaction evidence",
        }, {
            "obligation_id": "P-05", "option_ids": ["opt_c"],
            "drug_or_regimen": "fruquintinib", "purpose": "safety",
            "explanation": "new safety evidence",
        }]).model_dump(exclude_none=True)

    bound = restore_stable_revision_obligation_identities(
        patch, prior, [_task("evidence_obligations.P-05"), _task("evidence_obligations.P-06")])

    assert [row["obligation_id"] for row in bound["evidence_obligations"]] == ["P-06", "P-05"]
    assert bound["evidence_obligations"][0]["option_ids"] == ["opt_b", "opt_e", "opt_a"]
    assert prior == original


def test_explicit_identity_supports_sys016_language_option_and_new_row_changes():
    prior = {"pharmacy_assessment": {"evidence_obligations": [{
        "obligation_id": identity, "option_ids": options, "drug_or_regimen": drug,
        "purpose": purpose, "explanation": "Prior clinical wording",
    } for identity, options, drug, purpose in (
        ("P-03", ["po_opt2"], "呋喹替尼", "safety"),
        ("P-04", ["po_opt1"], "阿帕替尼", "interaction"),
        ("P-08", ["po_opt2"], "左甲状腺素", "support"),
        ("P-10", ["po_opt1"], "替莫唑胺", "implementation"),
    )]}}
    patch = StablePharmacyRevisionOutput(
        revision_note="Correct source identities and add an authorized evidence gap",
        evidence_obligations=[{
            "obligation_id": "P-08", "option_ids": ["po_opt2", "po_opt3"],
            "drug_or_regimen": "levothyroxine", "purpose": "support",
            "explanation": "Expanded option scope without changing identity",
        }, {
            "obligation_id": "P-03", "option_ids": ["po_opt3"],
            "drug_or_regimen": "fruquintinib", "purpose": "safety",
            "explanation": "Moved from po_opt2 to po_opt3 without changing identity",
        }, {
            "obligation_id": "NEW", "option_ids": ["po_opt3"],
            "drug_or_regimen": "fruquintinib", "purpose": "monitoring",
            "explanation": "A genuinely new authorized monitoring obligation",
        }, {
            "obligation_id": "P-04", "option_ids": ["po_opt1"],
            "drug_or_regimen": "apatinib", "purpose": "interaction",
            "explanation": "English source correction without changing identity",
        }, {
            "obligation_id": "P-10", "option_ids": ["po_opt1"],
            "drug_or_regimen": "temozolomide", "purpose": "implementation",
            "explanation": "English source correction without changing identity",
        }]).model_dump(exclude_none=True)

    bound = restore_stable_revision_obligation_identities(
        patch, prior, [_task("evidence_obligations")])
    rows = bound["evidence_obligations"]

    assert [row["obligation_id"] for row in rows] == ["P-08", "P-03", "P-01", "P-04", "P-10"]
    assert rows[0]["option_ids"] == ["po_opt2", "po_opt3"]
    assert rows[1]["option_ids"] == ["po_opt3"]


@pytest.mark.parametrize("identity,full_scope", [
    (None, True), ("", True), ("   ", True), (" P-04 ", True),
    ("P-99", True), ("P-05", False), ("NEW", False),
])
def test_stable_patch_rejects_missing_duplicate_unknown_or_unauthorized_new_ids(
        identity, full_scope):
    prior = {"pharmacy_assessment": {"evidence_obligations": [{
        "obligation_id": obligation_id, "option_ids": ["o1"],
        "drug_or_regimen": "synthetic", "purpose": "safety", "explanation": "old",
    } for obligation_id in ("P-04", "P-05")]}}
    row = {
        "option_ids": ["o1"], "drug_or_regimen": "synthetic", "purpose": "safety",
        "explanation": "Clinically revised explanation",
    }
    if identity is not None:
        row["obligation_id"] = identity
    tasks = [_task("evidence_obligations" if full_scope else "evidence_obligations.P-04")]
    with pytest.raises(StablePharmacyIdentityError):
        restore_stable_revision_obligation_identities(
            {"revision_note": "invalid identity", "evidence_obligations": [row]}, prior, tasks)


@pytest.mark.parametrize("submission", ["omit", None, []])
def test_scoped_obligation_task_rejects_missing_or_empty_submission(submission):
    prior = {"pharmacy_assessment": {"evidence_obligations": [{
        "obligation_id": "P-04", "option_ids": ["o1"],
        "drug_or_regimen": "synthetic", "purpose": "safety", "explanation": "old",
    }]}}
    patch = {"revision_note": "Update only the authorized limitation",
             "limitations": "Updated limitation"}
    if submission != "omit":
        patch["evidence_obligations"] = submission
    tasks = [_task("evidence_obligations.P-04"), _task("limitations")]

    with pytest.raises(StablePharmacyIdentityError):
        restore_stable_revision_obligation_identities(patch, prior, tasks)

    full_replacement = {"revision_note": "Request a full replacement",
                        "evidence_obligations": []}
    assert restore_stable_revision_obligation_identities(
        full_replacement, prior, [_task("evidence_obligations")]) == full_replacement


def _placeholder_identity_prior():
    return {"pharmacy_assessment": {"evidence_obligations": [{
        "obligation_id": "P-06", "option_ids": ["po_o3"],
        "drug_or_regimen": "daraxonrasib", "purpose": "implementation",
        "explanation": "old implementation",
    }, {
        "obligation_id": "P-07", "option_ids": ["po_o4"],
        "drug_or_regimen": "unspecified antiepileptic", "purpose": "interaction",
        "explanation": "old interaction",
    }]}}


def _placeholder_identity_patch():
    return {"revision_note": "Update only clinical explanations", "evidence_obligations": [{
        "obligation_id": "P", "option_ids": ["po_o3"],
        "drug_or_regimen": "daraxonrasib", "purpose": "implementation",
        "explanation": "The named trial drug label lookup failed; disclose the actual result.",
    }, {
        "obligation_id": "P", "option_ids": ["po_o4"],
        "drug_or_regimen": "unspecified antiepileptic", "purpose": "interaction",
        "explanation": "No drug name is recorded, so interaction retrieval remains blocked.",
    }]}


def test_scoped_placeholder_ids_restore_from_unique_exact_authorized_signatures():
    bound = restore_stable_revision_obligation_identities(
        _placeholder_identity_patch(), _placeholder_identity_prior(),
        [_task("evidence_obligations.P-06"), _task("evidence_obligations.P-07")])
    assert [row["obligation_id"] for row in bound["evidence_obligations"]] == ["P-06", "P-07"]


def test_closed_scoped_placeholder_restores_last_anchored_drug_language_change():
    patch = _placeholder_identity_patch()
    patch["evidence_obligations"][0]["drug_or_regimen"] = "RMC-6236"
    bound = restore_stable_revision_obligation_identities(
        patch, _placeholder_identity_prior(),
        [_task("evidence_obligations.P-06"), _task("evidence_obligations.P-07")])
    assert [row["obligation_id"] for row in bound["evidence_obligations"]] == ["P-06", "P-07"]
    assert bound["evidence_obligations"][0]["drug_or_regimen"] == "RMC-6236"


def test_closed_scoped_placeholder_rejects_stale_authorized_identity():
    patch = _placeholder_identity_patch()
    patch["evidence_obligations"][0]["obligation_id"] = "P-06"
    with pytest.raises(StablePharmacyIdentityError):
        restore_stable_revision_obligation_identities(
            patch, _placeholder_identity_prior(),
            [_task("evidence_obligations.P-06"), _task("evidence_obligations.P-X")])


@pytest.mark.parametrize("reverse", [False, True])
def test_closed_scoped_placeholder_restores_last_exact_drug_with_option_extension(reverse):
    patch = _placeholder_identity_patch()
    patch["evidence_obligations"][1]["option_ids"] = ["po_o4", "po_o5"]
    if reverse:
        patch["evidence_obligations"].reverse()
    bound = restore_stable_revision_obligation_identities(
        patch, _placeholder_identity_prior(),
        [_task("evidence_obligations.P-06"), _task("evidence_obligations.P-07")])
    assert [row["obligation_id"] for row in bound["evidence_obligations"]] == (
        ["P-07", "P-06"] if reverse else ["P-06", "P-07"])
    restored = next(row for row in bound["evidence_obligations"]
                    if row["obligation_id"] == "P-07")
    assert restored["option_ids"] == ["po_o4", "po_o5"]


def test_closed_scoped_placeholder_option_extension_rejects_simultaneous_purpose_change():
    patch = _placeholder_identity_patch()
    patch["evidence_obligations"][1].update(
        purpose="monitoring", option_ids=["po_o4", "po_o5"])
    with pytest.raises(StablePharmacyIdentityError):
        restore_stable_revision_obligation_identities(
            patch, _placeholder_identity_prior(),
            [_task("evidence_obligations.P-06"), _task("evidence_obligations.P-07")])


def test_closed_scoped_placeholder_option_extension_rejects_drug_identity_change():
    patch = _placeholder_identity_patch()
    patch["evidence_obligations"][1].update(
        drug_or_regimen="different drug", option_ids=["po_o4", "po_o5"])
    with pytest.raises(StablePharmacyIdentityError):
        restore_stable_revision_obligation_identities(
            patch, _placeholder_identity_prior(),
            [_task("evidence_obligations.P-06"), _task("evidence_obligations.P-07")])


def test_closed_scoped_placeholder_rejects_duplicate_only_pseudo_option_extension():
    patch = _placeholder_identity_patch()
    patch["evidence_obligations"][1]["option_ids"] = ["po_o4", "po_o4"]
    with pytest.raises(StablePharmacyIdentityError):
        restore_stable_revision_obligation_identities(
            patch, _placeholder_identity_prior(),
            [_task("evidence_obligations.P-06"), _task("evidence_obligations.P-07")])


def test_scoped_placeholder_residual_match_never_allows_option_rebinding():
    patch = _placeholder_identity_patch()
    patch["evidence_obligations"][0]["option_ids"] = ["po_o4"]
    with pytest.raises(StablePharmacyIdentityError):
        restore_stable_revision_obligation_identities(
            patch, _placeholder_identity_prior(),
            [_task("evidence_obligations.P-06"), _task("evidence_obligations.P-07")])


def test_scoped_placeholder_residual_match_requires_an_anchor_and_complete_scope():
    patch = _placeholder_identity_patch()
    patch["evidence_obligations"][0]["drug_or_regimen"] = "RMC-6236"
    patch["evidence_obligations"][1]["drug_or_regimen"] = "unspecified AED"
    with pytest.raises(StablePharmacyIdentityError):
        restore_stable_revision_obligation_identities(
            patch, _placeholder_identity_prior(),
            [_task("evidence_obligations.P-06"), _task("evidence_obligations.P-07")])

    single = _placeholder_identity_patch()
    single["evidence_obligations"] = [single["evidence_obligations"][1]]
    with pytest.raises(StablePharmacyIdentityError):
        restore_stable_revision_obligation_identities(
            single, _placeholder_identity_prior(), [_task("evidence_obligations.P-06")])


def test_sys022_three_placeholders_restore_without_same_purpose_row_swap():
    prior = {"pharmacy_assessment": {"evidence_obligations": [{
        "obligation_id": identity, "option_ids": ["PO-1", "PO-3"],
        "drug_or_regimen": drug, "purpose": purpose, "explanation": "old",
    } for identity, drug, purpose in (
        ("P-03", "替莫唑胺（temozolomide）", "implementation"),
        ("P-04", "卡培他滨（capecitabine）", "implementation"),
        ("P-05", "左甲状腺素", "interaction"),
    )]}}
    patch = {"revision_note": "真实SYS-022形状", "evidence_obligations": [{
        "obligation_id": "P", "option_ids": ["PO-1", "PO-3"],
        "drug_or_regimen": drug, "purpose": purpose, "explanation": "revised",
    } for drug, purpose in (
        ("替莫唑胺（temozolomide）", "implementation"),
        ("卡培他滨（capecitabine）", "implementation"),
        ("levothyroxine", "interaction"),
    )]}
    tasks = [_task("evidence_obligations." + identity) for identity in ("P-03", "P-04", "P-05")]

    bound = restore_stable_revision_obligation_identities(patch, prior, tasks)

    assert [row["obligation_id"] for row in bound["evidence_obligations"]] == [
        "P-03", "P-04", "P-05"]


def test_scoped_placeholder_restores_unique_drug_option_after_purpose_change():
    patch = _placeholder_identity_patch()
    patch["evidence_obligations"][0]["purpose"] = "safety"
    bound = restore_stable_revision_obligation_identities(
        patch, _placeholder_identity_prior(),
        [_task("evidence_obligations.P-06"), _task("evidence_obligations.P-07")])
    assert [row["obligation_id"] for row in bound["evidence_obligations"]] == ["P-06", "P-07"]
    assert bound["evidence_obligations"][0]["purpose"] == "safety"


def test_single_scoped_placeholder_restores_authorized_option_and_purpose_correction():
    prior = {"pharmacy_assessment": {"evidence_obligations": [{
        "obligation_id": "P-04", "option_ids": ["PO-1", "PO-2", "PO-4"],
        "drug_or_regimen": "左甲状腺素（levothyroxine）", "purpose": "interaction",
        "explanation": "old",
    }]}}
    patch = {"revision_note": "Correct the authorized source-option assignment",
             "evidence_obligations": [{
                 "obligation_id": "P", "option_ids": ["PO-4"],
                 "drug_or_regimen": "左甲状腺素（levothyroxine）", "purpose": "implementation",
                 "explanation": "Only PO-4 contains this drug",
             }]}

    bound = restore_stable_revision_obligation_identities(
        patch, prior, [_task("evidence_obligations.P-04")])

    row = bound["evidence_obligations"][0]
    assert row["obligation_id"] == "P-04"
    assert row["option_ids"] == ["PO-4"]
    assert row["purpose"] == "implementation"


def test_single_scoped_placeholder_still_rejects_drug_identity_change():
    prior = {"pharmacy_assessment": {"evidence_obligations": [{
        "obligation_id": "P-04", "option_ids": ["PO-4"],
        "drug_or_regimen": "左甲状腺素（levothyroxine）", "purpose": "interaction",
        "explanation": "old",
    }]}}
    patch = {"revision_note": "Attempt to change identity", "evidence_obligations": [{
        "obligation_id": "P", "option_ids": ["PO-4"], "drug_or_regimen": "levetiracetam",
        "purpose": "implementation", "explanation": "different drug",
    }]}

    with pytest.raises(StablePharmacyIdentityError):
        restore_stable_revision_obligation_identities(
            patch, prior, [_task("evidence_obligations.P-04")])


def test_scoped_placeholder_purpose_fallback_remains_fail_closed_when_ambiguous():
    prior = _placeholder_identity_prior()
    prior["pharmacy_assessment"]["evidence_obligations"].append({
        **deepcopy(prior["pharmacy_assessment"]["evidence_obligations"][0]),
        "obligation_id": "P-08", "purpose": "safety",
    })
    patch = _placeholder_identity_patch()
    patch["evidence_obligations"][0]["purpose"] = "monitoring"
    with pytest.raises(StablePharmacyIdentityError):
        restore_stable_revision_obligation_identities(
            patch, prior, [_task("evidence_obligations.P-06"),
                           _task("evidence_obligations.P-07"),
                           _task("evidence_obligations.P-08")])


@pytest.mark.parametrize("reverse", [False, True])
def test_scoped_placeholder_duplicate_exact_purpose_never_reassigns_another_identity(reverse):
    prior = _placeholder_identity_prior()
    obligations = prior["pharmacy_assessment"]["evidence_obligations"]
    obligations[1] = {
        **deepcopy(obligations[0]), "obligation_id": "P-07", "purpose": "safety",
    }
    rows = [{
        "obligation_id": "P", "option_ids": ["po_o3"], "drug_or_regimen": "daraxonrasib",
        "purpose": "safety", "explanation": text,
    } for text in ("TEXT-A", "TEXT-B")]
    if reverse:
        rows.reverse()
    with pytest.raises(StablePharmacyIdentityError):
        restore_stable_revision_obligation_identities(
            {"revision_note": "Duplicate exact purpose", "evidence_obligations": rows}, prior,
            [_task("evidence_obligations.P-06"), _task("evidence_obligations.P-07")])


def test_scoped_placeholder_exact_match_cannot_fallback_past_explicit_occupancy():
    prior = _placeholder_identity_prior()
    obligations = prior["pharmacy_assessment"]["evidence_obligations"]
    obligations[1] = {
        **deepcopy(obligations[0]), "obligation_id": "P-07", "purpose": "safety",
    }
    row = {"option_ids": ["po_o3"], "drug_or_regimen": "daraxonrasib", "purpose": "safety",
           "explanation": "revised safety"}
    with pytest.raises(StablePharmacyIdentityError):
        restore_stable_revision_obligation_identities(
            {"revision_note": "Explicit identity plus duplicate placeholder",
             "evidence_obligations": [{**row, "obligation_id": "P-07"},
                                      {**row, "obligation_id": "P"}]}, prior,
            [_task("evidence_obligations.P-06"), _task("evidence_obligations.P-07")])


def test_scoped_placeholder_id_rejects_ambiguous_or_explicitly_claimed_match():
    prior = _placeholder_identity_prior()
    prior["pharmacy_assessment"]["evidence_obligations"][1] = {
        **deepcopy(prior["pharmacy_assessment"]["evidence_obligations"][0]),
        "obligation_id": "P-07",
    }
    with pytest.raises(StablePharmacyIdentityError):
        restore_stable_revision_obligation_identities(
            _placeholder_identity_patch(), prior,
            [_task("evidence_obligations.P-06"), _task("evidence_obligations.P-07")])

    patch = _placeholder_identity_patch()
    patch["evidence_obligations"] = [
        {**deepcopy(patch["evidence_obligations"][0]), "obligation_id": "P-06"},
        deepcopy(patch["evidence_obligations"][0]),
    ]
    with pytest.raises(StablePharmacyIdentityError):
        restore_stable_revision_obligation_identities(
            patch, _placeholder_identity_prior(),
            [_task("evidence_obligations.P-06"), _task("evidence_obligations.P-07")])


def test_scoped_placeholder_id_never_binds_unauthorized_prior_row():
    patch = _placeholder_identity_patch()
    patch["evidence_obligations"] = [patch["evidence_obligations"][1]]
    with pytest.raises(StablePharmacyIdentityError):
        restore_stable_revision_obligation_identities(
            patch, _placeholder_identity_prior(), [_task("evidence_obligations.P-06")])


def test_link_rule_revision_does_not_directly_authorize_existing_claim_writes():
    prior = {
        "pharmacy_citations": [{"claim_id": "ph_old"}, {"claim_id": "ph_other"}],
        "pharmacy_assessment": {"eligibility_and_safety": [{
            "condition_id": "safe-1", "rule_evidence_ids": [],
        }]},
    }
    task = _task("eligibility_and_safety.safe-1")
    task["required_action"] = "链接本输出ph_ claim，或当前上游实际存在的claim ID"
    scope = revision_scope([task], prior)
    assert scope["eligibility_and_safety"] == {"safe-1"}
    assert scope["pharmacy_citations"] == {"<new_claim_id>"}
    unrelated = revision_scope([_task("eligibility_and_safety.safe-1")], prior)
    assert unrelated["pharmacy_citations"] == {"<new_claim_id>"}


def test_link_rule_revision_write_scope_is_bound_to_submitted_target_link():
    from tests.unit.test_local_pharmacy_patch import fixture

    _, _, _, record = fixture()
    output = record["output"]
    other = deepcopy(output["pharmacy_citations"][0])
    other.update(claim_id="ph_unrelated", claim="UNRELATED SAFETY CLAIM MUST SURVIVE")
    output["pharmacy_citations"].append(other)
    output["pharmacy_assessment"]["eligibility_and_safety"] = [{
        "condition_id": "safe_target", "option_ids": [], "parameter": "target",
        "patient_fact": {"statement": "Unknown"}, "rule_statement": "Needs a link",
        "prerequisite_action": "Check", "toxicity_adjustment_or_support": "Monitor",
        "rule_evidence_ids": [],
    }, {
        "condition_id": "safe_unrelated", "option_ids": [], "parameter": "other",
        "patient_fact": {"statement": "Unknown"}, "rule_statement": "Unrelated rule",
        "prerequisite_action": "Check other", "toxicity_adjustment_or_support": "Monitor other",
        "rule_evidence_ids": ["ph_unrelated"],
    }]
    task = _task("eligibility_and_safety.safe_target")
    task["required_action"] = "链接本输出ph_ claim，或当前上游实际存在的claim ID"
    changed = deepcopy(other)
    changed["claim"] = "TAMPERED UNRELATED CLAIM"
    with pytest.raises(ValueError, match="Unauthorized stable pharmacy revision identity"):
        apply_stable_pharmacy_revision(
            record, _patch(pharmacy_citations=[changed]), [task])

    clean = deepcopy(output["pharmacy_assessment"]["eligibility_and_safety"][1])
    clean["rule_evidence_ids"] = []
    with pytest.raises(ValueError, match="Unauthorized stable pharmacy revision identity"):
        apply_stable_pharmacy_revision(record, _patch(
            withdraw_claim_ids=["ph_unrelated"],
            withdrawal_disclosure=(
                "Withdraw ph_unrelated because its prior wording was unsupported; "
                "remaining limitation: no direct evidence; next step: reassess."),
            eligibility_and_safety=[clean]), [task])

    target = deepcopy(output["pharmacy_assessment"]["eligibility_and_safety"][0])
    target["rule_evidence_ids"] = ["ph_unrelated"]
    merged, metadata = apply_stable_pharmacy_revision(record, _patch(
        pharmacy_citations=[changed], eligibility_and_safety=[target]), [task])
    assert next(row for row in merged["pharmacy_citations"]
                if row["claim_id"] == "ph_unrelated")["claim"] == "TAMPERED UNRELATED CLAIM"
    assert metadata["authorized_scope"]["eligibility_and_safety"] == ["safe_target"]

    final = deepcopy(target)
    final["rule_evidence_ids"] = ["ph_1"]
    duplicate_patch = _patch(
        pharmacy_citations=[changed], eligibility_and_safety=[target, final])
    with pytest.raises(ValueError, match="Duplicate stable pharmacy revision identity"):
        apply_stable_pharmacy_revision(record, duplicate_patch, [task])
    full_output = deepcopy(output)
    full_output["pharmacy_citations"] = [changed]
    full_output["pharmacy_assessment"]["eligibility_and_safety"] = [target, final]
    with pytest.raises(ValueError, match="Duplicate stable pharmacy revision identity"):
        project_full_pharmacy_revision(full_output, output, [task])


def test_stable_patch_rejects_duplicate_explicit_prior_id():
    prior = {"pharmacy_assessment": {"evidence_obligations": [{
        "obligation_id": obligation_id, "option_ids": ["o1"],
        "drug_or_regimen": "synthetic", "purpose": "safety", "explanation": "old",
    } for obligation_id in ("P-04", "P-05")]}}
    patch = StablePharmacyRevisionOutput(
        revision_note="Duplicate identity", evidence_obligations=[{
            "obligation_id": "P-04", "option_ids": ["o1"], "drug_or_regimen": "synthetic",
            "purpose": "safety", "explanation": explanation,
        } for explanation in ("first", "second")]).model_dump(exclude_none=True)
    with pytest.raises(StablePharmacyIdentityError):
        restore_stable_revision_obligation_identities(
            patch, prior, [_task("evidence_obligations")])


def test_explicit_patch_completes_without_extra_identity_repair(monkeypatch):
    record, schemas, prompts, retry_calls = _run_stable_contract_recovery_case(
        monkeypatch, duplicate_ids=False, preserve_purposes=True)

    assert record["status"] == "success"
    assert len(schemas) == 1 and len(prompts) == 1
    assert [call["node_label"] for call in retry_calls] == [
        "oncology-pharmacy-specialist:stable_contract_repair"]


def test_new_obligation_ids_never_reuse_disclosed_withdrawn_identities():
    prior = {"pharmacy_assessment": {
        "evidence_obligations": [{
            "obligation_id": "P-02", "option_ids": ["o1"],
            "drug_or_regimen": "synthetic", "purpose": "safety", "explanation": "old",
        }],
        "limitations": (
            "Withdraw P-01 because it is unsupported; remaining limitation: direct evidence "
            "is required; next step: reassess."),
    }}
    patch = StablePharmacyRevisionOutput(
        revision_note="Add genuinely new obligations without reviving retired identities",
        evidence_obligations=[{
            "obligation_id": "P-02", "option_ids": ["o1"],
            "drug_or_regimen": "synthetic", "purpose": "safety", "explanation": "revised",
        }, *[{
            "obligation_id": "NEW", "option_ids": ["o1"],
            "drug_or_regimen": "synthetic", "purpose": "monitoring",
            "explanation": explanation,
        } for explanation in ("first new row", "second new row")]],
    ).model_dump(exclude_none=True)

    bound = restore_stable_revision_obligation_identities(
        patch, prior, [_task("evidence_obligations")])

    assert [row["obligation_id"] for row in bound["evidence_obligations"]] == [
        "P-02", "P-03", "P-04"]


def _run_stable_contract_recovery_case(
        monkeypatch, *, duplicate_ids, recovery_succeeds=True,
        completion_output=None, recovery_error=None, raw_completion=False,
        distinct_purposes=False, review_option_ids=None, patient_input="synthetic",
        candidate_mutator=None, revision_tasks=None, invalid_completion_claim_id=False,
        completion_outputs=None, preserve_purposes=False, submission_mutator=None):
    import tempfile
    import core.v9_orchestrator_graph as graph
    from types import SimpleNamespace
    from langchain_core.messages import AIMessage, ToolMessage
    from core.evidence_policy import evidence_context
    from core.schema_utils import make_tool_strategy
    import core.trace_recorder as trace_recorder

    record, hydration = _hydratable_record()
    if candidate_mutator is not None:
        candidate_mutator(record["output"])
    if distinct_purposes:
        record["output"]["pharmacy_assessment"]["evidence_obligations"][0]["purpose"] = "implementation"
    elif not preserve_purposes:
        for row, purpose in zip(
                record["output"]["pharmacy_assessment"]["evidence_obligations"],
                ("implementation", "monitoring")):
            row["purpose"] = purpose
        if isinstance(completion_output, dict):
            for row, purpose in zip(
                    completion_output["pharmacy_assessment"]["evidence_obligations"],
                    ("implementation", "monitoring")):
                row["purpose"] = purpose
    context = deepcopy(hydration["context"])
    context["pharmacy_execution_mode"] = "stable_v1"
    rejected_output = deepcopy(record["output"])
    if submission_mutator is not None:
        rejected_output = submission_mutator(rejected_output)
    for row in rejected_output["pharmacy_assessment"]["evidence_obligations"]:
        if duplicate_ids:
            row["obligation_id"] = "P"
        else:
            row["drug_or_regimen"] = "english_only_synthetic"
    tasks = revision_tasks or [_task("pharmacy_assessment")]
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
        def bind_tools(self, *args, **kwargs):
            raise AssertionError("StablePatch recovery must keep its dedicated transport")

        def with_structured_output(self, schema):
            requested_schemas.append(schema)

            def invoke(payload):
                prompts.append(payload[-1].content)
                if recovery_error is not None:
                    raise recovery_error
                selected_output = (
                    completion_outputs[len(prompts) - 1] if completion_outputs is not None
                    else completion_output if completion_output is not None
                    else record["output"] if recovery_succeeds else rejected_output)
                output = deepcopy(selected_output(record["output"], rejected_output)
                                  if callable(selected_output) else selected_output)
                if invalid_completion_claim_id and len(prompts) == 1:
                    output["pharmacy_citations"][0]["claim_id"] = "ph2_invalid"
                    for row in output["pharmacy_assessment"]["evidence_support_matrix"]:
                        row["evidence_ids"] = ["ph2_invalid"]
                return output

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
            "agent_name": graph.PHARMACY_AGENT, "patient_input": patient_input,
            "run_contract_context": context, "evidence_receipts": [],
            "review_context_sha256": "a" * 64,
            "review_option_ids": review_option_ids or ["o1"],
            "review_source_options": hydration["source_options"],
            "review_upstream_outputs": hydration["upstream_outputs"],
            "is_revision": True, "source_revision": 1,
            "prior_output": record["output"], "revision_tasks": tasks,
        }, {"configurable": {"thread_id": "synthetic-contract-recovery",
                             "trace_run_dir": trace_run_dir}})
    return result["sa_outputs"][0], requested_schemas, prompts, retry_calls


@pytest.mark.parametrize("invalid_prior_id", [None, "OB-1"])
@pytest.mark.parametrize("submission_shape", ["explicit", "empty"])
def test_invalid_prior_identity_never_buys_stable_contract_repair(
        monkeypatch, invalid_prior_id, submission_shape):
    def corrupt_prior(output):
        output["pharmacy_assessment"]["evidence_obligations"][1][
            "obligation_id"] = invalid_prior_id

    def valid_submission(output):
        candidate = deepcopy(output)
        if submission_shape == "empty":
            candidate["pharmacy_assessment"]["evidence_obligations"] = []
        else:
            candidate["pharmacy_assessment"]["evidence_obligations"][1][
                "obligation_id"] = "OB-2"
        return candidate

    record, schemas, _, retry_calls = _run_stable_contract_recovery_case(
        monkeypatch, duplicate_ids=False, candidate_mutator=corrupt_prior,
        submission_mutator=valid_submission,
        completion_outputs=[lambda output, _: valid_submission(output)])

    assert record["status"] == "failed"
    assert "pharmacy_obligation_id:prior" in record["error_message"]
    assert schemas == []
    assert retry_calls == []


@pytest.mark.parametrize("invalid_prior_id", [None, "OB-1"])
def test_invalid_prior_identity_precedes_omitted_obligation_recovery(invalid_prior_id):
    record, hydration = _hydratable_record()
    record["output"]["pharmacy_assessment"]["evidence_obligations"][1][
        "obligation_id"] = invalid_prior_id

    with pytest.raises(StablePharmacyIdentityError, match="pharmacy_obligation_id:prior"):
        apply_stable_pharmacy_revision(
            record, _patch(limitations="A clinically authorized limitation update"),
            [_task("pharmacy_assessment")], hydration_context=hydration)


def test_stable_hydration_error_uses_full_completion_not_identity_preserving_repair(monkeypatch):
    record, schemas, _, _ = _run_stable_contract_recovery_case(monkeypatch, duplicate_ids=False)
    assert record["status"] == "success"
    assert [row["obligation_id"]
            for row in record["output"]["pharmacy_assessment"]["evidence_obligations"]] == [
                "OB-1", "OB-2"]
    assert schemas[0].__name__ == OncologyPharmacyRecoveryOutput.__name__
    assert all(schema is not SchemaRepairEnvelope for schema in schemas)


def test_stable_structured_patch_preserves_exact_long_prior_summary_without_model(monkeypatch):
    exact_summary = "Exact prior evidence summary. " + "S" * 5000

    def extend_summary(output):
        output["pharmacy_citations"][0]["source_core_summary"] = exact_summary

    record, _, prompts, _ = _run_stable_contract_recovery_case(
        monkeypatch, duplicate_ids=False, candidate_mutator=extend_summary)

    assert len(prompts) == 1
    assert exact_summary in prompts[0]
    assert record["status"] == "success"
    assert record["output"]["pharmacy_citations"][0]["source_core_summary"] == exact_summary


def test_ambiguous_full_completion_fails_closed_without_another_model_call(monkeypatch):
    def distinct_purposes(output):
        output["pharmacy_assessment"]["evidence_obligations"][0]["purpose"] = "implementation"

    def ambiguous_completion(output, _):
        candidate = deepcopy(output)
        obligations = candidate["pharmacy_assessment"]["evidence_obligations"]
        duplicated = []
        for row in obligations:
            real = {**deepcopy(row), "obligation_id": "P",
                    "explanation": "Executed evidence requires this implementation or safety step."}
            duplicated.extend([real, {**deepcopy(real), "explanation": "占位"}])
        candidate["pharmacy_assessment"]["evidence_obligations"] = duplicated
        return candidate

    record, schemas, prompts, retry_calls = _run_stable_contract_recovery_case(
        monkeypatch, duplicate_ids=True, candidate_mutator=distinct_purposes,
        revision_tasks=[_task("ph_1"), _task("evidence_obligations.OB-1"),
                        _task("evidence_obligations.OB-2")],
        completion_outputs=[ambiguous_completion])

    assert len(schemas) == 1
    assert schemas[0].__name__ == OncologyPharmacyRecoveryOutput.__name__
    assert len(prompts) == 1
    assert record["formal_repair_attempted"] is False
    assert record["source_revision"] == 1
    assert [call["node_label"] for call in retry_calls] == [
        "oncology-pharmacy-specialist:structured_completion"]
    assert record["status"] == "failed"
    assert record["error_type"] == "PharmacyContractValidationError"
    assert "Unresolved authorized pharmacy evidence obligation identities" in (
        record["error_message"])


def test_ambiguous_duplicate_completion_cannot_drop_other_authorized_obligations(monkeypatch):
    def case17_identities(output):
        for row, identity in zip(output["pharmacy_assessment"]["evidence_obligations"],
                                 ("P-02", "P-04")):
            row["obligation_id"] = identity

    def mixed_completion(output, _):
        candidate = deepcopy(output)
        obligations = candidate["pharmacy_assessment"]["evidence_obligations"]
        duplicated = []
        for index, row in enumerate(obligations):
            real = {**deepcopy(row), "obligation_id": "P-02" if index == 0 else "P",
                    "explanation": "Executed evidence requires this implementation or safety step."}
            duplicated.extend([real, {**deepcopy(real), "explanation": "占位"}])
        candidate["pharmacy_assessment"]["evidence_obligations"] = duplicated
        return candidate

    record, schemas, _, _ = _run_stable_contract_recovery_case(
        monkeypatch, duplicate_ids=False, candidate_mutator=case17_identities,
        revision_tasks=[_task("ph_1"), _task("evidence_obligations.P-02"),
                        _task("evidence_obligations.P-04")],
        completion_outputs=[mixed_completion, lambda output, _: output])

    assert record["status"] == "failed"
    assert "Unresolved authorized pharmacy evidence obligation identities" in record["error_message"]
    assert len(schemas) == 1


def test_unrelated_unique_obligation_does_not_buy_identity_repair(monkeypatch):
    def unrelated_completion(output, _):
        candidate = deepcopy(output)
        candidate["pharmacy_assessment"]["evidence_obligations"] = [{
            "obligation_id": "NEW-9", "option_ids": ["unrelated-option"],
            "drug_or_regimen": "unrelated-drug", "purpose": "implementation",
            "explanation": "This row has no relationship to an authorized prior obligation.",
        }]
        return candidate

    record, schemas, _, _ = _run_stable_contract_recovery_case(
        monkeypatch, duplicate_ids=False,
        revision_tasks=[_task("ph_1"), _task("evidence_obligations.OB-1"),
                        _task("evidence_obligations.OB-2")],
        completion_outputs=[unrelated_completion])

    assert record["status"] == "failed"
    assert record["error_type"] == "PharmacyContractValidationError"
    assert "Unresolved authorized pharmacy evidence obligation identities" in (
        record["error_message"])
    assert len(schemas) == 1


def test_stable_recovery_preserves_explicit_identity_when_option_order_changes():
    import core.v9_orchestrator_graph as graph
    from types import SimpleNamespace
    from core.schema_repair import SchemaContractValidationError

    _, _, _, record = fixture()
    record["output"]["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "P-02", "option_ids": ["o1"],
        "drug_or_regimen": "synthetic", "purpose": "implementation",
        "explanation": "First authorized obligation",
    }, {
        "obligation_id": "P-04", "option_ids": ["o1", "o2"],
        "drug_or_regimen": "synthetic", "purpose": "interaction",
        "explanation": "Second authorized obligation",
    }]
    candidate = deepcopy(record["output"])
    candidate["pharmacy_assessment"]["evidence_obligations"][1].update(
        obligation_id="P-04", option_ids=["o2", "o1"])
    state = {
        "prior_output": record["output"],
        "revision_tasks": [_task("ph_1"), _task("evidence_obligations.P-02"),
                           _task("evidence_obligations.P-04")],
        "review_source_options": [],
    }

    class Model:
        def __init__(self, output):
            self.output = output

        def with_structured_output(self, schema):
            return SimpleNamespace(invoke=lambda payload: deepcopy(self.output))

    assert graph._stable_recovery_has_unresolved_authorized_obligations(
        candidate, state) is False
    patch = graph._run_bounded_stable_contract_repair(
        Model(candidate), "pharmacy", graph.PHARMACY_AGENT, state, candidate,
        "synthetic hydration error")
    bound = restore_stable_revision_obligation_identities(
        patch, record["output"], state["revision_tasks"])
    assert [row["obligation_id"] for row in bound["evidence_obligations"]] == ["P-02", "P-04"]
    assert bound["evidence_obligations"][1]["option_ids"] == ["o2", "o1"]

    resolved = deepcopy(candidate)
    resolved["pharmacy_assessment"]["evidence_obligations"] = [
        deepcopy(record["output"]["pharmacy_assessment"]["evidence_obligations"][0])]
    resolved_patch = graph._run_bounded_stable_contract_repair(
        Model(resolved), "pharmacy", graph.PHARMACY_AGENT, state, candidate,
        "synthetic hydration error")
    bound = restore_stable_revision_obligation_identities(
        resolved_patch, record["output"], state["revision_tasks"])
    assert [row["obligation_id"] for row in bound["evidence_obligations"]] == ["P-02"]


def test_full_recovery_rejects_option_expansion_ambiguous_across_task_scope():
    import core.v9_orchestrator_graph as graph
    from core.schema_repair import SchemaContractValidationError

    prior = {"pharmacy_assessment": {"evidence_obligations": [{
        "obligation_id": "P-A", "option_ids": ["opt_b", "opt_e"],
        "drug_or_regimen": "authorized", "purpose": "interaction",
    }, {
        "obligation_id": "P-U", "option_ids": ["opt_b"],
        "drug_or_regimen": "unauthorized", "purpose": "interaction",
    }]}}
    candidate = deepcopy(prior)
    candidate["pharmacy_assessment"]["evidence_obligations"] = [{
        "option_ids": ["opt_a", "opt_b", "opt_e"],
        "drug_or_regimen": "translated", "purpose": "interaction",
        "explanation": "Ambiguous option expansion",
    }]
    state = {
        "prior_output": prior,
        "revision_tasks": [_task("evidence_obligations.P-A")],
    }

    assert graph._stable_recovery_has_unresolved_authorized_obligations(
        candidate, state) is True
    with pytest.raises(SchemaContractValidationError,
                       match="Unresolved authorized pharmacy evidence obligation identities"):
        graph._reject_unresolved_stable_obligation_identities(candidate, state)
    assert project_full_pharmacy_revision(candidate, prior, state["revision_tasks"]).get(
        "evidence_obligations") is None


def test_full_recovery_restores_placeholder_after_purpose_change():
    import core.v9_orchestrator_graph as graph

    prior = {"pharmacy_assessment": {"evidence_obligations": [{
        "obligation_id": "P-01", "option_ids": ["PO-OPT-1", "PO-OPT-2"],
        "drug_or_regimen": "ivonescimab (依沃西单抗)", "purpose": "safety",
        "explanation": "original",
    }, {
        "obligation_id": "P-02", "option_ids": ["PO-OPT-3"],
        "drug_or_regimen": "unrelated", "purpose": "interaction",
        "explanation": "unchanged",
    }]}}
    candidate = deepcopy(prior)
    candidate["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "P", "option_ids": ["PO-OPT-1", "PO-OPT-2"],
        "drug_or_regimen": "ivonescimab (依沃西单抗)", "purpose": "implementation",
        "explanation": "revised",
    }]
    tasks = [_task("evidence_obligations.P-01")]
    state = {"prior_output": prior, "revision_tasks": tasks}

    assert graph._stable_recovery_has_unresolved_authorized_obligations(
        candidate, state) is False
    graph._reject_unresolved_stable_obligation_identities(candidate, state)
    projected = graph._project_stable_full_output(candidate, state)
    restored = restore_stable_revision_obligation_identities(projected, prior, tasks)
    assert [row["obligation_id"] for row in restored["evidence_obligations"]] == ["P-01"]
    assert restored["evidence_obligations"][0]["purpose"] == "implementation"


@pytest.mark.parametrize("recovery_kind", ["initial", "contract"])
@pytest.mark.parametrize("scope", ["limitations", "full_obligations"])
def test_full_recovery_preserves_non_id_scoped_projection_contract(recovery_kind, scope):
    import core.v9_orchestrator_graph as graph
    from types import SimpleNamespace

    _, _, _, record = fixture()
    prior = record["output"]
    candidate = deepcopy(prior)
    candidate["pharmacy_assessment"]["limitations"] = "Updated authorized limitation"
    tasks = [_task("limitations")]
    if scope == "full_obligations":
        tasks = [_task("evidence_obligations")]
        candidate["pharmacy_assessment"]["evidence_obligations"].extend([{
            "obligation_id": "NEW", "option_ids": ["PO-1"],
            "drug_or_regimen": "synthetic", "purpose": purpose,
            "explanation": "Genuinely new authorized row",
        } for purpose in ("safety", "monitoring")])
    original_candidate = deepcopy(candidate)
    calls = []

    class Model:
        def with_structured_output(self, schema):
            def invoke(payload):
                calls.append(payload)
                return deepcopy(candidate)
            return SimpleNamespace(invoke=invoke)

    state = {
        "is_revision": True, "prior_output": prior, "revision_tasks": tasks,
        "review_source_options": [],
    }
    if recovery_kind == "initial":
        patch = graph._run_bounded_clinical_structured_completion(
            Model(), "pharmacy", graph.PHARMACY_AGENT,
            StablePharmacyRevisionOutput, "synthetic", state, [], [], True,
            "Repair the authorized fields", "", {}, None)
    else:
        patch = graph._run_bounded_stable_contract_repair(
            Model(), "pharmacy", graph.PHARMACY_AGENT, state, candidate,
            "synthetic hydration error")

    assert len(calls) == 1
    assert candidate == original_candidate
    if scope == "limitations":
        assert patch["limitations"] == "Updated authorized limitation"
        assert patch["evidence_obligations"] is None
    else:
        assert [row["obligation_id"] for row in patch["evidence_obligations"]][-2:] == [
            "NEW", "NEW"]


@pytest.mark.parametrize("reverse", [False, True])
def test_full_recovery_rejects_duplicate_placeholders_competing_for_exact_identity(reverse):
    import core.v9_orchestrator_graph as graph

    prior = {"pharmacy_assessment": {"evidence_obligations": [{
        "obligation_id": "P-A", "option_ids": ["a"], "drug_or_regimen": "same",
        "purpose": "safety", "explanation": "first",
    }, {
        "obligation_id": "P-B", "option_ids": ["b"], "drug_or_regimen": "other",
        "purpose": "implementation", "explanation": "second",
    }]}}
    rows = [{
        "obligation_id": "P", "option_ids": ["a"], "drug_or_regimen": "same",
        "purpose": "safety", "explanation": "duplicate one",
    }, {
        "obligation_id": "P", "option_ids": ["a"], "drug_or_regimen": "same",
        "purpose": "safety", "explanation": "duplicate two",
    }]
    if reverse:
        rows.reverse()
    candidate = {"pharmacy_assessment": {"evidence_obligations": rows}}
    state = {
        "prior_output": prior,
        "revision_tasks": [_task("evidence_obligations.P-A"),
                           _task("evidence_obligations.P-B")],
    }
    assert graph._stable_recovery_has_unresolved_authorized_obligations(
        candidate, state) is True


def test_full_recovery_rejects_placeholder_whose_exact_identity_is_explicitly_occupied():
    import core.v9_orchestrator_graph as graph

    prior = {"pharmacy_assessment": {"evidence_obligations": [{
        "obligation_id": "P-A", "option_ids": ["a"], "drug_or_regimen": "same",
        "purpose": "safety", "explanation": "first",
    }, {
        "obligation_id": "P-B", "option_ids": ["b"], "drug_or_regimen": "other",
        "purpose": "implementation", "explanation": "second",
    }]}}
    candidate = deepcopy(prior)
    candidate["pharmacy_assessment"]["evidence_obligations"].append({
        "obligation_id": "P", "option_ids": ["a"], "drug_or_regimen": "same",
        "purpose": "safety", "explanation": "duplicate",
    })
    state = {
        "prior_output": prior,
        "revision_tasks": [_task("evidence_obligations.P-A"),
                           _task("evidence_obligations.P-B")],
    }
    assert graph._stable_recovery_has_unresolved_authorized_obligations(
        candidate, state) is True


def test_full_recovery_rejects_new_identity_in_id_scoped_upsert():
    import core.v9_orchestrator_graph as graph

    prior = {"pharmacy_assessment": {"evidence_obligations": [{
        "obligation_id": "P-A", "option_ids": ["a"],
        "drug_or_regimen": "authorized", "purpose": "safety",
    }]}}
    candidate = deepcopy(prior)
    candidate["pharmacy_assessment"]["evidence_obligations"][0]["obligation_id"] = "NEW"
    state = {"prior_output": prior, "revision_tasks": [_task("evidence_obligations.P-A")]}
    assert graph._stable_recovery_has_unresolved_authorized_obligations(
        candidate, state) is True


def test_full_recovery_rejects_out_of_scope_prior_identity_even_when_projection_would_drop_it():
    import core.v9_orchestrator_graph as graph

    prior = {"pharmacy_assessment": {"evidence_obligations": [{
        "obligation_id": "P-A", "option_ids": ["a"],
        "drug_or_regimen": "authorized", "purpose": "safety",
    }, {
        "obligation_id": "P-U", "option_ids": ["b"],
        "drug_or_regimen": "unauthorized", "purpose": "safety",
    }]}}
    candidate = deepcopy(prior)
    state = {
        "prior_output": prior,
        "revision_tasks": [_task("evidence_obligations.P-A")],
    }

    assert graph._stable_recovery_has_unresolved_authorized_obligations(
        candidate, state) is True


def test_large_stable_full_completion_keeps_dedicated_transport(monkeypatch):
    record, _, _, _ = _run_stable_contract_recovery_case(
        monkeypatch, duplicate_ids=False, patient_input="p" * 60001)
    assert record["status"] == "success"
    assert record["path"] == "deepagent+direct_stable_contract_repair"


@pytest.mark.parametrize("recovery_succeeds", [True, False])
def test_clinical_completion_canonicalizes_local_claim_ids_within_one_model_budget(
        monkeypatch, recovery_succeeds):
    record, schemas, prompts, _ = _run_stable_contract_recovery_case(
        monkeypatch, duplicate_ids=False, recovery_succeeds=recovery_succeeds,
        invalid_completion_claim_id=True)
    assert len(prompts) == 1
    assert len(schemas) == 1
    assert schemas[0].__name__ == OncologyPharmacyRecoveryOutput.__name__
    if recovery_succeeds:
        assert record["status"] == "success"
        assert record["path"] == "deepagent+direct_stable_contract_repair"
        assert [row["claim_id"] for row in record["output"]["pharmacy_citations"]] == [
            "ph_1", "ph_2_invalid"]
        assert record["output"]["pharmacy_assessment"]["evidence_support_matrix"][0][
            "evidence_ids"] == ["ph_2_invalid"]
    else:
        assert record["status"] == "failed"
        assert record["error_type"] == "PharmacyContractValidationError"


def test_large_stable_contract_repair_keeps_dedicated_transport(monkeypatch):
    record, _, _, _ = _run_stable_contract_recovery_case(
        monkeypatch, duplicate_ids=False, patient_input="p" * 60001)
    assert record["status"] == "success"
    assert record["path"] == "deepagent+direct_stable_contract_repair"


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


def test_degraded_pharmacy_candidate_still_feeds_first_revision_preflight(monkeypatch):
    def reject_patient_quote(output):
        output["pharmacy_citations"] = [{
            "claim_id": "ph_bad_quote", "claim": "Synthetic patient observation",
            "citation": "Patient record", "source_core_summary": "...",
            "evidence_level": "N/A", "claim_type": "patient_observation",
            "citation_type": "patient_record",
        }]

    record, _, _, _ = _run_stable_contract_recovery_case(
        monkeypatch, duplicate_ids=False, candidate_mutator=reject_patient_quote,
        review_option_ids=["option_not_covered"])
    assert record["status"] == "degraded"
    assert {row["location"] for row in record["candidate_findings"]} >= {
        "pharmacy_citations.ph_bad_quote", "evidence_obligations.OB-1",
        "evidence_obligations.OB-2",
    }


def test_failed_stable_contract_repair_preserves_scoped_recovery_candidate(monkeypatch):
    from core.schema_repair import SchemaContractValidationError

    candidate_error = SchemaContractValidationError("synthetic rejected recovery")

    def rejected_recovery(output):
        output["pharmacy_citations"] = [{
            "claim_id": "ph_bad_quote", "claim": "Synthetic patient observation",
            "citation": "Patient record", "source_core_summary": "...",
            "evidence_level": "N/A", "claim_type": "patient_observation",
            "citation_type": "patient_record",
        }, {
            "claim_id": "ph_unauthorized", "claim": "Unauthorized patient observation",
            "citation": "Patient record", "source_core_summary": "...",
            "evidence_level": "N/A", "claim_type": "patient_observation",
            "citation_type": "patient_record",
        }]
        candidate_error.repair_candidate = deepcopy(output)

    record, _, _, _ = _run_stable_contract_recovery_case(
        monkeypatch, duplicate_ids=False, recovery_error=candidate_error,
        candidate_mutator=rejected_recovery,
        revision_tasks=[_task("ph_bad_quote"), _task("evidence_obligations.OB-1")])
    assert record["status"] == "failed"
    assert record["output"]["pharmacy_assessment"]
    assert {row["location"] for row in record["candidate_findings"]} == {
        "pharmacy_citations.ph_bad_quote", "evidence_obligations.OB-1",
    }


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
    validated_duplicate = StablePharmacyRevisionOutput.model_validate(duplicate_patch).model_dump()
    assert all(row["obligation_id"] == "P"
               for row in validated_duplicate["evidence_obligations"])

    for index, row in enumerate(rejected_output["pharmacy_assessment"]["evidence_obligations"]):
        row["obligation_id"] = f"P-{index + 1:02d}"
    rejected_patch = project_full_pharmacy_revision(
        rejected_output, record["output"], tasks)
    prior_record = {"output": record["output"], "output_id": "r2/pharmacy/0", "source_revision": 0}
    with pytest.raises(
            ValueError, match="evidence_obligation_withdrawal_requires_unmatched_source_component:P-06"):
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
        "evidence_obligation_withdrawal_requires_unmatched_source_component:P-06")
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
        monkeypatch, duplicate_ids=False, completion_output=incomplete_completion)
    assert output["status"] == "failed"
    assert output["error_type"] == "PharmacyContractValidationError"
    assert "obligation_has_no_selected_source_component:OB-1" in output["error_message"]
    assert len(prompts) == 1
    assert len(schemas) == 1
    assert [call["node_label"] for call in retry_calls] == [
        "oncology-pharmacy-specialist:stable_contract_repair"]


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


def test_full_recovery_preserves_explicit_ids_and_clinical_changes_without_rebinding():
    import core.v9_orchestrator_graph as graph

    _, _, _, record = fixture()
    rows = [
        ("P-01", ["PO-1"], "sacituzumab govitecan", "implementation"),
        ("P-02", ["PO-1"], "sacituzumab govitecan", "safety"),
        ("P-03", ["PO-2"], "apatinib", "safety"),
    ]
    record["output"]["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": identity, "option_ids": options, "drug_or_regimen": drug,
        "purpose": purpose, "explanation": "Original clinical explanation",
    } for identity, options, drug, purpose in rows]
    recovery = deepcopy(record["output"])
    recovered_rows = recovery["pharmacy_assessment"]["evidence_obligations"]
    recovered_rows.reverse()
    for row in recovered_rows:
        row["explanation"] = "Clinically revised explanation"
    recovered_rows[0]["drug_or_regimen"] = "阿帕替尼"
    recovered_rows[1]["option_ids"].append("PO-5")
    state = {
        "prior_output": record["output"],
        "revision_tasks": [_task("pharmacy_assessment")],
    }

    assert graph._stable_recovery_has_unresolved_authorized_obligations(
        recovery, state) is False
    patch = project_full_pharmacy_revision(
        recovery, record["output"], state["revision_tasks"])

    assert [row["obligation_id"] for row in patch["evidence_obligations"]] == [
        "P-03", "P-02", "P-01"]
    assert patch["evidence_obligations"][0]["drug_or_regimen"] == "阿帕替尼"
    assert patch["evidence_obligations"][1]["option_ids"] == ["PO-1", "PO-5"]


@pytest.mark.parametrize("recovery_kind", ["initial", "contract"])
def test_explicit_identity_allows_source_name_correction_in_both_recovery_paths(recovery_kind):
    import core.v9_orchestrator_graph as graph
    from types import SimpleNamespace

    _, _, _, record = fixture()
    rows = [
        ("P-01", ["PO-OPT-2"], "sacituzumab govitecan", "implementation"),
        ("P-02", ["PO-OPT-2"], "sacituzumab govitecan", "safety"),
        ("P-03", ["PO-OPT-1"], "temozolomide", "safety"),
        ("P-04", ["PO-OPT-1"], "apatinib", "safety"),
        ("P-05", ["PO-OPT-1"], "camrelizumab", "safety"),
        ("P-06", ["PO-OPT-1"], "levetiracetam", "interaction"),
        ("P-07", ["PO-OPT-2"], "levetiracetam", "interaction"),
    ]
    record["output"]["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": obligation_id, "option_ids": option_ids,
        "drug_or_regimen": drug, "purpose": purpose,
        "explanation": "Original r25 clinical explanation",
    } for obligation_id, option_ids, drug, purpose in rows]
    candidate = deepcopy(record["output"])
    recovered_rows = candidate["pharmacy_assessment"]["evidence_obligations"]
    for row in recovered_rows:
        row["explanation"] = "Revised r25 clinical explanation"
    recovered_rows[3]["drug_or_regimen"] = "阿帕替尼"
    original_candidate = deepcopy(candidate)
    tasks = [_task("evidence_obligations")]

    class Model:
        def with_structured_output(self, schema):
            return SimpleNamespace(invoke=lambda payload: deepcopy(candidate))

    state = {
        "is_revision": True,
        "prior_output": record["output"],
        "revision_tasks": tasks,
        "review_source_options": [{
            "option_id": "PO-OPT-1",
            "components": [{"drug_name": "阿帕替尼", "route": "oral"}],
        }],
    }
    if recovery_kind == "initial":
        patch = graph._run_bounded_clinical_structured_completion(
            Model(), "pharmacy", graph.PHARMACY_AGENT,
            StablePharmacyRevisionOutput, "synthetic", state, [], [], True,
            "Repair the authorized obligations", "", {}, None)
    else:
        rejected = deepcopy(candidate)
        for index, row in enumerate(
                rejected["pharmacy_assessment"]["evidence_obligations"]):
            row["obligation_id"] = f"P-{index + 1:02d}"
        patch = graph._run_bounded_stable_contract_repair(
            Model(), "pharmacy", graph.PHARMACY_AGENT, state, rejected,
            "obligation_has_no_selected_source_component:P-04")

    assert [row["obligation_id"] for row in patch["evidence_obligations"]] == [
        row[0] for row in rows]
    bound = restore_stable_revision_obligation_identities(patch, record["output"], tasks)
    assert [row["obligation_id"] for row in bound["evidence_obligations"]] == [
        row[0] for row in rows]
    assert patch["evidence_obligations"][3]["drug_or_regimen"] == "阿帕替尼"
    assert all(row["explanation"] == "Revised r25 clinical explanation"
               for row in patch["evidence_obligations"])
    assert patch["pharmacy_citations"] is None
    for field in (
            "evidence_support_matrix", "medication_reconciliation", "option_reviews",
            "eligibility_and_safety", "monitoring_and_reassessment", "fact_checks",
            "findings"):
        assert patch[field] is None
    assert candidate == original_candidate


@pytest.mark.parametrize("identity", [None, "", " P-01 ", "P-UNKNOWN"])
def test_full_recovery_rejects_invalid_explicit_identity(identity):
    import core.v9_orchestrator_graph as graph

    prior = {"pharmacy_assessment": {"evidence_obligations": [{
        "obligation_id": "P-01", "option_ids": ["o1"],
        "drug_or_regimen": "synthetic", "purpose": "safety",
    }]}}
    row = {
        "option_ids": ["o1"], "drug_or_regimen": "changed", "purpose": "safety",
    }
    if identity is not None:
        row["obligation_id"] = identity
    candidate = {"pharmacy_assessment": {"evidence_obligations": [row]}}
    state = {"prior_output": prior, "revision_tasks": [_task("pharmacy_assessment")]}
    assert graph._stable_recovery_has_unresolved_authorized_obligations(
        candidate, state) is True


@pytest.mark.parametrize("full_scope,rows", [(True, None), (False, None), (False, [])])
def test_contract_repair_rejects_omitted_authorized_obligation_table(full_scope, rows):
    import core.v9_orchestrator_graph as graph
    from types import SimpleNamespace
    from core.schema_repair import SchemaContractValidationError

    record, _ = _hydratable_record()
    tasks = ([_task("evidence_obligations")] if full_scope else [
        _task("evidence_obligations.OB-1"), _task("limitations")])
    candidate = (deepcopy(record["output"]) if full_scope else {
        "pharmacy_assessment": {},
    })
    candidate["pharmacy_assessment"]["evidence_obligations"] = rows
    candidate["pharmacy_assessment"]["limitations"] = "Updated authorized limitation"
    state = {"prior_output": record["output"], "revision_tasks": tasks}

    class Model:
        def with_structured_output(self, schema):
            return SimpleNamespace(invoke=lambda payload: deepcopy(candidate))

    with pytest.raises(SchemaContractValidationError,
                       match="Unresolved authorized pharmacy evidence obligation identities"):
        graph._run_bounded_stable_contract_repair(
            Model(), "pharmacy", graph.PHARMACY_AGENT, state, candidate,
            "synthetic hydration error")


def test_explicit_option_expansion_does_not_bypass_execution_guard():
    record, hydration = _hydratable_record()
    second_option = {
        "option_id": "o2", "action": "contingent", "title": "Second synthetic option",
        "components": [{"drug_name": "synthetic", "route": "oral", "status": "current"}],
    }
    hydration["source_options"].append(second_option)
    assessment = record["output"]["pharmacy_assessment"]
    assessment["option_reviews"].append({
        "source_option_id": "o2", "status": "reviewed",
        "assessment": "Second synthetic review", "limitations": "None", "evidence_ids": [],
    })
    assessment["evidence_support_matrix"][0]["option_ids"].append("o2")
    assessment["evidence_obligations"][0]["purpose"] = "implementation"
    assessment["evidence_obligations"][1]["purpose"] = "interaction"
    recovery = deepcopy(record["output"])
    recovery["pharmacy_assessment"]["evidence_obligations"][1]["option_ids"] = ["o1", "o2"]
    patch = project_full_pharmacy_revision(
        recovery, record["output"], [_task("pharmacy_assessment")])

    with pytest.raises(ValueError, match="revision_introduces_unexecuted_obligations:OB-2"):
        apply_stable_pharmacy_revision(
            record, patch, [_task("pharmacy_assessment")], hydration_context=hydration)


def test_unmatched_source_identity_is_a_complete_obligation_withdrawal_reason():
    record, hydration_context = _hydratable_record()
    drafts = [{key: deepcopy(value) for key, value in row.items() if key in {
        "obligation_id", "option_ids", "drug_or_regimen", "purpose", "explanation",
    }} for row in record["output"]["pharmacy_assessment"]["evidence_obligations"]]
    drafts[1]["drug_or_regimen"] = "not_a_source_component"
    drafts[1]["purpose"] = "monitoring"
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
    record["output"]["pharmacy_assessment"]["evidence_obligations"][1]["purpose"] = "interaction"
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
    drafts[1]["purpose"] = "monitoring"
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
    drafts[1]["purpose"] = "monitoring"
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
    drafts[1]["purpose"] = "monitoring"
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



def test_r22_structured_parse_failure_preserves_exact_rejected_candidate():
    import core.v9_orchestrator_graph as graph
    from types import SimpleNamespace
    from langchain_core.messages import AIMessage
    from pydantic import ValidationError
    from core.schema_repair import SchemaContractValidationError

    schema = pharmacy_output_draft_schema()
    candidate = {
        "pharmacy_assessment": {"medication_reconciliation": []},
        "pharmacy_citations": [],
    }
    with pytest.raises(ValidationError) as validation:
        schema.model_validate(candidate)
    raw = AIMessage(content="", tool_calls=[{
        "id": "rejected-r22", "name": schema.__name__, "args": candidate,
    }])

    class Model:
        def with_structured_output(self, requested_schema, include_raw=False):
            assert requested_schema is schema
            assert include_raw is True
            return SimpleNamespace(invoke=lambda messages: {
                "raw": raw, "parsed": None, "parsing_error": validation.value,
            })

    with pytest.raises(SchemaContractValidationError) as rejected:
        graph._invoke_structured_output_preserving_candidate(
            Model(), schema, [], node_label="synthetic-r22")
    assert rejected.value.repair_candidate == candidate
    assert rejected.value.validation_error is validation.value


def test_r22_candidate_capture_follows_the_first_tool_call_only():
    import core.v9_orchestrator_graph as graph
    from types import SimpleNamespace
    from langchain_core.messages import AIMessage
    from core.schema_repair import SchemaContractValidationError

    schema = pharmacy_output_draft_schema()
    first = {"pharmacy_assessment": {"medication_reconciliation": []},
             "pharmacy_citations": []}
    second = {"pharmacy_assessment": {"medication_reconciliation": [],
                                      "limitations": "wrong candidate"},
              "pharmacy_citations": []}

    def invoke_with_calls(calls):
        class Model:
            def with_structured_output(self, requested_schema, include_raw=False):
                return SimpleNamespace(invoke=lambda messages: {
                    "raw": AIMessage(content="", tool_calls=calls),
                    "parsed": None, "parsing_error": ValueError("synthetic parse failure"),
                })
        with pytest.raises(SchemaContractValidationError) as rejected:
            graph._invoke_structured_output_preserving_candidate(
                Model(), schema, [], node_label="synthetic-r22-multiple")
        return rejected.value

    def call(call_id, name, args):
        return {"id": call_id, "name": name, "args": args}

    error = invoke_with_calls([
        call("first", schema.__name__, first), call("second", schema.__name__, second)])
    assert error.repair_candidate == first
    error = invoke_with_calls([
        call("first", "DifferentOutput", first), call("second", schema.__name__, second)])
    assert getattr(error, "repair_candidate", None) is None
