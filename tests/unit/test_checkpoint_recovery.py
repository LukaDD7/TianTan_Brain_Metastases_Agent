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


def plan(state, kind, baseline=None, source_repairs=[], prepared=None):
    return execution_recovery_plan(
        state, repair_commit=COMMIT, repair_sha256=TREE, kind=kind,
        baseline_values=deepcopy(baseline if baseline is not None else state),
        source_repair_requests=source_repairs,
        prepared_tasks=deepcopy(prepared))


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


def test_revision_recovery_preserves_historical_exact_closures_and_current_failures():
    """A later Output must not invalidate earlier exact-generation verdicts."""
    state = checkpoint()
    old = state["sa_revision_tasks"][f"{OWNER}:resolved_old"]
    old.update(checked_output_id="ph/1", checked_revision=1)
    old["clinical_review"].update(checked_output_id="ph/1", checked_revision=1)
    state["sa_outputs"].insert(0, record(1))
    review = state["audit_result"]["submitted_revision_review"]
    for name in ("revision_resolutions", "reviewed_submission_identities"):
        review[name][0].update(checked_output_id="ph/1", checked_revision=1)

    # The saved terminal ledger already has a negative mechanical verdict for
    # the current revision. Projection may reset it to a pending repair request,
    # but may neither relabel it as clinical approval nor rebind old closures.
    current = state["sa_revision_tasks"][f"{OWNER}:binding_ph_22"]
    current.update(checked_output_id="ph/3", checked_revision=3)
    current.pop("clinical_review", None)
    current["baseline_revision"] = -1
    current["baseline_output_id"] = None
    state["sa_revision_tasks"][f"{OWNER}:wv_ph_22"]["status"] = "unresolved"
    for key, task in state["sa_revision_tasks"].items():
        if task["status"] == "unresolved":
            task.update(baseline_output_id=None, baseline_revision=-1,
                        checked_output_id="ph/3", checked_revision=3)
            task.pop("clinical_review", None)
    baseline = projected(state)
    prepared = prepare_tasks({**state, "sa_revision_requests": [{
        "agent": OWNER, "finding_id": "pharmacy_current_findings"}]}, state["sa_outputs"])
    state = {**baseline, "sa_revision_tasks": prepared}
    baseline["sa_revision_tasks"] = evaluate_tasks(prepared, state["sa_outputs"])
    current = baseline["sa_revision_tasks"][f"{OWNER}:binding_ph_22"]
    assert current["status"] == "pending"
    assert (current["checked_output_id"], current["checked_revision"]) == ("ph/3", 3)
    assert baseline["sa_revision_tasks"][f"{OWNER}:resolved_old"] == old
    update = plan(state, PHARMACY_REVISION_RECOVERY,
                  baseline=baseline, prepared=prepared)
    prepared = {**baseline, **update, "sa_revision_tasks": prepared}
    prepared_tasks = deepcopy(prepared["sa_revision_tasks"])
    marker = update["pharmacy_execution_recovery"]["pending_task_identities"]
    assert consume_execution_recovery(prepared, PHARMACY_REVISION_RECOVERY)[
        "pharmacy_execution_recovery"]["status"] == "consumed"
    assert marker == [{
        "owner": OWNER, "finding_id": finding_id,
        "checked_output_id": "ph/3", "checked_revision": 3,
        "baseline_output_id": None, "baseline_revision": -1, "attempts": 1,
    } for finding_id in ("binding_ph_22", "wv_ph_22")]
    consumed = consume_execution_recovery(prepared, PHARMACY_REVISION_RECOVERY)
    prepared.update(consumed)
    assert consume_execution_recovery(prepared, PHARMACY_REVISION_RECOVERY) == {}
    unknown = deepcopy(state)
    unknown["sa_revision_tasks"][f"{OWNER}:resolved_old"]["clinical_review"][
        "checked_output_id"] = "ph/not-in-history"
    with pytest.raises(ValueError, match="cannot reopen a resolved or admitted task"):
        plan(unknown, PHARMACY_REVISION_RECOVERY, baseline=baseline)


def test_terminal_recovery_reducer_matches_the_pending_marker_and_stops_before_sa(monkeypatch):
    """Exercise the real prepared-state reducer, not just dictionary overlays."""
    import core.v9_orchestrator_graph as graph
    saved = checkpoint()
    old = deepcopy(saved["sa_revision_tasks"][f"{OWNER}:resolved_old"])
    saved["sa_revision_tasks"][f"{OWNER}:binding_ph_22"].update(
        checked_output_id="ph/3", checked_revision=3)
    latest = deepcopy(saved["sa_outputs"])
    latest[0]["output"]["pharmacy_citations"] = [{
        "claim_id": "ph_35", "claim": "Current citation with an invalid binding"}]
    latest[0]["binding_findings"] = [{
        "claim_id": "ph_35", "reason": "missing_execution_handle",
        "recovery": "Read and cite exact evidence", "source_handle": None}]
    request = {"agent": OWNER, "finding_id": "pharmacy_current_findings"}
    saved["sa_revision_tasks"].pop(f"{OWNER}:wv_ph_22")
    pending = prepare_tasks({**saved, "sa_revision_requests": [request]}, latest)
    baseline = {**saved, "sa_revision_tasks": evaluate_tasks(pending, latest)}
    update = plan({**saved, "sa_revision_tasks": pending},
                  PHARMACY_REVISION_RECOVERY, baseline=baseline, prepared=pending)
    recovered = {**saved, **update, "sa_revision_tasks": pending,
                 "sa_revision_requests": [request]}

    monkeypatch.setattr(graph, "_latest_sa_outputs", lambda rows: latest)

    def fail_before_llm(*args, **kwargs):
        raise AssertionError("The SA generation boundary must not be crossed")

    monkeypatch.setattr(graph, "call_specialist", fail_before_llm)
    monkeypatch.setattr(graph, "node_submitted_revision_review", fail_before_llm)
    result = graph.node_prepare_sa_revisions(recovered)
    assert result["pharmacy_execution_recovery"]["status"] == "consumed"
    assert result["pharmacy_execution_recovery"]["clinical_approval"] is False
    assert result["sa_revision_tasks"] == pending
    assert {row["finding_id"] for row in result["sa_revision_tasks"].values()
            if row["status"] == "pending"} == {"binding_ph_22", "binding_ph_35"}
    assert result["sa_revision_tasks"][f"{OWNER}:binding_ph_35"].get("checked_revision") is None


def test_revision_recovery_retains_new_current_binding_findings():
    """Authorize the prepared, not merely evaluated, pending task identities."""
    saved = checkpoint()
    old = deepcopy(saved["sa_revision_tasks"][f"{OWNER}:resolved_old"])
    # The old finding was independently rejected on rev2, then mechanically
    # checked again on rev3. Its next prepared repair retains both identities.
    saved["sa_revision_tasks"][f"{OWNER}:binding_ph_22"].update(
        checked_output_id="ph/3", checked_revision=3)
    latest = deepcopy(saved["sa_outputs"])
    latest[0]["output"]["pharmacy_citations"] = [{
        "claim_id": "ph_35", "claim": "Current citation with an invalid binding"}]
    latest[0]["binding_findings"] = [{
        "claim_id": "ph_35", "reason": "missing_execution_handle",
        "recovery": "Read and cite exact evidence", "source_handle": None}]
    requests = [{
        "agent": OWNER, "finding_id": finding_id, "evaluate_current": True,
        "reason": "Current binding must be read", "instruction": "Read and cite exact evidence",
        "acceptance_checks": [{"kind": "bound_claims", "path": "", "claim_ids": [claim_id]}],
    } for finding_id, claim_id in (("binding_ph_22", "ph_22"), ("binding_ph_35", "ph_35"))]
    pending = prepare_tasks({**saved, "sa_revision_requests": requests}, latest)
    assert pending[f"{OWNER}:binding_ph_22"]["baseline_revision"] == 2
    assert pending[f"{OWNER}:binding_ph_22"]["checked_revision"] == 3
    assert pending[f"{OWNER}:binding_ph_35"]["baseline_revision"] == -1
    evaluated = evaluate_tasks(pending, latest)
    for finding_id, expected in (("binding_ph_22", "pending"),
                                 ("binding_ph_35", "unresolved")):
        assert pending[f"{OWNER}:{finding_id}"]["status"] == "pending"
        # Re-evaluating an already checked current Output is a no-op. Only the
        # newly observed binding has a first mechanical verdict in the baseline.
        assert evaluated[f"{OWNER}:{finding_id}"]["status"] == expected
    # A new current binding has not yet been mechanically checked. The older
    # binding retains its exact rev3 checked identity even though its next
    # repair baseline is the independently rejected rev2.
    assert pending[f"{OWNER}:binding_ph_35"].get("checked_output_id") is None
    assert pending[f"{OWNER}:binding_ph_35"].get("checked_revision") is None
    # Mirror the actual CLI: values is the pending projection handed to the SA;
    # baseline_values is its evaluated mechanical counterpart.
    values = {**saved, "sa_revision_tasks": pending}
    baseline = {**saved, "sa_revision_tasks": evaluated}
    update = plan(values, PHARMACY_REVISION_RECOVERY,
                  baseline=baseline, prepared=pending)
    assert update["sa_revision_tasks"][f"{OWNER}:resolved_old"] == old
    assert update["pharmacy_execution_recovery"]["clinical_approval"] is False
    marker = update["pharmacy_execution_recovery"]["pending_task_identities"]
    assert {row["finding_id"] for row in marker} == {"binding_ph_22", "binding_ph_35"}
    assert next(row for row in marker if row["finding_id"] == "binding_ph_35") == {
        "owner": OWNER, "finding_id": "binding_ph_35",
        "checked_output_id": None, "checked_revision": None,
        "baseline_output_id": None, "baseline_revision": -1, "attempts": 0,
    }
    consumed = consume_execution_recovery(
        {**values, **update, "sa_revision_tasks": pending}, PHARMACY_REVISION_RECOVERY)
    assert consumed["pharmacy_execution_recovery"]["status"] == "consumed"
    missing = {key: row for key, row in pending.items()
               if key != f"{OWNER}:binding_ph_35"}
    with pytest.raises(ValueError, match="cannot remove clinical tasks"):
        plan(values, PHARMACY_REVISION_RECOVERY, baseline=baseline, prepared=missing)
    for finding_id in ("binding_ph_22", "binding_ph_35"):
        invalid = deepcopy(values)
        invalid["sa_revision_tasks"][f"{OWNER}:{finding_id}"].update(
            checked_output_id="ph/999", checked_revision=999)
        with pytest.raises(ValueError, match="pending or awaiting task is not bound"):
            plan(invalid, PHARMACY_REVISION_RECOVERY, baseline=baseline, prepared=pending)
    unbound_old = deepcopy(values)
    unbound_old["sa_revision_tasks"][f"{OWNER}:resolved_old"].update(
        checked_output_id=None, checked_revision=None)
    with pytest.raises(ValueError, match="exact checked source-generation identities"):
        plan(unbound_old, PHARMACY_REVISION_RECOVERY, baseline=baseline, prepared=pending)
    positive = deepcopy(values)
    positive["sa_revision_tasks"][f"{OWNER}:binding_ph_22"].update(
        checked_output_id="ph/3", checked_revision=3)
    positive["sa_revision_tasks"][f"{OWNER}:binding_ph_22"]["clinical_review"] = {
        "status": "resolved", "checked_output_id": "ph/3", "checked_revision": 3}
    with pytest.raises(ValueError, match="invalid prior verdict"):
        plan(positive, PHARMACY_REVISION_RECOVERY, baseline=baseline, prepared=pending)
    half_bound = deepcopy(values)
    half_bound["sa_revision_tasks"][f"{OWNER}:binding_ph_35"]["checked_revision"] = 3
    with pytest.raises(ValueError, match="exact checked source-generation identities"):
        plan(half_bound, PHARMACY_REVISION_RECOVERY, baseline=baseline, prepared=pending)


def test_revision_recovery_requires_open_task_on_the_current_output():
    state = checkpoint()
    state["sa_revision_tasks"][f"{OWNER}:binding_ph_22"].update(
        status="pending", checked_output_id="ph/not-current", checked_revision=99)
    state["sa_revision_tasks"][f"{OWNER}:wv_ph_22"]["status"] = "resolved"
    state["sa_revision_tasks"][f"{OWNER}:wv_ph_22"]["clinical_review"].update(
        status="resolved", checked_output_id="ph/2", checked_revision=2)
    review = state["audit_result"]["submitted_revision_review"]
    review["revision_resolutions"].append({
        "owner": OWNER, "finding_id": "wv_ph_22", "checked_output_id": "ph/2",
        "checked_revision": 2, "status": "resolved", "rationale": "Exact prior Output reviewed"})
    review["reviewed_submission_identities"].append({
        "owner": OWNER, "finding_id": "wv_ph_22",
        "checked_output_id": "ph/2", "checked_revision": 2})
    with pytest.raises(ValueError, match="pending or awaiting task is not bound"):
        plan(state, PHARMACY_REVISION_RECOVERY)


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
