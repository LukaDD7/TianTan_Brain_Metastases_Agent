"""Reviewed negative pharmacy tasks must reach bounded local repair."""
from copy import deepcopy

from core.local_pharmacy_patch import eligible_pharmacy_patch_task
from core.revision_tracking import apply_audit_resolutions, prepare_tasks
from core.v9_orchestrator_graph import (
    _sa_revision_budget_allows, node_prepare_quality_repair, node_prepare_sa_revisions,
    route_after_submitted_revision_review,
)
from tests.unit.test_local_pharmacy_patch import fixture


def test_negative_reviewed_task_stays_unresolved_for_reserved_revision():
    context, _, _, record = fixture()
    key = "oncology-pharmacy-specialist:binding_ph_1"
    task = {
        "owner": "oncology-pharmacy-specialist", "finding_id": "binding_ph_1",
        "target_field": "ph_1", "status": "awaiting_clinical_review",
        "checked_output_id": record["output_id"], "checked_revision": 3,
        "acceptance_checks": [],
    }
    resolved = apply_audit_resolutions({key: task}, [{
        "owner": task["owner"], "finding_id": task["finding_id"],
        "status": "unresolved", "rationale": "Read receipt continuation remains incomplete",
    }])[key]
    assert resolved["status"] == "unresolved"
    assert _sa_revision_budget_allows({
        "sa_revision_count": 2, "sa_revision_tasks": {key: resolved}})


def test_reviewed_negative_pharmacy_tasks_route_to_local_patch():
    context, _, _, record = fixture()
    key = "oncology-pharmacy-specialist:binding_ph_1"
    task = {
        "owner": "oncology-pharmacy-specialist", "finding_id": "binding_ph_1",
        "target_field": "ph_1", "status": "unresolved",
        "baseline_output_id": record["output_id"], "baseline_revision": 3,
        "checked_output_id": record["output_id"], "checked_revision": 3,
        "clinical_review": {
            "status": "unresolved", "rationale": "Exact source continuation is still required",
            "checked_output_id": record["output_id"], "checked_revision": 3,
        },
        "acceptance_checks": [{"kind": "bound_claims", "path": "", "claim_ids": ["ph_1"]}],
    }
    state = {
        "patient_input": "synthetic", "run_contract_context": context,
        "sa_outputs": [record], "sa_revision_tasks": {key: task},
        "workflow_validation": {"findings": []},
        "audit_result": {"submitted_revision_review": {"status": "complete"}},
        "sa_revision_count": 2,
    }
    state["sa_revision_tasks"] = prepare_tasks(state, [record])
    assert route_after_submitted_revision_review(state) == "node_prepare_quality_repair"
    state.update(node_prepare_quality_repair(state))
    state.update(node_prepare_sa_revisions(state))
    assert state["sa_revision_count"] == 3
    assert state["sa_revision_tasks"][key]["status"] == "unresolved"
    assert state["sa_revision_requests"] == []
    assert eligible_pharmacy_patch_task(state["sa_revision_tasks"][key], record) == "evidence_handle"
    assert eligible_pharmacy_patch_task(state["sa_revision_tasks"][key], record) == "evidence_handle"


def graph_dispatch_is_local(state):
    from core.v9_orchestrator_graph import dispatch_sa_revisions
    routed = dispatch_sa_revisions(state)
    return bool(routed) and all(
        request.get("finding_id") == "pharmacy_current_findings"
        for request in state["sa_revision_requests"])


def test_terminal_negative_review_never_masquerades_as_schema_recovery():
    context, _, _, record = fixture()
    key = "oncology-pharmacy-specialist:binding_ph_1"
    task = {
        "owner": "oncology-pharmacy-specialist", "finding_id": "binding_ph_1",
        "target_field": "ph_1", "status": "unresolved",
        "baseline_output_id": record["output_id"], "baseline_revision": 3,
        "checked_output_id": record["output_id"], "checked_revision": 3,
        "clinical_review": {
            "status": "unresolved", "rationale": "Exact source continuation is still required",
            "checked_output_id": record["output_id"], "checked_revision": 3,
        },
        "acceptance_checks": [{"kind": "bound_claims", "path": "", "claim_ids": ["ph_1"]}],
    }
    state = {
        "patient_input": "synthetic", "run_contract_context": context,
        "sa_outputs": [record], "sa_revision_tasks": {key: task},
        "workflow_validation": {"findings": []},
        "audit_result": {"submitted_revision_review": {"status": "complete"}},
        "sa_revision_count": 3, "sa_schema_recovery_count": 0,
        "failure_arbitration_decision": {"action": "revise_sa"},
        "sa_revision_requests": [{
            "agent": "oncology-pharmacy-specialist", "finding_id": "pharmacy_current_findings",
            "reason": "Local evidence repair remains required",
        }],
    }
    assert route_after_submitted_revision_review(state) == "node_prepare_quality_repair"
    assert _sa_revision_budget_allows(state) is False
    assert graph_dispatch_is_local(state)
    assert state.get("sa_schema_recovery_count", 0) == 0


def test_only_actual_local_defects_use_patch_after_negative_review():
    context, _, _, record = fixture()
    assert eligible_pharmacy_patch_task({
        "finding_id": "wv_matrix", "target_field": "evidence_obligations.OB-01",
        "status": "unresolved",
        "clinical_review": {"status": "unresolved", "rationale": "clinical evidence is incomplete"},
    }, record) is None
