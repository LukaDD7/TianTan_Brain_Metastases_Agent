"""Submitted repair review is a graph transition, not a report-audit side effect."""
import json

import pytest

from core.audit_identity import RevisionResolutionBatchOutput
from core.evidence_policy import validate_context
from core.revision_review import review_submitted_revisions, submitted_tasks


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
    assert graph.route_after_submitted_revision_review({
        **current, "audit_result": {"submitted_revision_review": {"status": "complete"}},
    }) == "node_pharmacy_review"


def test_new_submissions_close_only_after_exact_ordered_clinical_review():
    current = state(("awaiting_clinical_review", "awaiting_clinical_review"))
    auditor = Auditor([raw_response(resolutions(submitted_tasks(current)))])
    result = review_submitted_revisions(current, auditor_config={"model": auditor},
                                        invoke=lambda call, messages, **kwargs: call(messages))
    assert result["status"] == "complete"
    assert len(auditor.calls) == 1
    assert all(row["status"] == "resolved" for row in result["sa_revision_tasks"].values())
    receipt = result["audit_request_receipts"][0]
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


def test_full_report_audit_does_not_duplicate_completed_submission_review(monkeypatch):
    from tests.unit.test_holistic_audit_contract import AuditModel, audit_state, claim_judgment, install_auditor
    current = audit_state()
    current["run_contract_context"] = validate_context({
        "pharmacy_review_v1": True, "evidence_handoff_version": "1.0.0", "receipt_run_id": "test",
    })
    current["audit_result"] = {"submitted_revision_review": {"status": "complete"}}
    graph = install_auditor(monkeypatch, AuditModel([
        {"clinical_findings": [], "detected_violations": [], "summary": "Current report only"},
    ], claim_judgment()))
    result = graph.node_evidence_audit(current)
    assert result["audit_result"]["audit_execution_status"] == "complete"
    assert not any(row.get("batch_id", "").startswith("submitted_revision_review")
                   for row in result["audit_result"]["audit_request_receipts"])
    assert result["sa_revision_tasks"][f"{OWNER}:duration"]["status"] == "awaiting_clinical_review"
