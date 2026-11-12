"""Terminal checkpoint recovery is one-use, exact-generation and fail-closed."""
from copy import deepcopy

import pytest

from core.checkpoint_recovery import (
    PHARMACY_REVISION_RECOVERY, REPORT_RECOVERY, SUBMITTED_REVIEW_RECOVERY,
    consume_execution_recovery, execution_recovery_plan,
)
from core.revision_review import submitted_review_audit_update
from core.revision_tracking import evaluate_tasks, prepare_tasks

OWNER = "oncology-pharmacy-specialist"
COMMIT = "a" * 40
TREE = "b" * 40


def record(revision=3):
    return {
        "agent": OWNER, "output_id": f"ph/{revision}", "source_revision": revision,
        "status": "success", "extraction_method": "tool_calls",
        "output": {"pharmacy_citations": [],
                   "pharmacy_assessment": {
                       "limitations": "ph_22 withdrawn; its source did not support the prior recommendation."}},
    }


def checkpoint():
    tasks = {}
    for finding_id in ("binding_ph_22", "wv_ph_22"):
        tasks[f"{OWNER}:{finding_id}"] = {
            "owner": OWNER, "finding_id": finding_id, "status": "unresolved",
            "target_field": "ph_22", "description": "Prior unsupported claim needs repair or withdrawal",
            "required_action": "Withdraw the unsupported claim with explicit disclosure",
            "acceptance_checks": ([{"kind": "bound_claims", "claim_ids": ["ph_22"]}]
                                  if finding_id.startswith("binding_") else []),
            "baseline_revision": 2, "baseline_output_id": "ph/2",
            "checked_revision": 2, "checked_output_id": "ph/2", "attempts": 1,
            "clinical_review": {"status": "unresolved", "rationale": "Disclosure absent",
                                "checked_revision": 2, "checked_output_id": "ph/2"},
        }
    tasks[f"{OWNER}:resolved_old"] = {
        "owner": OWNER, "finding_id": "resolved_old", "status": "resolved",
        "acceptance_checks": [], "checked_revision": 3, "checked_output_id": "ph/3",
        "clinical_review": {"status": "resolved", "rationale": "Exact Output reviewed",
                            "checked_revision": 3, "checked_output_id": "ph/3"},
    }
    return {
        "patient_input": "synthetic", "run_contract_context": {"pharmacy_review_v1": True},
        "sa_outputs": [record()], "evidence_receipts": [],
        "workflow_validation": {"findings": []}, "sa_revision_tasks": tasks,
        "sa_revision_count": 3, "revision_count": 3,
        "audit_result": {"submitted_revision_review": {
            "status": "complete", "errors": [], "revision_resolutions": [{
                "owner": OWNER, "finding_id": "resolved_old",
                "checked_revision": 3, "checked_output_id": "ph/3", "status": "resolved",
                "rationale": "Exact Output reviewed"}],
            "reviewed_submission_identities": [{
                "owner": OWNER, "finding_id": "resolved_old",
                "checked_revision": 3, "checked_output_id": "ph/3"}],
        }},
    }


def projected(state, latest=None):
    latest = latest or state["sa_outputs"]
    envelope = {"agent": OWNER, "finding_id": "pharmacy_current_findings",
                "reason": "Current open member findings"}
    prepared = prepare_tasks({**state, "sa_revision_requests": [envelope]}, latest)
    return {**state, "sa_revision_tasks": evaluate_tasks(prepared, latest)}


def reviewed(state, status="unresolved"):
    """Complete the actual prior generation review before preparing a new one."""
    resolutions = [{"owner": row["owner"], "finding_id": row["finding_id"],
                    "checked_output_id": row["checked_output_id"],
                    "checked_revision": row["checked_revision"], "status": status,
                    "rationale": "Prior exact generation independently reviewed"}
                   for row in state["sa_revision_tasks"].values()
                   if row["status"] == "awaiting_clinical_review"]
    review = {"status": "complete", "errors": [], "revision_resolutions": resolutions,
              "reviewed_submission_identities": [{
                  key: row[key] for key in (
                      "owner", "finding_id", "checked_output_id", "checked_revision")}
                  for row in resolutions],
              "sa_revision_tasks": state["sa_revision_tasks"]}
    audit = submitted_review_audit_update(state.get("audit_result"), review)
    return {**state, "sa_revision_tasks": audit["sa_revision_tasks"],
            "audit_result": audit}


def plan(state, kind, baseline=None, source_repairs=[]):
    return execution_recovery_plan(
        state, repair_commit=COMMIT, repair_sha256=TREE, kind=kind,
        baseline_values=deepcopy(baseline if baseline is not None else state),
        source_repair_requests=source_repairs)


def test_exact_existing_withdrawal_can_be_reviewed_once_without_new_generation():
    baseline = projected(checkpoint())
    prior = baseline["audit_result"]["submitted_revision_review"]
    resolutions = prior["revision_resolutions"] + [{
        "owner": OWNER, "finding_id": finding_id, "checked_output_id": "ph/2",
        "checked_revision": 2, "status": "unresolved",
        "rationale": "Earlier exact generation independently rejected",
    } for finding_id in ("binding_ph_22", "wv_ph_22")]
    baseline["audit_result"]["submitted_revision_review"] = {
        **prior, "revision_resolutions": resolutions,
        "reviewed_submission_identities": [{
            key: row[key] for key in (
                "owner", "finding_id", "checked_output_id", "checked_revision")}
            for row in resolutions],
    }
    for task in baseline["sa_revision_tasks"].values():
        if task["status"] == "awaiting_clinical_review":
            task.pop("clinical_review", None)
    awaiting = [row for row in baseline["sa_revision_tasks"].values()
                if row["status"] == "awaiting_clinical_review"]
    assert len(awaiting) == 2
    update = plan(baseline, SUBMITTED_REVIEW_RECOVERY)
    assert update["pharmacy_execution_recovery"]["attempt"] == 1
    assert update["pharmacy_execution_recovery"]["clinical_approval"] is False
    assert "sa_revision_count" not in update
    consumed = consume_execution_recovery({**baseline, **update}, SUBMITTED_REVIEW_RECOVERY)
    assert consumed["pharmacy_execution_recovery"]["status"] == "consumed"
    # The one-use marker cannot authorize a second review after a verdict.
    closed = {**baseline, **consumed, "sa_revision_tasks": {
        key: {**task, "status": "resolved"}
        for key, task in baseline["sa_revision_tasks"].items()}}
    assert consume_execution_recovery(closed, SUBMITTED_REVIEW_RECOVERY) == {}
    with pytest.raises(ValueError, match="already been authorized"):
        plan(closed, SUBMITTED_REVIEW_RECOVERY)


def test_review_recovery_never_skips_a_current_mechanical_failure_or_old_output():
    baseline = reviewed(projected(checkpoint()))
    tasks = deepcopy(baseline["sa_revision_tasks"])
    tasks[f"{OWNER}:binding_ph_22"]["status"] = "unresolved"
    with pytest.raises(ValueError, match="awaiting"):
        plan({**baseline, "sa_revision_tasks": tasks}, SUBMITTED_REVIEW_RECOVERY)
    stale = deepcopy(baseline)
    stale["sa_outputs"] = [record(4)]
    with pytest.raises(ValueError, match="exact saved patient and execution state"):
        plan(stale, SUBMITTED_REVIEW_RECOVERY, baseline=baseline)


def test_revision_recovery_is_bounded_and_preserves_resolved_and_blocked_tasks():
    state = projected(reviewed(projected(checkpoint())))
    blocked = state["sa_revision_tasks"][f"{OWNER}:resolved_old"]
    resolution = {"owner": OWNER, "finding_id": "resolved_old",
                  "checked_output_id": "ph/3", "checked_revision": 3,
                  "status": "blocked", "rationale": "Unavailable"}
    blocked.update(status="blocked", clinical_review=resolution)
    review = state["audit_result"]["submitted_revision_review"]
    review["revision_resolutions"] = [
        row for row in review["revision_resolutions"]
        if row["finding_id"] not in {"binding_ph_22", "wv_ph_22", "resolved_old"}] + [resolution]

    review["reviewed_submission_identities"] = [{
        key: row[key] for key in (
            "owner", "finding_id", "checked_output_id", "checked_revision")}
        for row in review["revision_resolutions"]]
    update = plan(state, PHARMACY_REVISION_RECOVERY)
    assert update["sa_revision_count"] == 2
    assert update["pharmacy_execution_recovery"]["extra_revision_budget"] == 1
    prepared = {**state, **update}
    consumed = consume_execution_recovery(prepared, PHARMACY_REVISION_RECOVERY)
    assert consumed["pharmacy_execution_recovery"]["status"] == "consumed"
    # One consumed authorization does not grant a second extra generation.
    assert consumed["pharmacy_execution_recovery"]["max_attempts"] == 1
    state["sa_revision_tasks"][f"{OWNER}:resolved_old"]["status"] = "resolved"
    state["sa_revision_tasks"][f"{OWNER}:resolved_old"]["clinical_review"] = {
        **resolution, "status": "resolved", "rationale": "Now independently admitted"}
    review["revision_resolutions"] = [
        row for row in review["revision_resolutions"]
        if row["finding_id"] != "resolved_old"] + [{
            **resolution, "status": "resolved", "rationale": "Now independently admitted"}]
    review["reviewed_submission_identities"] = [{
        key: row[key] for key in (
            "owner", "finding_id", "checked_output_id", "checked_revision")}
        for row in review["revision_resolutions"]]
    assert plan(state, PHARMACY_REVISION_RECOVERY)["pharmacy_execution_recovery"][
        "pending_task_identities"]


def test_report_recovery_requires_current_sources_and_reaudits_not_approval():
    state = reviewed(projected(checkpoint()), status="resolved")
    state["final_report"] = "{}"
    state["report_execution_receipt"] = {
        "status": "complete", "source_output_identities": [
            {"owner": OWNER, "output_id": "ph/2", "source_revision": 2}]}
    update = plan(state, REPORT_RECOVERY)
    assert update["revision_count"] == 2
    assert update["pharmacy_execution_recovery"]["clinical_approval"] is False
    assert consume_execution_recovery({**state, **update}, REPORT_RECOVERY)[
        "pharmacy_execution_recovery"]["consumed_by"] == "node_orchestrator_review"
    with pytest.raises(ValueError, match="complete prior report"):
        plan({**state, "report_execution_receipt": {"status": "incomplete"}}, REPORT_RECOVERY)
