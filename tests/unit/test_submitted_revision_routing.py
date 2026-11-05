"""Submitted repair review is a graph transition, not a report-audit side effect."""
import json

import pytest

from core.audit_identity import RevisionResolutionBatchOutput
from core.evidence_policy import validate_context
from core.revision_review import (
    _reviewed_submission_identities, review_submitted_revisions, submitted_review_audit_update,
    submitted_review_is_current, submitted_tasks,
)


OWNER = "primary-oncology-specialist"


def task(finding_id="repair", status="awaiting_clinical_review"):
    return {
        "owner": OWNER, "finding_id": finding_id, "status": status,
        "target_field": finding_id, "required_action": f"Bind {finding_id}",
        "description": "Source repair requiring independent review",
        "acceptance_checks": [], "checked_revision": 2, "checked_output_id": "output-2",
        "attempts": 1,
    }


def state(statuses=("awaiting_clinical_review",)):
    return {
        "sa_revision_tasks": {f"{OWNER}:repair-{index}": task(f"repair-{index}", status)
                              for index, status in enumerate(statuses)},
        "sa_outputs": [{
            "agent": OWNER, "output_id": "output-2", "source_revision": 2,
            "status": "success", "extraction_method": "structured_response",
            "output": {"oncology_citations": [
                {"claim_id": "repair-0", "claim": "Submitted repair", "evidence_handle": "read-0"},
                {"claim_id": "repair-1", "claim": "Second submitted repair", "evidence_handle": "read-1"},
                {"claim_id": "repair-2", "claim": "Third submitted repair", "evidence_handle": "read-2"},
            ]},
        }],
    }


class Auditor:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def with_structured_output(self, schema, include_raw=False):
        assert schema is RevisionResolutionBatchOutput and include_raw
        model = self

        class Call:
            def invoke(self, messages):
                model.calls.append(messages)
                response = model.responses.pop(0)
                if isinstance(response, Exception):
                    raise response
                return response

        return Call()


def raw_response(resolutions):
    from langchain_core.messages import AIMessage
    parsed = {"revision_resolutions": resolutions}
    raw = AIMessage(content="", tool_calls=[{
        "name": "RevisionResolutionBatchOutput", "args": parsed, "id": "synthetic",
    }])
    raw.response_metadata = {"finish_reason": "tool_calls", "model_name": "test"}
    raw.usage_metadata = {"input_tokens": 10, "output_tokens": 20}
    return {"raw": raw, "parsed": parsed, "parsing_error": None}


def resolutions(rows, status="resolved"):
    return [{"owner": row["owner"], "finding_id": row["finding_id"], "status": status,
             "rationale": "Compared exact submitted output with required action."} for row in rows]


def test_frozen_route_shape_reviews_before_pharmacy_and_preflight():
    import core.v9_orchestrator_graph as graph
    current = state()
    assert submitted_tasks(current)
    assert graph.route_after_sa_completion({
        **current, "sa_completion_passed": True,
        "run_contract_context": {"pharmacy_review_v1": True},
    }) == "node_submitted_revision_review"


def test_completed_review_of_actual_resolved_ledger_advances_to_pharmacy():
    import core.v9_orchestrator_graph as graph
    current = state()
    review = review_submitted_revisions(current, auditor_config={
        "model": Auditor([raw_response(resolutions(submitted_tasks(current)))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    reviewed_state = {
        **current, "sa_revision_tasks": review["sa_revision_tasks"],
        "audit_result": {"submitted_revision_review": review},
    }
    assert graph.route_after_submitted_revision_review(reviewed_state) == "node_pharmacy_review"


def test_completed_negative_review_uses_remaining_source_repair_budget():
    import core.v9_orchestrator_graph as graph
    current = {**state(), "sa_revision_count": 1,
               "run_contract_context": {"pharmacy_review_v1": True,
                                        "evidence_handoff_version": "1.0.0"}}
    review = review_submitted_revisions(current, auditor_config={
        "model": Auditor([raw_response(resolutions(submitted_tasks(current), status="unresolved"))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    assert review["status"] == "complete"
    reviewed_state = {
        **current, "sa_revision_tasks": review["sa_revision_tasks"],
        "audit_result": {"submitted_revision_review": review},
    }
    assert review["sa_revision_tasks"][f"{OWNER}:repair-0"]["status"] == "unresolved"
    assert graph.route_after_submitted_revision_review(reviewed_state) == "node_prepare_quality_repair"
    requests = graph.node_prepare_quality_repair(reviewed_state)["sa_revision_requests"]
    assert [(row["agent"], row["finding_id"]) for row in requests] == [(OWNER, "repair-0")]


def test_completed_negative_review_uses_arbitration_after_source_budget():
    import core.v9_orchestrator_graph as graph
    current = {**state(), "sa_revision_count": graph.SA_REVISION_BUDGET,
               "run_contract_context": {"pharmacy_review_v1": True,
                                        "evidence_handoff_version": "1.0.0"}}
    review = review_submitted_revisions(current, auditor_config={
        "model": Auditor([raw_response(resolutions(submitted_tasks(current), status="unresolved"))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    assert graph.route_after_submitted_revision_review({
        **current, "sa_revision_tasks": review["sa_revision_tasks"],
        "audit_result": {"submitted_revision_review": review},
    }) == "node_orchestrator_failure_arbitration"


def test_blocked_review_is_not_an_automatic_retry():
    import core.v9_orchestrator_graph as graph
    current = {**state(), "run_contract_context": {"pharmacy_review_v1": True}}
    review = review_submitted_revisions(current, auditor_config={
        "model": Auditor([raw_response(resolutions(submitted_tasks(current), status="blocked"))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    reviewed_state = {**current, "sa_revision_tasks": review["sa_revision_tasks"],
                      "audit_result": {"submitted_revision_review": review}}
    assert graph._source_repair_requests(reviewed_state) == []
    assert graph.route_after_submitted_revision_review(reviewed_state) == graph.END


def test_new_submissions_close_only_after_exact_ordered_clinical_review():
    current = state(("awaiting_clinical_review", "awaiting_clinical_review"))
    auditor = Auditor([raw_response(resolutions(submitted_tasks(current)))])
    result = review_submitted_revisions(current, auditor_config={"model": auditor},
                                        invoke=lambda call, messages, **kwargs: call(messages))
    assert result["status"] == "complete"
    assert len(auditor.calls) == 1
    assert all(row["status"] == "resolved" for row in result["sa_revision_tasks"].values())
    receipt = result["audit_request_receipts"][0]
    assert receipt["reviewed_submission_identities"][0] == {
        "owner": OWNER, "finding_id": "repair-0",
        "checked_output_id": "output-2", "checked_revision": 2,
    }
    assert result["revision_resolutions"][0]["checked_output_id"] == "output-2"
    assert result["revision_resolutions"][0]["checked_revision"] == 2
    assert receipt["response_metadata"]["finish_reason"] == "tool_calls"
    assert len(receipt["messages"][1]["content"]) < 10_000


def test_failed_review_cannot_continue_to_preflight_or_close_any_submission():
    import core.v9_orchestrator_graph as graph
    current = state(("awaiting_clinical_review", "awaiting_clinical_review", "awaiting_clinical_review"))
    auditor = Auditor([raw_response([]), raw_response([]),
                       raw_response(resolutions(submitted_tasks(current)[2:]))])
    result = review_submitted_revisions(current, auditor_config={"model": auditor},
                                        invoke=lambda call, messages, **kwargs: call(messages))
    assert result["status"] == "incomplete"
    assert len(result["revision_resolutions"]) == 1  # A later valid batch is not discarded.
    assert all(row["status"] == "awaiting_clinical_review" for row in result["sa_revision_tasks"].values())
    assert graph.route_after_submitted_revision_review({
        **current, "audit_result": {"submitted_revision_review": result},
    }) == graph.END


def test_incomplete_followup_preserves_historical_generation_judgments():
    first = state()
    negative = review_submitted_revisions(first, auditor_config={
        "model": Auditor([raw_response(resolutions(submitted_tasks(first), status="unresolved"))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    audit = submitted_review_audit_update({}, negative)
    newer = {**task(), "checked_output_id": "output-3", "checked_revision": 3}
    partial = {
        "status": "incomplete", "reviewed_submission_identities": [newer],
        "revision_resolutions": [], "errors": ["synthetic incomplete batch"],
    }
    merged = submitted_review_audit_update(audit, partial)["submitted_revision_review"]
    assert merged["status"] == "incomplete"
    assert merged["reviewed_submission_identities"] == negative["reviewed_submission_identities"]
    assert merged["revision_resolutions"] == negative["revision_resolutions"]
    assert not submitted_review_is_current({
        "sa_revision_tasks": negative["sa_revision_tasks"],
        "audit_result": {"submitted_revision_review": merged},
    })


def test_duplicate_or_mismatched_resolution_receipts_cannot_close():
    identity = submitted_tasks(state())[0]
    current = {
        "sa_revision_tasks": {f"{OWNER}:repair-0": {
            **identity, "status": "resolved",
            "clinical_review": {**identity, "status": "resolved"},
        }},
    }
    receipt = {**identity, "status": "resolved"}
    for resolutions_ in (
        [{**identity, "status": "unresolved"}, receipt],
        [receipt, receipt],
        [receipt, {**identity, "finding_id": "unlisted", "status": "resolved"}],
    ):
        current["audit_result"] = {"submitted_revision_review": {
            "status": "complete", "reviewed_submission_identities": [identity],
            "revision_resolutions": resolutions_,
        }}
        assert not submitted_review_is_current(current)


def test_complete_empty_or_repeated_generation_cannot_inherit_closure():
    import core.v9_orchestrator_graph as graph
    current = state()
    first = review_submitted_revisions(current, auditor_config={
        "model": Auditor([raw_response(resolutions(submitted_tasks(current)))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    audit = submitted_review_audit_update({}, first)
    resolved_ledger = first["sa_revision_tasks"]
    for replay in (
        {"status": "complete", "reviewed_submission_identities": [],
         "revision_resolutions": [], "expected_task_identities": [], "errors": []},
        {"status": "complete", "reviewed_submission_identities": first["reviewed_submission_identities"],
         "revision_resolutions": first["revision_resolutions"],
         "expected_task_identities": first["expected_task_identities"], "errors": []},
    ):
        updated = submitted_review_audit_update(audit, replay)
        review = updated["submitted_revision_review"]
        assert review["status"] == "incomplete"
        assert review["revision_resolutions"] == first["revision_resolutions"]
        current.update(sa_revision_tasks=resolved_ledger, audit_result=updated)
        assert not submitted_review_is_current(current)
        assert graph.route_after_submitted_revision_review(current) == graph.END


def test_same_finding_negative_then_resolved_closes_exact_latest_generation():
    """Historical generations do not make a successfully repaired finding unclosable."""
    from core.revision_tracking import evaluate_tasks, prepare_tasks
    from core.run_artifacts import terminal_execution_reasons
    import core.v9_orchestrator_graph as graph
    current = {**state(), "sa_revision_count": 1, "sa_revision_requests": [],
               "run_contract_context": {"pharmacy_review_v1": True,
                                        "evidence_handoff_version": "1.0.0"}}
    first = review_submitted_revisions(current, auditor_config={
        "model": Auditor([raw_response(resolutions(submitted_tasks(current), status="unresolved"))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    current.update(
        sa_revision_tasks=first["sa_revision_tasks"],
        audit_result=submitted_review_audit_update({}, first),
        sa_revision_requests=[{"agent": OWNER, "finding_id": "repair-0",
                               "instruction": "Repair the reviewed source output",
                               "reason": "Negative exact-generation clinical review"}],
    )
    current["sa_revision_tasks"] = prepare_tasks(current, current["sa_outputs"])
    current["sa_outputs"] = [{**current["sa_outputs"][0],
                              "output_id": "output-3", "source_revision": 3}]
    current["sa_revision_tasks"] = evaluate_tasks(
        current["sa_revision_tasks"], current["sa_outputs"])
    assert submitted_tasks(current)[0]["checked_revision"] == 3

    second = review_submitted_revisions(current, auditor_config={
        "model": Auditor([raw_response(resolutions(submitted_tasks(current)))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    current.update(
        sa_revision_tasks=second["sa_revision_tasks"],
        audit_result=submitted_review_audit_update(current["audit_result"], second))
    review = current["audit_result"]["submitted_revision_review"]
    assert len(review["reviewed_submission_identities"]) == 2
    assert current["sa_revision_tasks"][f"{OWNER}:repair-0"]["status"] == "resolved"
    assert submitted_review_is_current(current)
    assert graph.route_after_submitted_revision_review(current) == "node_pharmacy_review"
    assert terminal_execution_reasons(current) == ["no_final_report"]


def test_second_generation_review_preserves_prior_resolved_identity():
    import core.v9_orchestrator_graph as graph
    first = state()
    first_review = review_submitted_revisions(first, auditor_config={
        "model": Auditor([raw_response(resolutions(submitted_tasks(first)))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    audit = submitted_review_audit_update({}, first_review)
    second_task = task("new-repair")
    second_task.update(checked_output_id="output-3", checked_revision=3)
    second = {
        **first, "sa_revision_tasks": {
            **first_review["sa_revision_tasks"], f"{OWNER}:new-repair": second_task},
        "sa_outputs": [{
            **first["sa_outputs"][0], "output_id": "output-3", "source_revision": 3,
        }],
    }
    second_review = review_submitted_revisions(second, auditor_config={
        "model": Auditor([raw_response(resolutions(submitted_tasks(second)))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    audit = submitted_review_audit_update(audit, second_review)
    assert len(audit["submitted_revision_review"]["reviewed_submission_identities"]) == 2
    assert len(audit["submitted_revision_request_receipts"]) == 2
    assert graph.route_after_submitted_revision_review({
        **second, "sa_revision_tasks": second_review["sa_revision_tasks"],
        "audit_result": audit,
    }) == "node_pharmacy_review"


def test_new_unreviewed_ledger_row_cannot_reuse_previous_complete_review():
    import core.v9_orchestrator_graph as graph
    current = state(("awaiting_clinical_review", "awaiting_clinical_review"))
    review = review_submitted_revisions(current, auditor_config={
        "model": Auditor([raw_response(resolutions(submitted_tasks(current)))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    reviewed_state = {
        **current, "sa_revision_tasks": review["sa_revision_tasks"],
        "audit_result": {"submitted_revision_review": review},
    }
    assert graph.route_after_submitted_revision_review(reviewed_state) == "node_pharmacy_review"
    reviewed_state["sa_revision_tasks"][f"{OWNER}:new-task"] = task("new-task")
    assert graph.route_after_submitted_revision_review(reviewed_state) == graph.END


def test_stale_complete_receipt_cannot_review_a_different_submission():
    import core.v9_orchestrator_graph as graph
    current = state()
    review = {"status": "complete",
              "reviewed_submission_identities": _reviewed_submission_identities(submitted_tasks(current))}
    for changed_task in (
        {**submitted_tasks(current)[0], "checked_output_id": "output-3"},
        {**submitted_tasks(current)[0], "checked_revision": 3},
        {**submitted_tasks(current)[0], "finding_id": "new-repair"},
    ):
        changed = {**current, "sa_revision_tasks": {f"{OWNER}:repair-0": changed_task}}
        assert graph.route_after_submitted_revision_review({
            **changed, "audit_result": {"submitted_revision_review": review},
        }) == graph.END


def test_missing_reviewed_identity_cannot_bypass_pending_submission():
    import core.v9_orchestrator_graph as graph
    current = state()
    assert graph.route_after_submitted_revision_review({
        **current, "audit_result": {"submitted_revision_review": {"status": "complete"}},
    }) == graph.END


def test_unsubmitted_defects_still_go_to_source_repair_not_fake_clinical_review():
    import core.v9_orchestrator_graph as graph
    current = state(("unresolved",))
    assert not submitted_tasks(current)
    assert graph.route_after_sa_completion({
        **current, "sa_completion_passed": True,
        "run_contract_context": {"pharmacy_review_v1": True},
    }) == "node_pharmacy_review"


def test_graph_compiles_with_explicit_submitted_review_transition():
    import core.v9_orchestrator_graph as graph
    compiled = graph.build_v9_mdt_graph()
    assert "node_submitted_revision_review" in compiled.nodes


def test_parallel_sa_writes_join_before_one_exact_submission_review():
    """Model the reducer join; SA workers never write the clinical ledger concurrently."""
    from core.v9_state import merge_dict_state
    from core.v9_orchestrator_graph import route_after_sa_completion
    left = {f"{OWNER}:repair-0": task("repair-0")}
    right = {"radiation-oncology-specialist:repair-1": {
        **task("repair-1"), "owner": "radiation-oncology-specialist"}}
    ledger = merge_dict_state(left, right)
    current = {"sa_revision_tasks": ledger, "sa_completion_passed": True,
               "run_contract_context": {"pharmacy_review_v1": True}}
    # Parallel SA output fragments append first; the single completion gate then
    # sees both tasks instead of two whole-ledger writes racing each other.
    assert len(ledger) == 2
    assert route_after_sa_completion(current) == "node_submitted_revision_review"


def test_full_report_audit_does_not_duplicate_completed_submission_review(monkeypatch):
    from tests.unit.test_holistic_audit_contract import AuditModel, audit_state, claim_judgment, install_auditor
    current = audit_state()
    current["run_contract_context"] = validate_context({
        "pharmacy_review_v1": True, "evidence_handoff_version": "1.0.0", "receipt_run_id": "test",
    })
    current["audit_result"] = {
        "submitted_revision_review": {"status": "complete"},
        "submitted_revision_request_receipts": [{"batch_id": "submitted_revision_review_001"}],
    }
    graph = install_auditor(monkeypatch, AuditModel([
        {"clinical_findings": [], "detected_violations": [], "summary": "Current report only"},
    ], claim_judgment()))
    result = graph.node_evidence_audit(current)
    assert result["audit_result"]["audit_execution_status"] == "complete"
    assert result["audit_result"]["submitted_revision_review"]["status"] == "complete"
    assert result["audit_result"]["submitted_revision_request_receipts"][0]["batch_id"] == "submitted_revision_review_001"
    assert not any(row.get("batch_id", "").startswith("submitted_revision_review")
                   for row in result["audit_result"]["audit_request_receipts"])
    assert result["sa_revision_tasks"][f"{OWNER}:duration"]["status"] == "awaiting_clinical_review"
