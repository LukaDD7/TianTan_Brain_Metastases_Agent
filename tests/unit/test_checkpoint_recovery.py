"""Terminal checkpoint recovery is one-use, exact-generation and fail-closed."""
from copy import deepcopy

import pytest

from core.checkpoint_recovery import (
    PHARMACY_REVISION_RECOVERY, REPORT_RECOVERY, SUBMITTED_REVIEW_RECOVERY,
    consume_execution_recovery, execution_recovery_plan, reconcile_execution_recovery,
)
from core.revision_review import submitted_review_audit_update
from core.revision_tracking import evaluate_tasks, prepare_tasks

OWNER = "oncology-pharmacy-specialist"
COMMIT = "a" * 40
TREE = "b" * 40


def record(revision=3):
    from tests.unit.test_submitted_revision_routing import pharmacy_output
    return {
        "agent": OWNER, "output_id": f"ph/{revision}", "source_revision": revision,
        "status": "success", "extraction_method": "tool_calls",
        "output": pharmacy_output(
            limitations="ph_22 withdrawn; its source did not support the prior recommendation."),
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


def pending_reconciliation_fixture():
    saved = checkpoint()
    saved["sa_revision_tasks"][f"{OWNER}:binding_ph_22"].update(
        checked_output_id="ph/3", checked_revision=3)
    saved["sa_revision_tasks"][f"{OWNER}:wv_ph_22"].update(
        checked_output_id="ph/3", checked_revision=3,
        baseline_output_id=None, baseline_revision=-1)
    saved["sa_revision_tasks"][f"{OWNER}:wv_ph_22"].pop("clinical_review")
    latest = deepcopy(saved["sa_outputs"])
    latest[0]["output"]["pharmacy_citations"] = [{
        "claim_id": "ph_35", "claim": "Current citation with an invalid binding"}]
    latest[0]["binding_findings"] = [{
        "claim_id": "ph_35", "reason": "missing_execution_handle",
        "recovery": "Read and cite exact evidence", "source_handle": None}]
    request = {"agent": OWNER, "finding_id": "pharmacy_current_findings"}
    prepared = prepare_tasks({**saved, "sa_revision_requests": [request]}, latest)
    baseline = {**saved, "sa_revision_tasks": evaluate_tasks(prepared, latest)}
    return saved, baseline, prepared


def test_pending_recovery_reconciliation_keeps_one_budget_and_new_bindings():
    saved, baseline, prepared = pending_reconciliation_fixture()
    original = plan({**baseline, "sa_revision_tasks": {
        key: row for key, row in prepared.items()
        if row["finding_id"] != "binding_ph_35"}},
        PHARMACY_REVISION_RECOVERY, baseline={**baseline, "sa_revision_tasks": {
            key: row for key, row in baseline["sa_revision_tasks"].items()
            if row["finding_id"] != "binding_ph_35"}}, prepared={
            key: row for key, row in prepared.items()
            if row["finding_id"] != "binding_ph_35"})
    active = {**saved, **original, "sa_revision_requests": [
        {"agent": OWNER, "finding_id": "pharmacy_current_findings"}],
              "sa_revision_tasks": {key: row for key, row in prepared.items()
                                    if row["finding_id"] != "binding_ph_35"}}
    old_history = deepcopy(active["audit_result"])
    old_sources = deepcopy(active["sa_outputs"])
    old_receipts = deepcopy(active["evidence_receipts"])
    update = reconcile_execution_recovery(
        active, PHARMACY_REVISION_RECOVERY, repair_commit=COMMIT,
        repair_sha256=TREE, baseline_values=baseline, prepared_tasks=prepared)
    marker = update["pharmacy_execution_recovery"]
    assert marker["status"] == "pending"
    assert marker["attempt"] == marker["max_attempts"] == 1
    assert marker["extra_revision_budget"] == 1
    assert marker["prior_sa_revision_count"] == saved["sa_revision_count"]
    assert update["sa_revision_count"] == saved["sa_revision_count"] - 1
    assert len(marker["pending_task_identities"]) == 3
    assert {row["finding_id"] for row in marker["pending_task_identities"]} == {
        "binding_ph_22", "wv_ph_22", "binding_ph_35"}
    assert next(row for row in marker["pending_task_identities"]
                if row["finding_id"] == "binding_ph_35")["checked_revision"] is None
    assert active["audit_result"] == old_history
    assert active["sa_outputs"] == old_sources
    assert active["evidence_receipts"] == old_receipts
    assert update["sa_revision_tasks"] == prepared
    consumed = consume_execution_recovery(
        {**active, **update}, PHARMACY_REVISION_RECOVERY)
    assert consumed["pharmacy_execution_recovery"]["status"] == "consumed"
    assert consume_execution_recovery(
        {**active, **update, **consumed}, PHARMACY_REVISION_RECOVERY) == {}
    with pytest.raises(ValueError, match="existing unused"):
        reconcile_execution_recovery(
            {**active, **consumed}, PHARMACY_REVISION_RECOVERY,
            repair_commit=COMMIT, repair_sha256=TREE,
            baseline_values=baseline, prepared_tasks=prepared)
    assert consume_execution_recovery(
        {**active, **update, **consumed}, PHARMACY_REVISION_RECOVERY) == {}


def test_pending_recovery_reconciliation_refuses_tampering_or_second_budget():
    saved, baseline, prepared = pending_reconciliation_fixture()
    active = {**saved, "sa_revision_count": saved["sa_revision_count"] - 1,
              "sa_revision_requests": [
        {"agent": OWNER, "finding_id": "pharmacy_current_findings"}],
              "sa_revision_tasks": prepared,
              "pharmacy_execution_recovery": {
                  "version": "1.0.0", "kind": PHARMACY_REVISION_RECOVERY,
                  "reviewed_repair_commit": COMMIT, "reviewed_repair_sha256": TREE,
                  "source_output_identities": [
                      {"owner": OWNER, "output_id": "ph/3", "source_revision": 3}],
                  "attempt": 1, "max_attempts": 1, "status": "pending",
                  "clinical_approval": False, "extra_revision_budget": 1,
                  "prior_sa_revision_count": saved["sa_revision_count"],
                  "pending_task_identities": [
                      {"owner": OWNER, "finding_id": "binding_ph_22"},
                      {"owner": OWNER, "finding_id": "wv_ph_22"}]}}

    def reconcile(state=active, prepared=prepared, baseline=baseline):
        return reconcile_execution_recovery(
            state, PHARMACY_REVISION_RECOVERY, repair_commit=COMMIT,
            repair_sha256=TREE, baseline_values=baseline, prepared_tasks=prepared)

    assert len(reconcile()["pharmacy_execution_recovery"]["pending_task_identities"]) == 3
    for field, value in (("status", "consumed"), ("attempt", 2),
                         ("max_attempts", 2), ("clinical_approval", True)):
        invalid = deepcopy(active)
        invalid["pharmacy_execution_recovery"][field] = value
        with pytest.raises(ValueError, match="one-use authorization|Physical replay requires"):
            reconcile(state=invalid)
    for field, value in (("extra_revision_budget", 2), ("prior_sa_revision_count", 0)):
        invalid = deepcopy(active)
        invalid["pharmacy_execution_recovery"][field] = value
        with pytest.raises(ValueError, match="generation budget"):
            reconcile(state=invalid)
    changed_sources = deepcopy(active)
    changed_sources["sa_outputs"] = [record(4)]
    with pytest.raises(ValueError, match="source Outputs"):
        reconcile(state=changed_sources)
    changed_baseline = deepcopy(baseline)
    changed_baseline["evidence_receipts"] = [{"receipt_id": "unauthorized"}]
    with pytest.raises(ValueError, match="exact saved patient and execution state"):
        reconcile(baseline=changed_baseline)
    without_request = deepcopy(active)
    without_request["sa_revision_requests"] = []
    with pytest.raises(ValueError, match="current pharmacy repair request"):
        reconcile(state=without_request)
    missing = {key: row for key, row in prepared.items()
               if row["finding_id"] != "binding_ph_35"}
    with pytest.raises(ValueError, match="cannot remove clinical tasks"):
        reconcile(prepared=missing)
    forged = deepcopy(prepared)
    forged[f"{OWNER}:binding_ph_35"].update(
        checked_output_id="ph/3", checked_revision=3)
    with pytest.raises(ValueError, match="unchecked current binding"):
        reconcile(prepared=forged)
    forged[f"{OWNER}:binding_ph_35"].update(
        checked_output_id="ph/999", checked_revision=999)
    with pytest.raises(ValueError, match="unchecked current binding"):
        reconcile(prepared=forged)
    rewritten = deepcopy(prepared)
    rewritten[f"{OWNER}:resolved_old"]["status"] = "pending"
    with pytest.raises(ValueError, match="unchecked current binding|invalid prior verdict"):
        reconcile(prepared=rewritten)
    changed_history = deepcopy(active)
    changed_history["audit_result"]["submitted_revision_review"][
        "revision_resolutions"] = []
    with pytest.raises(ValueError, match="complete prior independent review"):
        reconcile(state=changed_history)


def test_consumed_recovery_rebinds_same_output_without_another_generation():
    saved, baseline, prepared = pending_reconciliation_fixture()
    original = plan({**baseline, "sa_revision_tasks": {
        key: row for key, row in prepared.items()
        if row["finding_id"] != "binding_ph_35"}},
        PHARMACY_REVISION_RECOVERY, baseline={**baseline, "sa_revision_tasks": {
            key: row for key, row in baseline["sa_revision_tasks"].items()
            if row["finding_id"] != "binding_ph_35"}}, prepared={
            key: row for key, row in prepared.items()
            if row["finding_id"] != "binding_ph_35"})
    consumed = consume_execution_recovery({**saved, **original}, PHARMACY_REVISION_RECOVERY)
    active = {**saved, **original, **consumed, "sa_revision_requests": [
        {"agent": OWNER, "finding_id": "pharmacy_current_findings"}],
              "sa_revision_tasks": {key: row for key, row in prepared.items()
                                    if row["finding_id"] != "binding_ph_35"}}
    active["sa_revision_count"] = saved["sa_revision_count"]
    from core.checkpoint_recovery import physical_rebind_execution_recovery
    active["sa_revision_tasks"] = prepared
    active["sa_revision_tasks"][f"{OWNER}:binding_ph_35"].update(
        status="unresolved", checked_output_id="ph/3", checked_revision=3,
        mechanical_failures=["Claim lacks a valid executed read/source binding: ph_35"])
    active["sa_outputs"][0]["binding_findings"] = []
    active["sa_outputs"][0]["output"]["pharmacy_assessment"]["limitations"] += (
        " ph_35 withdrawn because the synthetic source was unavailable; "
        "remaining limitation: no direct evidence; next action: reassess after a direct read."
    )
    baseline["sa_outputs"] = active["sa_outputs"]
    update = physical_rebind_execution_recovery(
        active, repair_commit=COMMIT, repair_sha256=TREE,
        baseline_values=baseline, prepared_tasks=prepared)
    assert update["pharmacy_execution_recovery"]["status"] == "consumed"
    assert update["pharmacy_execution_recovery"]["physical_rebind_count"] == 1
    assert update["pharmacy_execution_recovery"]["extra_revision_budget"] == 1
    assert "sa_revision_count" not in update
    rebound = update["sa_revision_tasks"][f"{OWNER}:binding_ph_35"]
    assert rebound["status"] == "awaiting_clinical_review", rebound["mechanical_failures"]
    assert rebound["mechanical_failures"] == []
    assert rebound["current_workflow_finding_present"] is False
    assert consume_execution_recovery(
        {**active, **update}, PHARMACY_REVISION_RECOVERY) == {}
    with pytest.raises(ValueError, match="already been consumed|cannot replace"):
        physical_rebind_execution_recovery(
            {**active, **update}, repair_commit=COMMIT, repair_sha256=TREE,
            baseline_values=baseline, prepared_tasks=prepared)

    mechanical = deepcopy(active)
    key = f"{OWNER}:binding_ph_35"
    mechanical["sa_revision_tasks"][key].update(
        closure_policy="mechanical_absence", clinical_review=None,
        current_workflow_finding_present=True)
    mechanical["sa_outputs"][0]["output"]["pharmacy_citations"] = [{
        "claim_id": "ph_35", "claim": "Recovered synthetic claim",
        "evidence_handle": "Eexact-replayed-read"}]
    mechanical_baseline = {**deepcopy(baseline), "sa_outputs": mechanical["sa_outputs"],
                           "workflow_validation": {"findings": []}}
    rebound_update = physical_rebind_execution_recovery(
        mechanical, repair_commit=COMMIT, repair_sha256=TREE,
        baseline_values=mechanical_baseline, prepared_tasks=prepared)
    assert rebound_update["sa_revision_tasks"][key]["status"] == "awaiting_clinical_review"
    assert rebound_update["sa_revision_tasks"][key]["mechanical_failures"] == []
    assert rebound_update["pharmacy_execution_recovery"]["physical_rebind_count"] == 1
    import core.v9_orchestrator_graph as graph
    stable = {**mechanical, **rebound_update,
              "run_contract_context": {"pharmacy_review_v1": True,
                                       "pharmacy_execution_mode": "stable_v1"}}
    assert graph._stable_pharmacy_revision_exhausted(stable) is True

    tampered = deepcopy(prepared)
    tampered[f"{OWNER}:binding_ph_22"].update(status="awaiting_clinical_review",
        checked_output_id="ph/another-generation", checked_revision=999,
        baseline_output_id="ph/3", baseline_revision=3)
    invalid_source = deepcopy(active)
    invalid_source["sa_outputs"][0]["binding_findings"] = [{
        "claim_id": "ph_22", "reason": "missing_execution_handle",
        "recovery": "Read exact evidence", "source_handle": None}]
    with pytest.raises(ValueError, match="another pharmacy generation|auto-resolve"):
        physical_rebind_execution_recovery(
            invalid_source, repair_commit=COMMIT, repair_sha256=TREE,
            baseline_values=baseline, prepared_tasks=tampered)


def test_terminal_source_availability_uses_latest_output_per_specialist():
    from core.run_artifacts import has_unavailable_clinical_output
    failed_history = record()
    failed_history.update(status='degraded', extraction_method='error')
    assert not has_unavailable_clinical_output([failed_history, record(4)])
    latest_failed = record(4)
    latest_failed.update(status='degraded', extraction_method='error')
    assert has_unavailable_clinical_output([record(3), latest_failed])


def test_physical_replay_does_not_bypass_terminal_stop_or_incomplete_audit():
    from langgraph.graph import END
    from core.v9_orchestrator_graph import route_after_failure_arbitration
    state = {
        "final_report": "{}", "sa_completion_passed": True,
        "report_execution_receipt": {"status": "complete"},
        "failure_arbitration_stage_counts": {"clinical_source_repair": 2},
        "failure_arbitration_decision": {
            "failure_stage": "clinical_source_repair", "action": "stop"},
        "pharmacy_execution_recovery": {"physical_rebind_count": 1},
        "audit_result": {"audit_execution_status": "complete"},
    }
    assert route_after_failure_arbitration(state) == END
    no_report = {**state, "final_report": None,
                 "failure_arbitration_decision": {
                     "failure_stage": "report_execution", "action": "stop"},
                 "report_execution_receipt": {"status": "incomplete"}}
    assert route_after_failure_arbitration(no_report) == END


@pytest.mark.parametrize("destination,awaiting", [
    ("node_submitted_revision_review", True),
    ("node_orchestrator_sa_preflight_review", False),
])
def test_physical_rebind_checkpoint_reopens_at_its_legal_destination(
        tmp_path, destination, awaiting):
    from langgraph.graph import END, START, StateGraph
    import core.v9_orchestrator_graph as graph
    from core.trace_recorder import make_sqlite_checkpointer
    from core.v9_state import MDTState

    builder = StateGraph(MDTState)
    builder.add_node("setup", lambda state: {})
    for name in ("node_workflow_validation", "node_submitted_revision_review",
                 "node_orchestrator_sa_preflight_review",
                 "node_orchestrator_failure_arbitration", "node_cross_validate"):
        builder.add_node(name, lambda state: {})
    builder.add_edge(START, "setup")
    builder.add_edge("setup", "node_workflow_validation")
    builder.add_conditional_edges(
        "node_workflow_validation", graph.route_after_workflow_validation,
        {"node_submitted_revision_review": "node_submitted_revision_review",
         "node_orchestrator_sa_preflight_review": "node_orchestrator_sa_preflight_review",
         "node_orchestrator_failure_arbitration": "node_orchestrator_failure_arbitration"})
    builder.add_edge("node_submitted_revision_review", END)
    builder.add_edge("node_orchestrator_failure_arbitration", END)
    builder.add_edge("node_orchestrator_sa_preflight_review", "node_cross_validate")
    builder.add_edge("node_cross_validate", END)
    db_path = str(tmp_path / "physical_resume.db")
    config = {"configurable": {"thread_id": "physical-resume"}}
    app = builder.compile(checkpointer=make_sqlite_checkpointer(db_path),
                          interrupt_before=["node_cross_validate"])
    app.invoke({}, config)
    values = checkpoint()
    for task in values["sa_revision_tasks"].values():
        task["status"] = "resolved"
    if awaiting:
        values["sa_revision_tasks"][f"{OWNER}:binding_ph_22"].update(
            status="awaiting_clinical_review", checked_output_id="ph/3", checked_revision=3,
            clinical_review=None)
    app.update_state(config, values, as_node="node_workflow_validation")

    resumed_app = builder.compile(checkpointer=make_sqlite_checkpointer(db_path),
                                  interrupt_before=["node_cross_validate"])
    resumed = resumed_app.get_state(config)
    assert resumed.next == (destination,)
    if not awaiting:
        list(resumed_app.stream(None, config))
        downstream = builder.compile(
            checkpointer=make_sqlite_checkpointer(db_path)).get_state(config)
        assert downstream.next == ("node_cross_validate",)


def test_physical_replay_reviews_carried_forward_disclosures_without_rev3(tmp_path, monkeypatch):
    from core.checkpoint_recovery import rebase_current_output_review_tasks
    state = checkpoint()
    state["sa_outputs"] = [record(2), record(3)]
    disclosure = {
        "owner": OWNER, "finding_id": "wv_disclosure", "status": "pending",
        "target_field": "evidence_obligations.P-01", "acceptance_checks": [],
        "closure_policy": "clinical_review", "baseline_output_id": "ph/3",
        "baseline_revision": 3, "attempts": 1, "clinical_review": None,
        "superseded_clinical_reviews": [{
            "owner": OWNER, "finding_id": "wv_disclosure", "status": "resolved",
            "rationale": "Truthful limitation on rev2", "checked_output_id": "ph/2",
            "checked_revision": 2,
        }],
    }
    rejected = {
        "owner": OWNER, "finding_id": "wv_quote", "status": "unresolved",
        "target_field": "fact_checks.current_medications.source_quote",
        "acceptance_checks": [], "closure_policy": "mechanical_absence",
        "baseline_output_id": "ph/2", "baseline_revision": 2,
        "checked_output_id": "ph/3", "checked_revision": 3,
        "current_workflow_finding_present": True,
        "clinical_review": {"owner": OWNER, "finding_id": "wv_quote",
                            "status": "unresolved", "rationale": "Quote is not verbatim",
                            "checked_output_id": "ph/3", "checked_revision": 3},
    }
    state["sa_revision_tasks"] = {f"{OWNER}:wv_disclosure": disclosure,
                                  f"{OWNER}:wv_quote": rejected}
    state["audit_result"]["submitted_revision_review"].update(
        revision_resolutions=[rejected["clinical_review"]],
        reviewed_submission_identities=[{key: rejected[key] for key in (
            "owner", "finding_id", "checked_output_id", "checked_revision")}])
    state["pharmacy_execution_recovery"] = {
        "version": "1.0.0", "kind": PHARMACY_REVISION_RECOVERY,
        "reviewed_repair_commit": COMMIT, "reviewed_repair_sha256": TREE,
        "source_output_identities": [{"owner": OWNER, "output_id": "ph/3",
                                      "source_revision": 3}],
        "attempt": 1, "max_attempts": 1, "extra_revision_budget": 1,
        "status": "consumed", "consumed_by": "node_prepare_sa_revisions",
        "clinical_approval": False, "physical_rebind_count": 1,
        "physical_rebind_repair_commit": COMMIT,
        "physical_rebind_repair_sha256": TREE,
    }

    pending = rebase_current_output_review_tasks(state["sa_revision_tasks"], [record(3)])
    assert pending[f"{OWNER}:wv_disclosure"]["baseline_revision"] == 2
    evaluated = evaluate_tasks(pending, [record(3)], {"findings": [{
        "owner": OWNER, "finding_id": "wv_quote", "kind": "patient_fact",
        "location": rejected["target_field"], "description": "Quote remains non-verbatim",
        "repair_instruction": "Use exact patient-record text",
    }]})
    assert evaluated[f"{OWNER}:wv_disclosure"]["status"] == "awaiting_clinical_review"
    assert evaluated[f"{OWNER}:wv_quote"]["status"] == "unresolved"
    baseline = {**state, "sa_revision_tasks": evaluated}
    update = execution_recovery_plan(
        baseline, repair_commit=COMMIT, repair_sha256=TREE,
        kind=SUBMITTED_REVIEW_RECOVERY, baseline_values=baseline)
    marker = update["pharmacy_execution_recovery"]
    assert marker["kind"] == SUBMITTED_REVIEW_RECOVERY
    assert marker["physical_rebind_count"] == 1
    assert "sa_revision_count" not in update
    actual = {**state, **update, "sa_revision_tasks": baseline["sa_revision_tasks"],
              "workflow_validation": baseline["workflow_validation"]}
    assert state["sa_revision_tasks"][f"{OWNER}:wv_disclosure"]["status"] == "pending"
    assert actual["sa_revision_tasks"][f"{OWNER}:wv_disclosure"]["status"] == "awaiting_clinical_review"

    from langgraph.graph import END, START, StateGraph
    import core.v9_orchestrator_graph as graph
    from core.trace_recorder import make_sqlite_checkpointer
    from core.v9_state import MDTState

    def review_current(current):
        return consume_execution_recovery(current, SUBMITTED_REVIEW_RECOVERY)

    builder = StateGraph(MDTState)
    builder.add_node("setup", lambda current: {})
    builder.add_node("node_workflow_validation", lambda current: {})
    builder.add_node("node_submitted_revision_review", review_current)
    builder.add_node("node_orchestrator_sa_preflight_review", lambda current: {})
    builder.add_node("node_orchestrator_failure_arbitration", lambda current: {})
    builder.add_edge(START, "setup")
    builder.add_edge("setup", "node_workflow_validation")
    builder.add_conditional_edges(
        "node_workflow_validation", graph.route_after_workflow_validation,
        {"node_submitted_revision_review": "node_submitted_revision_review",
         "node_orchestrator_sa_preflight_review": "node_orchestrator_sa_preflight_review",
         "node_orchestrator_failure_arbitration": "node_orchestrator_failure_arbitration"})
    builder.add_edge("node_submitted_revision_review", END)
    builder.add_edge("node_orchestrator_sa_preflight_review", END)
    builder.add_edge("node_orchestrator_failure_arbitration", END)
    db_path = str(tmp_path / "review_recovery.db")
    config = {"configurable": {"thread_id": "review-recovery"}}
    app = builder.compile(checkpointer=make_sqlite_checkpointer(db_path))
    app.invoke(state, config)
    app.update_state(
        config, graph._submitted_review_recovery_update(update, baseline),
        as_node="node_workflow_validation")
    resumed_app = builder.compile(checkpointer=make_sqlite_checkpointer(db_path))
    resumed = resumed_app.get_state(config)
    assert resumed.next == ("node_submitted_revision_review",)
    monkeypatch.setattr(graph, "recovery_sha256", lambda commit: TREE)
    assert graph._pending_nonpharmacy_recovery_required(resumed.values["pharmacy_execution_recovery"])
    assert graph._revalidate_pending_nonpharmacy_recovery(resumed, COMMIT) == {}
    assert resumed.values["sa_revision_tasks"] == evaluated
    assert resumed.values["workflow_validation"] == baseline["workflow_validation"]
    assert resumed.values["sa_outputs"] == state["sa_outputs"]
    assert resumed.values["sa_revision_count"] == state["sa_revision_count"]
    assert resumed.values["revision_count"] == state["revision_count"]
    list(resumed_app.stream(None, config))
    finished = builder.compile(
        checkpointer=make_sqlite_checkpointer(db_path)).get_state(config)
    assert finished.next == ()
    assert finished.values["pharmacy_execution_recovery"]["status"] == "consumed"
    assert finished.values["pharmacy_execution_recovery"]["physical_rebind_count"] == 1

    consumed = consume_execution_recovery(actual, SUBMITTED_REVIEW_RECOVERY)
    assert consumed["pharmacy_execution_recovery"]["consumed_by"] == "node_submitted_revision_review"
    with pytest.raises(ValueError, match="already been authorized"):
        execution_recovery_plan(
            {**actual, **consumed}, repair_commit=COMMIT,
            repair_sha256=TREE, kind=SUBMITTED_REVIEW_RECOVERY,
            baseline_values=baseline)
    for verdict in ("missing", "mismatched"):
        invalid = deepcopy(baseline)
        if verdict == "missing":
            invalid["audit_result"]["submitted_revision_review"]["revision_resolutions"] = []
            invalid["audit_result"]["submitted_revision_review"]["reviewed_submission_identities"] = []
        else:
            invalid["audit_result"]["submitted_revision_review"]["revision_resolutions"][0][
                "rationale"] = "Different audit rationale"
        with pytest.raises(ValueError, match="exact recorded negative verdict"):
            execution_recovery_plan(
                invalid, repair_commit=COMMIT, repair_sha256=TREE,
                kind=SUBMITTED_REVIEW_RECOVERY, baseline_values=baseline)


def test_terminal_recovery_reducer_matches_the_pending_marker_and_stops_before_sa(monkeypatch):
    """Exercise the real prepared-state reducer, not just dictionary overlays."""
    import core.v9_orchestrator_graph as graph
    saved = checkpoint()
    old = deepcopy(saved["sa_revision_tasks"][f"{OWNER}:resolved_old"])
    saved["sa_revision_tasks"][f"{OWNER}:binding_ph_22"].update(
        checked_output_id="ph/3", checked_revision=3,
        closure_policy="mechanical_absence", current_workflow_finding_present=True)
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


def test_pending_report_recovery_revalidates_and_consumes_after_recompile(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from langgraph.graph import END, START, StateGraph
    import core.v9_orchestrator_graph as graph
    from core.trace_recorder import make_sqlite_checkpointer
    from core.v9_state import MDTState

    state = reviewed(projected(checkpoint()), status="resolved")
    state["final_report"] = "{}"
    state["report_execution_receipt"] = {
        "status": "complete", "source_output_identities": [
            {"owner": OWNER, "output_id": "ph/2", "source_revision": 2}]}
    update = plan(state, REPORT_RECOVERY)

    def report(current):
        return consume_execution_recovery(current, REPORT_RECOVERY)

    builder = StateGraph(MDTState)
    builder.add_node("setup", lambda current: {})
    builder.add_node("node_orchestrator_failure_arbitration", lambda current: {})
    builder.add_node("node_orchestrator_review", report)
    builder.add_edge(START, "setup")
    builder.add_edge("setup", "node_orchestrator_failure_arbitration")
    builder.add_edge("node_orchestrator_failure_arbitration", "node_orchestrator_review")
    builder.add_edge("node_orchestrator_review", END)
    db_path = str(tmp_path / "report_recovery.db")
    config = {"configurable": {"thread_id": "report-recovery"}}
    app = builder.compile(checkpointer=make_sqlite_checkpointer(db_path),
                          interrupt_before=["node_orchestrator_review"])
    app.invoke(state, config)
    app.update_state(config, update, as_node="node_orchestrator_failure_arbitration")

    resumed_app = builder.compile(checkpointer=make_sqlite_checkpointer(db_path))
    resumed = resumed_app.get_state(config)
    assert resumed.next == ("node_orchestrator_review",)
    monkeypatch.setattr(graph, "recovery_sha256", lambda commit: TREE)
    assert graph._revalidate_pending_nonpharmacy_recovery(resumed, COMMIT) == {}
    unchanged = resumed_app.get_state(config)
    assert unchanged.values["revision_count"] == update["revision_count"]
    assert unchanged.values["sa_revision_count"] == state["sa_revision_count"]
    assert unchanged.values["sa_revision_tasks"] == state["sa_revision_tasks"]

    with pytest.raises(ValueError, match="original reviewed repair identity"):
        graph._revalidate_pending_nonpharmacy_recovery(resumed, "c" * 40)
    monkeypatch.setattr(graph, "recovery_sha256", lambda commit: "c" * 40)
    with pytest.raises(ValueError, match="original reviewed repair identity"):
        graph._revalidate_pending_nonpharmacy_recovery(resumed, COMMIT)
    monkeypatch.setattr(graph, "recovery_sha256", lambda commit: TREE)
    with pytest.raises(ValueError, match="exact next graph destination"):
        graph._revalidate_pending_nonpharmacy_recovery(
            SimpleNamespace(values=resumed.values, next=("node_gate_3",)), COMMIT)
    wrong_kind = deepcopy(resumed.values)
    wrong_kind["pharmacy_execution_recovery"]["kind"] = PHARMACY_REVISION_RECOVERY
    with pytest.raises(ValueError, match="review or report authorization"):
        graph._revalidate_pending_nonpharmacy_recovery(
            SimpleNamespace(values=wrong_kind, next=resumed.next), COMMIT)
    changed_source = deepcopy(resumed.values)
    changed_source["sa_outputs"] = [record(4)]
    with pytest.raises(ValueError, match="authorized source Outputs"):
        graph._revalidate_pending_nonpharmacy_recovery(
            SimpleNamespace(values=changed_source, next=resumed.next), COMMIT)

    list(resumed_app.stream(None, config))
    finished = builder.compile(
        checkpointer=make_sqlite_checkpointer(db_path)).get_state(config)
    assert finished.next == ()
    assert finished.values["pharmacy_execution_recovery"]["status"] == "consumed"
    assert finished.values["pharmacy_execution_recovery"]["consumed_by"] == "node_orchestrator_review"
    assert finished.values["revision_count"] == update["revision_count"]
    assert finished.values["sa_revision_count"] == state["sa_revision_count"]
    assert consume_execution_recovery(finished.values, REPORT_RECOVERY) == {}


def test_legacy_checkpoint_without_marker_can_physical_rebind_once():
    from core.checkpoint_recovery import physical_rebind_execution_recovery
    import core.v9_orchestrator_graph as graph

    saved, baseline, prepared = pending_reconciliation_fixture()
    active = {**saved, "sa_revision_requests": [
        {"agent": OWNER, "finding_id": "pharmacy_current_findings"}],
        "sa_revision_tasks": prepared}
    active["sa_revision_tasks"][f"{OWNER}:binding_ph_35"].update(
        status="unresolved", checked_output_id="ph/3", checked_revision=3,
        mechanical_failures=["Claim lacks a valid executed read/source binding: ph_35"])
    active["sa_outputs"][0]["binding_findings"] = []
    active["sa_outputs"][0]["output"]["pharmacy_assessment"]["limitations"] += (
        " ph_35 withdrawn because the synthetic source was unavailable; "
        "remaining limitation: no direct evidence; next action: reassess after a direct read.")
    baseline["sa_outputs"] = active["sa_outputs"]

    terminal = {"is_terminal": True, "terminal_recovery_requested": False}
    assert graph._physical_rebind_required({}, **terminal)
    assert graph._physical_rebind_required({
        "kind": PHARMACY_REVISION_RECOVERY, "status": "consumed"}, **terminal)
    assert not graph._physical_rebind_required({
        "kind": PHARMACY_REVISION_RECOVERY, "status": "pending"}, **terminal)
    assert not graph._physical_rebind_required({
        "kind": REPORT_RECOVERY, "status": "consumed"}, **terminal)
    assert not graph._physical_rebind_required(
        {}, is_terminal=False, terminal_recovery_requested=False)
    assert not graph._physical_rebind_required(
        {}, is_terminal=True, terminal_recovery_requested=True)

    update = physical_rebind_execution_recovery(
        active, repair_commit=COMMIT, repair_sha256=TREE,
        baseline_values=baseline, prepared_tasks=prepared)
    marker = update["pharmacy_execution_recovery"]
    assert marker["physical_rebind_count"] == 1
    assert marker["extra_revision_budget"] == 0
    assert marker["status"] == "consumed"
    assert "sa_revision_count" not in update
    assert update["sa_revision_tasks"][f"{OWNER}:binding_ph_35"]["status"] == "awaiting_clinical_review"
    assert not graph._physical_rebind_required(marker, **terminal)
    with pytest.raises(ValueError, match="already been consumed|cannot replace"):
        physical_rebind_execution_recovery(
            {**active, **update}, repair_commit=COMMIT, repair_sha256=TREE,
            baseline_values=baseline, prepared_tasks=prepared)
