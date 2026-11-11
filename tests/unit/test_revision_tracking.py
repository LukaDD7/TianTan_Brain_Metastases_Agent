"""Clinical repair decisions must survive replay, but not suppress new revisions."""
from core.revision_tracking import (
    apply_audit_resolutions, evaluate_tasks, open_tasks, prepare_tasks,
)


def output(revision=2, output_id="output-2"):
    return {"agent": "primary-oncology-specialist", "source_revision": revision,
            "output_id": output_id, "status": "success",
            "extraction_method": "structured_response", "output": {"oncology_citations": []}}


def task(status="awaiting_clinical_review", output_id="output-2"):
    return {"primary-oncology-specialist:duration": {
        "owner": "primary-oncology-specialist", "finding_id": "duration",
        "status": status, "baseline_revision": 1, "attempts": 1,
        "acceptance_checks": [], "checked_output_id": output_id,
        "description": "Provide matched duration evidence", "required_action": "Read study endpoint",
    }}


def test_blocked_clinical_review_is_not_reopened_by_replaying_same_output():
    reviewed = apply_audit_resolutions(task(), [{
        "owner": "primary-oncology-specialist", "finding_id": "duration",
        "status": "blocked", "rationale": "Matched evidence unavailable; preserve the limitation.",
    }])
    evaluated = evaluate_tasks(reviewed, [output()])
    row = evaluated["primary-oncology-specialist:duration"]
    assert row["status"] == "blocked"
    assert row["clinical_review"]["checked_output_id"] == "output-2"
    assert row["attempts"] == 1


def test_new_revision_can_be_evaluated_after_an_admitted_limitation():
    reviewed = apply_audit_resolutions(task(), [{
        "owner": "primary-oncology-specialist", "finding_id": "duration",
        "status": "blocked", "rationale": "Previously unavailable.",
    }])
    prepared = prepare_tasks({
        "sa_revision_tasks": reviewed,
        "sa_revision_requests": [{"agent": "primary-oncology-specialist",
                                   "finding_id": "duration", "reason": "New review",
                                   "instruction": "Reassess the endpoint"}],
    }, [output(2, "output-2")])
    row = evaluate_tasks(prepared, [output(3, "output-3")])["primary-oncology-specialist:duration"]
    assert row["status"] == "awaiting_clinical_review"
    assert row["checked_output_id"] == "output-3"
    assert row["attempts"] == 2


def test_unresolved_task_remains_open_and_cannot_be_resolved_without_review():
    assert len(open_tasks(task("unresolved"))) == 1
    result = apply_audit_resolutions(task("unresolved"), [{
        "owner": "primary-oncology-specialist", "finding_id": "duration",
        "status": "resolved", "rationale": "Not enough to close a failed execution check.",
    }])
    assert result["primary-oncology-specialist:duration"]["status"] == "unresolved"


def test_awaiting_review_receipt_is_retained_without_closing_task():
    result = apply_audit_resolutions(task(), [])
    assert open_tasks(result)[0]["status"] == "awaiting_clinical_review"


def test_aggregate_pharmacy_envelope_cannot_preserve_its_own_matrix_task():
    key = "oncology-pharmacy-specialist:pharmacy_current_findings"
    row = {"owner": "oncology-pharmacy-specialist",
           "finding_id": "pharmacy_current_findings", "status": "unresolved",
           "target_field": "pharmacy_assessment", "reason": "Aggregate only",
           "acceptance_checks": [{"kind": "matrix_option_coverage"}]}
    assert prepare_tasks({"sa_revision_requests": [row], "sa_revision_tasks": {key: row}}, []) == {}


def test_binding_task_carries_human_readable_reason():
    prior = {"agent": "primary-oncology-specialist", "source_revision": 0,
             "output_id": "old", "status": "success", "extraction_method": "structured_response", "output": {},
             "binding_findings": [{"claim_id": "po_e12",
                                   "reason": "missing_execution_handle",
                                   "recovery": "Read the executed receipt",
                                   "source_handle": "E69:hit:1"}]}
    ledger = prepare_tasks({"sa_revision_requests": [{"agent": "primary-oncology-specialist",
                                                       "reason": "repair"}]}, [prior])
    row = ledger["primary-oncology-specialist:binding_po_e12"]
    assert row["description"] == (
        'The claim cites no executed evidence: no evidence_handle/evidence_receipt_id and no '
        'uniquely matching executed tool call. A claim cannot stand on the model\'s recollection.')
    assert "Read the executed receipt" in row["required_action"]
    # Unknown machine codes degrade to the raw code, never to fabricated text.
    unknown = dict(prior)
    unknown["binding_findings"] = [{**prior["binding_findings"][0], "reason": "new_machine_code"}]
    ledger = prepare_tasks({"sa_revision_requests": [{"agent": "primary-oncology-specialist",
                                                      "reason": "repair"}]}, [unknown])
    assert ledger["primary-oncology-specialist:binding_po_e12"]["description"] == "new_machine_code"
