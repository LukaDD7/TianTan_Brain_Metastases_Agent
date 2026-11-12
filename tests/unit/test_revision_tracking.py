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


def test_negative_reviewed_task_rebinds_only_an_explicit_new_revision():
    reviewed = apply_audit_resolutions(task(), [{
        "owner": "primary-oncology-specialist", "finding_id": "duration",
        "status": "unresolved", "rationale": "The submitted Output still lacks matched evidence.",
    }])
    # A later generation must not silently erase the exact negative verdict.
    rebound = evaluate_tasks(reviewed, [output(3, "output-3")])
    assert rebound == reviewed
    prepared = prepare_tasks({
        "sa_revision_tasks": reviewed,
        "sa_revision_requests": [{"agent": "primary-oncology-specialist",
                                   "finding_id": "duration", "reason": "Repair reviewed defect",
                                   "instruction": "Provide matched evidence or disclose withdrawal"}],
    }, [output(2, "output-2")])
    rebound = evaluate_tasks(prepared, [output(3, "output-3")])
    row = rebound["primary-oncology-specialist:duration"]
    assert row["status"] == "awaiting_clinical_review"
    assert row["checked_output_id"] == "output-3"
    assert row["checked_revision"] == 3
    assert row["attempts"] == 2
    assert row["clinical_review"]["checked_output_id"] == "output-2"


def test_pharmacy_aggregate_revision_rebinds_reviewed_open_members_only():
    owner = "oncology-pharmacy-specialist"
    rows = {}
    for finding_id, status in (("binding_ph_22", "unresolved"),
                               ("wv_ph_22", "unresolved"),
                               ("old_resolved", "resolved"),
                               ("old_blocked", "blocked")):
        rows[f"{owner}:{finding_id}"] = {
            "owner": owner, "finding_id": finding_id, "status": status,
            "baseline_revision": 1, "checked_revision": 2,
            "checked_output_id": "ph/2", "attempts": 1,
            "target_field": finding_id, "required_action": "Repair or disclose withdrawal",
            "description": "Previous submission did not close the finding",
            "acceptance_checks": ([{"kind": "bound_claims", "claim_ids": ["ph_22"]}]
                                  if finding_id == "binding_ph_22" else []),
            "clinical_review": {"status": status, "rationale": "Exact generation reviewed",
                                "checked_output_id": "ph/2", "checked_revision": 2},
        }
    record = {"agent": owner, "source_revision": 2, "output_id": "ph/2",
              "status": "success", "extraction_method": "tool_calls",
              "output": {"pharmacy_citations": []}}
    envelope = {"agent": owner, "finding_id": "pharmacy_current_findings",
                "reason": "Current member findings require one bounded revision"}
    prepared = prepare_tasks({"sa_revision_tasks": rows, "sa_revision_requests": [envelope]}, [record])
    assert {key.rsplit(":", 1)[1] for key, row in prepared.items()
            if row["status"] == "pending"} == {"binding_ph_22", "wv_ph_22"}
    assert all(prepared[f"{owner}:{finding_id}"]["baseline_revision"] == 2
               for finding_id in ("binding_ph_22", "wv_ph_22"))
    assert prepared[f"{owner}:old_resolved"]["status"] == "resolved"
    assert prepared[f"{owner}:old_blocked"]["status"] == "blocked"
    # Replaying the already reviewed Output cannot buy a second review attempt.
    assert evaluate_tasks(prepared, [record]) == prepared
    newer = {**record, "source_revision": 3, "output_id": "ph/3",
             "output": {"pharmacy_citations": [],
                        "pharmacy_assessment": {"limitations":
                        "ph_22 withdrawn because its recommendation lacked direct support."}}}
    evaluated = evaluate_tasks(prepared, [newer])
    for finding_id in ("binding_ph_22", "wv_ph_22"):
        row = evaluated[f"{owner}:{finding_id}"]
        assert row["status"] == "awaiting_clinical_review"
        assert row["checked_output_id"] == "ph/3"
        assert row["checked_revision"] == 3
        assert row["attempts"] == 2
    assert evaluated[f"{owner}:old_resolved"]["status"] == "resolved"
    assert evaluated[f"{owner}:old_blocked"]["status"] == "blocked"


def test_resolved_task_cannot_be_reopened_by_replaying_its_old_finding():
    owner = "primary-oncology-specialist"
    closed = apply_audit_resolutions(task(), [{
        "owner": owner, "finding_id": "duration", "status": "resolved",
        "rationale": "The exact submitted Output addressed the defect.",
    }])
    replayed = prepare_tasks({
        "sa_revision_tasks": closed,
        "workflow_validation": {"findings": [{
            "owner": owner, "finding_id": "duration", "description": "Old workflow snapshot",
            "repair_instruction": "Old repair instruction", "location": "duration",
        }]},
        "sa_revision_requests": [{"agent": owner, "reason": "Unrelated current repair"}],
    }, [output()])
    assert replayed[f"{owner}:duration"]["status"] == "resolved"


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
