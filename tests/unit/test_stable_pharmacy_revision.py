"""Stable pharmacy revisions cannot rewrite unrelated clinical objects."""
from copy import deepcopy
import json

import pytest

from core.stable_pharmacy_revision import (
    OncologyPharmacyRecoveryOutput,
    StablePharmacyRevisionOutput,
    apply_stable_pharmacy_revision,
    pharmacy_recovery_output_schema,
    project_full_pharmacy_revision,
    revision_scope,
    stable_revision_prompt,
)
from schemas.v6_expert_schemas import OncologyPharmacyOutput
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


def _patch(**values):
    return StablePharmacyRevisionOutput(
        revision_note=values.pop("revision_note", "Repair only the authorized task."),
        **values,
    ).model_dump(exclude_none=True)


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
        record, _patch(evidence_obligations=[changed], evidence_support_matrix=matrix), tasks)

    obligations = merged["pharmacy_assessment"]["evidence_obligations"]
    assert obligations[0]["status"] == "attempted_failed"
    assert obligations[1] == baseline["evidence_obligations"][1]
    assert merged["pharmacy_assessment"]["evidence_support_matrix"] == matrix
    assert set(metadata["changed_fields"]) == {"evidence_obligations", "evidence_support_matrix"}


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
        record, _patch(pharmacy_citations=[new_claim], evidence_support_matrix=matrix),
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
    assert "including failed or policy-blocked attempts" in prompt
    assert "never leave receipt_ids empty when an execution receipt exists" in prompt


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


def test_call_specialist_executes_patch_schema_then_merges(monkeypatch):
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
        }, {"configurable": {"thread_id": "synthetic", "trace_run_dir": "synthetic"}})

    output_record = result["sa_outputs"][0]
    assert captured["response_format"].schema is StablePharmacyRevisionOutput
    assert output_record["status"] == "success"
    assert output_record["stable_revision"]["changed_fields"] == ["pharmacy_citations"]
    assert output_record["output"]["pharmacy_citations"][0]["evidence_handle"] == receipt_handle(read)
    assert output_record["output"]["pharmacy_assessment"] == _normalized(record)["pharmacy_assessment"] | {
        "source_context_sha256": "a" * 64,
    }


@pytest.mark.parametrize("completion_kind", ["limitations", "note_only"])
def test_note_only_rejected_patch_uses_bounded_clinical_completion(monkeypatch, completion_kind):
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
        }, {"configurable": {"thread_id": "synthetic-note-only", "trace_run_dir": "synthetic"}})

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
    assert "including failed or policy-blocked attempts" in prompt_payload["clinical_submission_limit"]
    assert "never leave receipt_ids empty when an execution receipt exists" in prompt_payload["clinical_submission_limit"]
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
def test_invalid_prior_output_uses_complete_structured_rebuild(monkeypatch, valid_completion):
    import core.v9_orchestrator_graph as graph
    from types import SimpleNamespace
    from langchain_core.messages import AIMessage, ToolMessage
    from core.evidence_policy import evidence_context
    from core.schema_utils import make_tool_strategy
    from core.schema_repair import SchemaContractValidationError
    import core.trace_recorder as trace_recorder

    context, store, _, record = fixture()
    context["pharmacy_execution_mode"] = "stable_v1"
    completion = record["output"] if valid_completion else {
        "raw_text": "still not a valid pharmacy Output",
    }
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
            "review_option_ids": [],
            "is_revision": True,
            "source_revision": 1,
            "prior_output": {"raw_text": "invalid", "_note": "schema recovery failed"},
            "revision_tasks": [_task("ph_1")],
        }, {"configurable": {"thread_id": "synthetic-rebuild", "trace_run_dir": "synthetic"}})

    output_record = result["sa_outputs"][0]
    assert captured["response_format"].schema is OncologyPharmacyOutput
    assert "stable_revision" not in output_record
    if valid_completion:
        assert output_record["status"] == "success"
        assert output_record["output"]["pharmacy_assessment"]["source_context_sha256"] == "a" * 64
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
