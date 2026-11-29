"""Clinical repair decisions must survive replay, but not suppress new revisions."""
import pytest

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


def test_missing_record_cannot_reuse_old_resolved_verdict_for_new_output():
    reviewed = apply_audit_resolutions(task(), [{
        "owner": "primary-oncology-specialist", "finding_id": "duration",
        "status": "resolved", "rationale": "The exact submitted Output addressed the defect.",
    }])
    prepared = prepare_tasks({
        "sa_revision_tasks": reviewed,
        "sa_revision_requests": [{
            "agent": "primary-oncology-specialist", "finding_id": "duration",
            "reason": "The current Output record is missing",
            "instruction": "Submit a new structured Output for independent review",
        }],
    }, [])
    row = prepared["primary-oncology-specialist:duration"]
    assert row["status"] == "pending"
    assert row["baseline_revision"] == -1
    assert row["baseline_output_id"] is None
    assert "checked_output_id" not in row
    submitted = evaluate_tasks(prepared, [output(3, "output-3")])[
        "primary-oncology-specialist:duration"]
    assert submitted["status"] == "awaiting_clinical_review"
    assert submitted["checked_output_id"] == "output-3"
    assert submitted["checked_revision"] == 3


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


def test_legacy_window_verdict_requires_new_output_and_leaves_current_prompt():
    from core.revision_context import revision_task_instructions
    owner = "oncology-pharmacy-specialist"
    key = owner + ":binding_c"
    legacy = {key: {
        "owner": owner, "finding_id": "binding_c", "status": "unresolved",
        "target_field": "c", "baseline_output_id": "ph/0", "baseline_revision": 0,
        "checked_output_id": "ph/1", "checked_revision": 1, "attempts": 1,
        "description": "read_remaining_section_before_citing_label_section",
        "required_action": "Read until continuation_offset is null",
        "acceptance_checks": [{"kind": "bound_claims", "claim_ids": ["c"]}],
        "clinical_review": {"status": "unresolved", "checked_output_id": "ph/1",
                            "checked_revision": 1,
                            "rationale": "OLD VERDICT: continue until continuation_offset is null"},
    }}
    record = {"agent": owner, "source_revision": 1, "output_id": "ph/1",
              "status": "success", "extraction_method": "structured_response",
              "output": {"pharmacy_citations": [{"claim_id": "c", "evidence_handle": "window"}]},
              "binding_findings": []}
    envelope = {"agent": owner, "finding_id": "pharmacy_current_findings",
                "reason": "Current member findings require one bounded revision"}
    for requests in ([], [envelope]):
        prepared = prepare_tasks({"sa_revision_tasks": legacy,
                                  "sa_revision_requests": requests}, [record])
        row = prepared[key]
        assert row["status"] == "pending"
        assert row["baseline_output_id"] == "ph/1" and row["baseline_revision"] == 1
        assert row["superseded_clinical_review"]["checked_output_id"] == "ph/1"
        assert "clinical_review" not in row
        assert evaluate_tasks(prepared, [record]) == prepared
        prompt = revision_task_instructions(open_tasks(prepared))
        assert "OLD VERDICT" not in prompt and "until continuation_offset" not in prompt
        newer = {**record, "source_revision": 2, "output_id": "ph/2"}
        submitted = evaluate_tasks(prepared, [newer])[key]
        assert submitted["status"] == "awaiting_clinical_review"
        assert submitted["checked_output_id"] == "ph/2"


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


def test_persistent_mechanical_finding_reopens_same_output_for_fresh_review():
    owner = "primary-oncology-specialist"
    closed = apply_audit_resolutions(task(), [{
        "owner": owner, "finding_id": "duration", "status": "resolved",
        "rationale": "Previously reviewed exact output",
    }])
    closed[f"{owner}:duration"]["closure_policy"] = "mechanical_absence"
    finding = {"owner": owner, "finding_id": "duration", "description": "Still present",
               "repair_instruction": "Repair objective defect", "location": "duration",
               "closure_policy": "mechanical_absence"}
    prepared = prepare_tasks({"sa_revision_tasks": closed,
                              "workflow_validation": {"findings": [finding]},
                              "sa_revision_requests": [{"agent": owner, "reason": "Current finding"}]},
                             [output()])
    row = prepared[f"{owner}:duration"]
    assert row["status"] == "unresolved" and row["baseline_revision"] == 2
    assert row["current_workflow_finding_present"] is True
    evaluated = evaluate_tasks(prepared, [output()])[f"{owner}:duration"]
    assert evaluated["status"] == "unresolved"
    assert evaluated["checked_output_id"] == "output-2"
    newer = evaluate_tasks(prepared, [output(3, "output-3")])[f"{owner}:duration"]
    assert newer["status"] == "awaiting_clinical_review"
    assert newer["checked_output_id"] == "output-3"


def test_stale_request_cannot_reopen_resolved_mechanical_finding_after_clear_review():
    owner = "primary-oncology-specialist"
    key = owner + ":duration"
    closed = apply_audit_resolutions(task(), [{
        "owner": owner, "finding_id": "duration", "status": "resolved",
        "rationale": "The exact submitted Output addressed the defect.",
    }])
    closed[key]["closure_policy"] = "mechanical_absence"
    prepared = prepare_tasks({
        "sa_revision_tasks": closed,
        "workflow_validation": {"status": "clear", "findings": []},
        "sa_revision_requests": [{
            "agent": owner, "finding_id": "duration", "reason": "Stale pre-review request",
            "instruction": "Repair an observation that no longer exists",
        }],
    }, [output()])
    assert prepared[key]["status"] == "resolved"
    assert "current_workflow_finding_present" not in prepared[key]
    assert open_tasks(prepared) == []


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


def test_mechanical_closure_policy_is_propagated_and_enforced():
    owner = "oncology-pharmacy-specialist"
    finding = {"owner": owner, "finding_id": "identity", "description": "Identity unresolved",
               "repair_instruction": "Downgrade or reconcile", "location": "evidence_obligations.e",
               "closure_policy": "mechanical_absence"}
    ledger = prepare_tasks({"sa_revision_requests": [{"agent": owner, "reason": "repair"}],
                            "workflow_validation": {"findings": [finding]}}, [])
    key = owner + ":identity"
    assert ledger[key]["closure_policy"] == "mechanical_absence"
    awaiting = {key: {**ledger[key], "status": "awaiting_clinical_review",
                      "checked_revision": 1, "checked_output_id": "ph/1",
                      "current_workflow_finding_present": True}}
    result = apply_audit_resolutions(awaiting, [{"owner": owner, "finding_id": "identity",
                                                "status": "resolved", "rationale": "Looks addressed"}])
    assert result[key]["status"] == "awaiting_clinical_review"


@pytest.mark.parametrize("target_field", [
    "eligibility_and_safety.cond_ph_antiangio",
    "evidence_obligations.obl_ph_antiangio",
])
@pytest.mark.parametrize("negative_status", ["unresolved", "blocked"])
def test_absent_mechanical_finding_preserves_negative_clinical_verdict(
        target_field, negative_status):
    owner = "oncology-pharmacy-specialist"
    key = owner + ":wv_identity"
    record = {"agent": owner, "source_revision": 2, "output_id": "ph/2",
              "status": "success", "extraction_method": "direct_structured_completion",
              "output": {"pharmacy_assessment": {"limitations": "current"}}}
    ledger = {key: {
        "owner": owner, "finding_id": "wv_identity", "status": "unresolved",
        "target_field": target_field, "baseline_revision": 0,
        "checked_revision": 1, "checked_output_id": "ph/1",
        "acceptance_checks": [], "closure_policy": "mechanical_absence",
        "clinical_review": {"status": "unresolved", "rationale": "Old generation",
                            "checked_revision": 1, "checked_output_id": "ph/1"},
    }}
    submitted = evaluate_tasks(ledger, [record], {"status": "clear", "findings": []})
    assert submitted[key]["status"] == "awaiting_clinical_review"
    assert submitted[key]["checked_output_id"] == "ph/2"
    assert submitted[key]["current_workflow_finding_present"] is False
    reviewed = apply_audit_resolutions(submitted, [{
        "owner": owner, "finding_id": "wv_identity", "status": negative_status,
        "rationale": "The safety rule was silently deleted without a claim-specific limitation or next step.",
    }])
    assert reviewed[key]["status"] == negative_status
    assert reviewed[key]["clinical_review"]["rationale"].startswith("The safety rule was silently deleted")
    assert "resolution_source" not in reviewed[key]["clinical_review"]
    assert reviewed[key]["clinical_review"]["checked_output_id"] == "ph/2"


def test_absent_mechanical_finding_records_deterministic_support_for_positive_verdict():
    owner = "oncology-pharmacy-specialist"
    key = owner + ":wv_identity"
    ledger = {key: {
        "owner": owner, "finding_id": "wv_identity", "status": "awaiting_clinical_review",
        "checked_revision": 2, "checked_output_id": "ph/2", "acceptance_checks": [],
        "closure_policy": "mechanical_absence", "current_workflow_finding_present": False,
    }}
    reviewed = apply_audit_resolutions(ledger, [{
        "owner": owner, "finding_id": "wv_identity", "status": "resolved",
        "rationale": "The current Output resolves the clinical defect.",
    }])
    assert reviewed[key]["status"] == "resolved"
    assert reviewed[key]["clinical_review"]["resolution_source"] == "deterministic_mechanical_absence"
    assert reviewed[key]["clinical_review"]["model_review"]["status"] == "resolved"


def test_binding_observation_requires_explicit_field_and_computes_withdrawal():
    owner = "oncology-pharmacy-specialist"
    key = owner + ":binding_c"
    task_row = {"owner": owner, "finding_id": "binding_c", "status": "unresolved",
                "baseline_revision": 1, "checked_revision": 1, "checked_output_id": "ph/1",
                "attempts": 1, "acceptance_checks": [{"kind": "bound_claims", "claim_ids": ["c"]}],
                "closure_policy": "mechanical_absence"}
    record = {"agent": owner, "source_revision": 1, "output_id": "ph/1",
              "status": "success", "extraction_method": "structured_response",
              "output": {"pharmacy_citations": [], "pharmacy_assessment": {"limitations": "c withdrawn: unsupported"}}}
    unknown = evaluate_tasks({key: task_row}, [record], {"findings": []})
    assert unknown[key]["status"] == "unresolved"
    assert unknown[key].get("current_workflow_finding_present") is not False
    explicit = evaluate_tasks({key: task_row}, [{**record, "binding_findings": []}], {"findings": []})
    assert explicit[key]["status"] == "awaiting_clinical_review"
    assert explicit[key]["current_workflow_finding_present"] is False
    assert explicit[key]["withdrawn_claim_ids"] == ["c"]
    assert explicit[key]["attempts"] == 1


def test_withdrawal_visibility_scan_does_not_inherit_reviewer_text_limit():
    owner = "primary-oncology-specialist"
    key = owner + ":binding_c"
    ledger = {key: {
        "owner": owner, "finding_id": "binding_c", "status": "awaiting_clinical_review",
        "checked_revision": 1, "checked_output_id": "po/1", "attempts": 1,
        "withdrawn_claim_ids": ["c"],
        "acceptance_checks": [{"kind": "bound_claims", "claim_ids": ["c"]}],
        "closure_policy": "independent_review",
    }}
    record = {
        "agent": owner, "source_revision": 1, "output_id": "po/1",
        "status": "success", "extraction_method": "structured_response",
        "output": {
            "oncology_citations": [],
            "treatment_line_summary": "x" * 4001,
            "local_rejected_alternatives": [
                "c withdrawn because unsupported; remaining limitation: reassess with direct evidence",
            ],
        },
    }
    row = evaluate_tasks(ledger, [record], {"findings": []})[key]
    assert row["status"] == "awaiting_clinical_review"
    assert row["mechanical_failures"] == []


def test_binding_absence_cannot_hide_residual_claim_reference():
    owner = "oncology-pharmacy-specialist"
    key = owner + ":binding_c"
    ledger = {key: {"owner": owner, "finding_id": "binding_c", "status": "unresolved",
                    "baseline_revision": 1, "checked_revision": 1, "checked_output_id": "ph/1",
                    "attempts": 1, "acceptance_checks": [{"kind": "bound_claims", "claim_ids": ["c"]}],
                    "closure_policy": "mechanical_absence"}}
    record = {"agent": owner, "source_revision": 1, "output_id": "ph/1",
              "status": "success", "extraction_method": "structured_response", "binding_findings": [],
              "output": {"pharmacy_citations": [], "pharmacy_assessment": {"evidence_ids": ["c"]}}}
    row = evaluate_tasks(ledger, [record], {"findings": []})[key]
    assert row["status"] == "unresolved"
    assert row["withdrawn_claim_ids"] == ["c"]
    assert any("still referenced" in failure for failure in row["mechanical_failures"])


def test_prepare_stale_request_rebinds_clear_resolved_binding_without_pending_revision():
    owner = "oncology-pharmacy-specialist"
    key = owner + ":binding_c"
    review = {"status": "resolved", "rationale": "Old Output reviewed",
              "checked_output_id": "ph/1", "checked_revision": 1}
    ledger = {key: {"owner": owner, "finding_id": "binding_c", "status": "resolved",
                    "checked_output_id": "ph/1", "checked_revision": 1,
                    "clinical_review": review, "closure_policy": "mechanical_absence",
                    "acceptance_checks": [{"kind": "bound_claims", "claim_ids": ["c"]}]}}
    record = {"agent": owner, "source_revision": 2, "output_id": "ph/2",
              "status": "success", "extraction_method": "structured_response", "binding_findings": [],
              "output": {"pharmacy_citations": [{"claim_id": "c", "evidence_handle": "read"}],
                         "pharmacy_assessment": {"limitations": "current"}}}
    prepared = prepare_tasks({"sa_revision_tasks": ledger, "workflow_validation": {"findings": []},
                              "sa_revision_requests": [{"agent": owner, "finding_id": "binding_c",
                                                        "reason": "stale request"}]}, [record])
    assert prepared[key]["status"] == "awaiting_clinical_review"
    assert prepared[key]["checked_output_id"] == "ph/2"
    assert prepared[key]["attempts"] == 1
    assert prepared[key]["superseded_clinical_reviews"] == [review]


def test_prepare_invalid_output_cannot_reopen_resolved_binding():
    owner = "oncology-pharmacy-specialist"
    key = owner + ":binding_c"
    ledger = {key: {"owner": owner, "finding_id": "binding_c", "status": "resolved",
                    "checked_output_id": "ph/1", "checked_revision": 1,
                    "clinical_review": {"status": "resolved", "checked_output_id": "ph/1",
                                        "checked_revision": 1, "rationale": "reviewed"},
                    "closure_policy": "mechanical_absence", "acceptance_checks": []}}
    record = {"agent": owner, "source_revision": 1, "output_id": "ph/1",
              "status": "error", "extraction_method": "structured_response", "output": {},
              "binding_findings": [{"claim_id": "c", "reason": "invalid",
                                    "recovery": "Repair binding", "source_handle": "bad"}]}
    prepared = prepare_tasks({"sa_revision_tasks": ledger, "workflow_validation": {"findings": []},
                              "sa_revision_requests": [{"agent": owner, "finding_id": "binding_c",
                                                        "reason": "stale request"}]}, [record])
    assert prepared[key]["status"] == "resolved"
    assert prepared[key].get("current_workflow_finding_present") is not True


@pytest.mark.parametrize("residual_reference,expected_status", [(False, "awaiting_clinical_review"),
                                                                (True, "unresolved")])
def test_legacy_resolved_binding_receives_withdrawal_reconciliation(residual_reference, expected_status):
    owner = "oncology-pharmacy-specialist"
    key = owner + ":binding_c"
    ledger = {key: {"owner": owner, "finding_id": "binding_c", "status": "resolved",
                    "baseline_revision": 1, "checked_revision": 1, "checked_output_id": "ph/1",
                    "attempts": 1, "acceptance_checks": [{"kind": "bound_claims", "claim_ids": ["c"]}],
                    "closure_policy": "mechanical_absence",
                    "clinical_review": {"status": "resolved", "rationale": "Legacy closure",
                                        "checked_revision": 1, "checked_output_id": "ph/1"}}}
    record = {"agent": owner, "source_revision": 1, "output_id": "ph/1",
              "status": "success", "extraction_method": "structured_response", "binding_findings": [],
              "output": {"pharmacy_citations": [],
                         "pharmacy_assessment": ({"evidence_ids": ["c"]} if residual_reference
                                                 else {"limitations": "c withdrawn; limitation remains"})}}
    row = evaluate_tasks(ledger, [record], {"findings": []})[key]
    assert row["status"] == expected_status
    assert row["withdrawn_claim_ids"] == ["c"]
    assert row["superseded_clinical_reviews"][0]["rationale"] == "Legacy closure"
    replay = evaluate_tasks({key: row}, [record], {"findings": []})[key]
    assert replay["attempts"] == row["attempts"]
    assert row["legacy_withdrawal_reconciliation"] == {
        "checked_output_id": "ph/1", "checked_revision": 1}
    newer = evaluate_tasks({key: row}, [{
        **record, "source_revision": 2, "output_id": "ph/2",
    }], {"findings": []})[key]
    assert "legacy_withdrawal_reconciliation" not in newer
    assert newer["checked_output_id"] == "ph/2"


@pytest.mark.parametrize("malformed", [
    None, "bad", [None], [{"claim_id": "c"}],
    [{"claim_id": ["c"], "reason": "unbound", "recovery": "Bind it"}],
    [{"claim_id": "c", "reason": None, "recovery": "Bind it"}],
    [{"claim_id": "c", "reason": "unbound", "recovery": None}],
    [{"claim_id": "c", "reason": "unbound", "recovery": "Bind it",
      "source_handle": ["not-a-handle"]}],
])
def test_malformed_binding_findings_are_unknown_not_crashes(malformed):
    owner = "oncology-pharmacy-specialist"
    key = owner + ":binding_c"
    ledger = {key: {"owner": owner, "finding_id": "binding_c", "status": "unresolved",
                    "baseline_revision": 1, "checked_revision": 1, "checked_output_id": "ph/1",
                    "attempts": 1, "acceptance_checks": [{"kind": "bound_claims", "claim_ids": ["c"]}],
                    "closure_policy": "mechanical_absence"}}
    record = {"agent": owner, "source_revision": 1, "output_id": "ph/1",
              "status": "success", "extraction_method": "structured_response",
              "binding_findings": malformed, "output": {"pharmacy_citations": []}}
    evaluated = evaluate_tasks(ledger, [record], {"findings": []})
    assert evaluated[key]["status"] == "unresolved"
    prepared = prepare_tasks({"sa_revision_tasks": ledger, "workflow_validation": {"findings": []},
                              "sa_revision_requests": [{"agent": owner, "finding_id": "binding_c",
                                                        "reason": "repair"}]}, [record])
    assert prepared[key]["status"] in {"pending", "unresolved"}


def test_invalid_output_does_not_clear_mechanical_task():
    owner = "oncology-pharmacy-specialist"
    key = owner + ":identity"
    record = {"agent": owner, "source_revision": 2, "output_id": "ph/2",
              "status": "error", "extraction_method": "direct_structured_completion", "output": {}}
    ledger = {key: {"owner": owner, "finding_id": "identity", "status": "unresolved",
                    "baseline_revision": 1, "acceptance_checks": [],
                    "closure_policy": "mechanical_absence"}}
    evaluated = evaluate_tasks(ledger, [record], {"status": "clear", "findings": []})
    assert evaluated[key]["status"] == "unresolved"
    assert evaluated[key].get("current_workflow_finding_present") is not False


def test_aggregate_pharmacy_envelope_cannot_preserve_its_own_matrix_task():
    key = "oncology-pharmacy-specialist:pharmacy_current_findings"
    row = {"owner": "oncology-pharmacy-specialist",
           "finding_id": "pharmacy_current_findings", "status": "unresolved",
           "target_field": "pharmacy_assessment", "reason": "Aggregate only",
           "acceptance_checks": [{"kind": "matrix_option_coverage"}]}
    prepared = prepare_tasks({"sa_revision_requests": [row], "sa_revision_tasks": {key: row}}, [])
    assert prepared == {key: None}
    from core.v9_state import merge_revision_task_state
    assert merge_revision_task_state({key: row}, prepared) == {}
    from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
    serde = JsonPlusSerializer(pickle_fallback=True)
    restored = serde.loads_typed(serde.dumps_typed(prepared))
    assert merge_revision_task_state({key: row}, restored) == {}
    ordinary_delta = {"other": {"owner": "other", "finding_id": "other", "status": "pending"}}
    assert merge_revision_task_state({key: row}, ordinary_delta) == {key: row, **ordinary_delta}


def test_binding_task_carries_human_readable_reason():
    prior = {"agent": "primary-oncology-specialist", "source_revision": 0,
             "output_id": "old", "status": "success", "extraction_method": "structured_response",
             "output": {"oncology_citations": []},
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

    normalized = dict(prior)
    normalized["binding_findings"] = [{
        **prior["binding_findings"][0],
        "reason": "normalization_metadata_is_not_clinical_evidence",
    }]
    ledger = prepare_tasks({"sa_revision_requests": [{"agent": "primary-oncology-specialist",
                                                      "reason": "repair"}]}, [normalized])
    description = ledger["primary-oncology-specialist:binding_po_e12"]["description"]
    assert "Drug-name normalization is operational metadata" in description
    assert "withdraw the unsupported claim" in description


def test_legacy_negative_model_verdict_cannot_stay_mechanically_resolved():
    owner = "oncology-pharmacy-specialist"
    key = owner + ":wv_identity"
    review = {
        "status": "resolved", "rationale": "Legacy contradictory closure",
        "resolution_source": "deterministic_mechanical_absence",
        "model_review": {"status": "unresolved", "rationale": "Clinical review rejected the deletion"},
        "checked_output_id": "ph/2", "checked_revision": 2,
    }
    ledger = {key: {
        "owner": owner, "finding_id": "wv_identity", "status": "resolved",
        "target_field": "evidence_obligations.obl_1", "baseline_revision": 1,
        "checked_output_id": "ph/2", "checked_revision": 2, "attempts": 1,
        "acceptance_checks": [], "closure_policy": "mechanical_absence",
        "current_workflow_finding_present": False, "clinical_review": review,
    }}
    record = {"agent": owner, "source_revision": 2, "output_id": "ph/2",
              "status": "success", "extraction_method": "structured_response",
              "output": {"pharmacy_assessment": {"limitations": "current"}}}
    for migrated in (
            evaluate_tasks(ledger, [record], {"status": "clear", "findings": []}),
            prepare_tasks({"sa_revision_tasks": ledger,
                           "workflow_validation": {"status": "clear", "findings": []},
                           "sa_revision_requests": []}, [record])):
        row = migrated[key]
        assert row["status"] == "awaiting_clinical_review"
        assert row["checked_output_id"] == "ph/2"
        assert row["attempts"] == 1
        assert row["superseded_clinical_reviews"] == [review]
        assert "clinical_review" not in row



def _bound_claim_task(owner, claim_id):
    key = f"{owner}:binding_{claim_id}"
    return key, {key: {
        "owner": owner, "finding_id": f"binding_{claim_id}", "status": "unresolved",
        "baseline_revision": 0, "attempts": 0, "acceptance_checks": [
            {"kind": "bound_claims", "path": "", "claim_ids": [claim_id]}],
    }}


def _claim_record(owner, field, claim):
    return {
        "agent": owner, "source_revision": 1, "output_id": f"{owner}/1",
        "status": "success", "extraction_method": "structured_response",
        "binding_findings": [], "output": {field: [claim]},
    }


def test_surgical_rationale_is_an_active_claim_not_a_withdrawn_reference():
    owner = "neurosurgery-specialist"
    key, ledger = _bound_claim_task(owner, "NS-C1")
    record = _claim_record(owner, "surgical_rationale", {
        "claim_id": "NS-C1", "claim": "修订后的手术判断",
        "evidence_handle": "run/neurosurgery/1:receipt:read", "evidence_level": "Level 1",
    })
    row = evaluate_tasks(ledger, [record])[key]
    assert row["status"] == "awaiting_clinical_review"
    assert row["mechanical_failures"] == []
    assert row["withdrawn_claim_ids"] == []


@pytest.mark.parametrize("tool_name", [None, "", "patient_record"])
@pytest.mark.parametrize("field,owner,claim_id", [
    ("imaging_citations", "imaging-specialist", "IMG-C1"),
    ("surgical_rationale", "neurosurgery-specialist", "NS-C10"),
])
def test_patient_record_claims_do_not_require_an_external_handle(tool_name, field, owner, claim_id):
    key, ledger = _bound_claim_task(owner, claim_id)
    record = _claim_record(owner, field, {
        "claim_id": claim_id, "claim": "病历中的患者观察", "citation": "Patient record",
        "evidence_level": "N/A", "tool_name": tool_name,
    })
    row = evaluate_tasks(ledger, [record])[key]
    assert row["status"] == "awaiting_clinical_review"
    assert row["mechanical_failures"] == []


@pytest.mark.parametrize("claim", [
    {"evidence_level": "N/A", "tool_name": "search_evidence"},
    {"evidence_level": "Level 1", "tool_name": "patient_record"},
])
def test_non_exempt_claims_still_require_an_executed_handle(claim):
    owner = "imaging-specialist"
    key, ledger = _bound_claim_task(owner, "IMG-C1")
    record = _claim_record(owner, "imaging_citations", {
        "claim_id": "IMG-C1", "claim": "需要外部证据的判断", **claim,
    })
    row = evaluate_tasks(ledger, [record])[key]
    assert row["status"] == "unresolved"
    assert row["mechanical_failures"] == [
        "Claim lacks a valid executed read/source binding: IMG-C1"]


def test_surgical_binding_review_sees_only_the_requested_rationale_claim():
    from core.audit_identity import _task_source_projection
    owner = "neurosurgery-specialist"
    _, ledger = _bound_claim_task(owner, "NS-C1")
    task = next(iter(ledger.values()))
    output = {"surgical_rationale": [
        {"claim_id": "NS-C1", "claim": "目标手术判断", "evidence_handle": "read-target"},
        {"claim_id": "NS-C9", "claim": "无关手术判断", "evidence_handle": "read-other"},
    ]}
    assert _task_source_projection(output, task) == {"surgical_rationale": [{
        "claim_id": "NS-C1", "claim": "目标手术判断", "evidence_handle": "read-target",
    }]}


@pytest.mark.parametrize("request_finding_id", ["pharmacy_current_findings", "wv_receipt"])
def test_duplicate_pharmacy_receipt_workflow_task_is_merged_into_binding_task(request_finding_id):
    owner = "oncology-pharmacy-specialist"
    binding_key = f"{owner}:binding_ph_1"
    workflow_key = f"{owner}:wv_receipt"
    record = {
        "agent": owner, "source_revision": 1, "output_id": "ph/1",
        "status": "success", "extraction_method": "structured_response",
        "output": {"pharmacy_citations": [{"claim_id": "ph_1", "evidence_handle": "missing"}]},
        "binding_findings": [{
            "claim_id": "ph_1", "reason": "unknown_or_ambiguous_run_handle",
            "recovery": "Read an actual receipt", "source_handle": "missing",
        }],
    }
    ledger = {
        binding_key: {
            "owner": owner, "finding_id": "binding_ph_1", "status": "unresolved",
            "target_field": "ph_1", "baseline_revision": 0, "attempts": 1,
            "acceptance_checks": [{"kind": "bound_claims", "claim_ids": ["ph_1"]}],
        },
        workflow_key: {
            "owner": owner, "finding_id": "wv_receipt", "status": "unresolved",
            "target_field": "pharmacy_citations.ph_1", "baseline_revision": 0,
            "attempts": 1, "acceptance_checks": [],
            "description": "外部药学声明没有有效真实工具回执",
            "closure_policy": "mechanical_absence",
        },
    }
    finding = {
        "owner": owner, "finding_id": "wv_receipt", "kind": "missing_evidence",
        "location": "pharmacy_citations.ph_1",
        "description": "外部药学声明没有有效真实工具回执",
        "repair_instruction": "引用实际回执", "closure_policy": "mechanical_absence",
    }
    request = {"agent": owner, "finding_id": request_finding_id}
    if request_finding_id == "wv_receipt":
        request.update(target_field="pharmacy_citations.ph_1",
                       description="外部药学声明没有有效真实工具回执")
    prepared = prepare_tasks({
        "sa_revision_tasks": ledger,
        "sa_revision_requests": [request],
        "workflow_validation": {"findings": [finding]},
    }, [record])
    assert prepared[workflow_key] is None
    assert prepared[binding_key]["status"] == "pending"
    assert [row["finding_id"] for row in open_tasks(prepared)] == ["binding_ph_1"]


def test_new_duplicate_receipt_finding_does_not_create_second_task():
    owner = "oncology-pharmacy-specialist"
    record = {
        "agent": owner, "source_revision": 0, "output_id": "ph/0",
        "status": "success", "extraction_method": "structured_response",
        "output": {"pharmacy_citations": [{"claim_id": "ph_1", "evidence_handle": "missing"}]},
        "binding_findings": [{
            "claim_id": "ph_1", "reason": "unknown_or_ambiguous_run_handle",
            "recovery": "Read an actual receipt", "source_handle": "missing",
        }],
    }
    finding = {
        "owner": owner, "finding_id": "wv_receipt", "kind": "missing_evidence",
        "location": "pharmacy_citations.ph_1",
        "description": "外部药学声明没有有效真实工具回执",
        "repair_instruction": "引用实际回执", "closure_policy": "mechanical_absence",
    }
    prepared = prepare_tasks({
        "sa_revision_requests": [{"agent": owner, "finding_id": "pharmacy_current_findings"}],
        "workflow_validation": {"findings": [finding]},
    }, [record])
    assert set(prepared) == {f"{owner}:binding_ph_1"}


def test_duplicate_receipt_matching_is_scoped_to_pharmacy_claim_owner():
    owner = "oncology-pharmacy-specialist"
    other = "primary-oncology-specialist"
    pharmacy = {
        "agent": owner, "source_revision": 0, "output_id": "ph/0",
        "status": "success", "extraction_method": "structured_response",
        "output": {"pharmacy_citations": [{"claim_id": "shared", "evidence_handle": "missing"}]},
        "binding_findings": [],
    }
    upstream = {
        "agent": other, "source_revision": 0, "output_id": "onc/0",
        "status": "success", "extraction_method": "structured_response",
        "output": {"oncology_citations": [{"claim_id": "shared", "evidence_handle": "missing"}]},
        "binding_findings": [{
            "claim_id": "shared", "reason": "unknown_or_ambiguous_run_handle",
            "recovery": "Read an actual receipt", "source_handle": "missing",
        }],
    }
    finding = {
        "owner": owner, "finding_id": "wv_receipt", "kind": "missing_evidence",
        "location": "pharmacy_citations.shared",
        "description": "外部药学声明没有有效真实工具回执",
        "repair_instruction": "引用实际回执", "closure_policy": "mechanical_absence",
    }
    prepared = prepare_tasks({
        "sa_revision_requests": [{"agent": owner, "finding_id": "wv_receipt"}],
        "workflow_validation": {"findings": [finding]},
    }, [pharmacy, upstream])
    assert prepared[f"{owner}:wv_receipt"] is not None
    assert f"{owner}:binding_shared" not in prepared
