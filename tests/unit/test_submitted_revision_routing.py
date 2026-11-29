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
        "run_contract_context": {"pharmacy_review_v1": True},
        "sa_revision_tasks": {f"{OWNER}:repair-{index}": task(f"repair-{index}", status)
                              for index, status in enumerate(statuses)},
        "sa_outputs": [{
            "agent": OWNER, "output_id": "output-2", "source_revision": 2,
            "status": "success", "extraction_method": "structured_response",
            "output": {
                "reasoning": "Synthetic submitted revision",
                "primary_tumor_type": "Synthetic tumor",
                "histology": None,
                "systemic_control_status": "unknown",
                "has_targetable_mutation": False,
                "cns_penetrance_level": "unknown",
                "recommended_systemic_drug": None,
                "local_rejected_alternatives": [],
                "oncology_citations": [
                    {"claim_id": f"repair-{index}", "claim": claim,
                     "citation": "Synthetic source", "source_core_summary": claim,
                     "evidence_level": "Level 4", "evidence_handle": f"read-{index}"}
                    for index, claim in enumerate((
                        "Submitted repair", "Second submitted repair", "Third submitted repair"))
                ],
            },
        }],
    }


def pharmacy_output(*, limitations="current", citations=None):
    parameters = (
        "current_medications", "neutrophils", "platelets", "renal_function",
        "hepatic_function", "prior_toxicity", "patient_preferences",
    )
    return {
        "reasoning": "Synthetic pharmacy review",
        "pharmacy_assessment": {
            "medication_reconciliation": [], "option_reviews": [],
            "eligibility_and_safety": [], "monitoring_and_reassessment": [],
            "fact_checks": [{"parameter": parameter, "status": "missing",
                             "assessment": "Not supplied in the synthetic record"}
                            for parameter in parameters],
            "evidence_obligations": [], "findings": [], "limitations": limitations,
        },
        "pharmacy_citations": citations or [],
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


def test_default_evidence_handoff_reviews_submissions_without_pharmacy():
    import core.v9_orchestrator_graph as graph
    current = state()
    context = graph._evidence_reliability_run_context("v1")
    assert context["evidence_handoff_version"] == "1.0.0"
    assert graph._evidence_reliability_run_context("legacy") == {}
    assert graph.route_after_sa_completion({
        **current, "sa_completion_passed": True, "run_contract_context": context,
    }) == "node_submitted_revision_review"


def test_completed_review_resumes_deferred_generation_on_registered_edge():
    import core.v9_orchestrator_graph as graph

    request = {"agent": OWNER, "reason": "non-structured SA output", "instruction": "Repair Output"}
    current = {
        **state(),
        "sa_revision_count": 1,
        "sa_base_revision_count": 1,
        "sa_reviewed_revision_count": 0,
        "sa_preflight_revision_count": 0,
        "sa_revision_dispatch": {
            "authorized": True,
            "revision_count": 1,
            "base_revision_count": 1,
            "reviewed_revision_count": 0,
            "preflight_revision_count": 0,
            "request_sha256": graph._sa_revision_requests_digest([request]),
            "requests": [request],
        },
        "audit_result": {"submitted_revision_review": {"status": "complete"}},
    }
    assert graph._resumable_sa_revision_requests(current) == [request]
    assert graph.route_after_submitted_revision_review(current) == "node_prepare_sa_revisions"
    edges = {(edge.source, edge.target) for edge in graph.build_v9_mdt_graph().get_graph().edges}
    assert ("node_submitted_revision_review", "node_prepare_sa_revisions") in edges


def test_review_interruption_resumes_prior_mechanical_failure_in_same_authorized_pass():
    import core.v9_orchestrator_graph as graph
    clinical = {
        **task("clinical", "awaiting_clinical_review"),
        "baseline_revision": 0, "checked_revision": 1,
        "checked_output_id": "output-1",
    }
    mechanical = {
        **task("mechanical", "pending"),
        "baseline_revision": 0, "checked_revision": 1,
        "checked_output_id": "output-1",
        "mechanical_failures": ["withdrawal_disclosure_required: mechanical"],
    }
    request = {
        "agent": OWNER, "finding_id": "mechanical", "reason": "Mechanical repair",
        "instruction": "Repair and disclose withdrawal", "target_field": "mechanical",
        "acceptance_checks": [], "severity": "clinical_audit",
    }
    current = {
        **state(), "run_contract_context": graph._evidence_reliability_run_context("v1"),
        "patient_input": "synthetic",
        "sa_revision_tasks": {f"{OWNER}:clinical": clinical, f"{OWNER}:mechanical": mechanical},
        "sa_outputs": [{**state()["sa_outputs"][0], "output_id": "output-1", "source_revision": 1}],
        "sa_revision_requests": [], "sa_revision_count": 2,
        "sa_base_revision_count": 2, "sa_reviewed_revision_count": 0,
        "sa_preflight_revision_count": 0,
        "sa_revision_dispatch": {
            "authorized": True, "revision_count": 2, "base_revision_count": 2,
            "reviewed_revision_count": 0, "preflight_revision_count": 0,
            "request_sha256": graph._sa_revision_requests_digest(
                [request], {OWNER: 2}),
            "target_source_revisions": {OWNER: 2},
            "requests": [request],
        },
    }
    review = review_submitted_revisions(current, auditor_config={
        "model": Auditor([raw_response(resolutions(submitted_tasks(current)))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    reviewed = {
        **current, "sa_revision_tasks": review["sa_revision_tasks"],
        "audit_result": {"submitted_revision_review": review},
    }
    assert reviewed["sa_revision_tasks"][f"{OWNER}:clinical"]["status"] == "resolved"
    assert graph._resumable_sa_revision_requests(reviewed) == [request]
    assert graph.route_after_submitted_revision_review(reviewed) == "node_prepare_sa_revisions"

    prepared = graph.node_prepare_sa_revisions(reviewed)
    assert "sa_revision_count" not in prepared
    assert {**reviewed, **prepared}["sa_revision_count"] == 2
    assert prepared["sa_revision_requests"] == [request]
    sends = graph.dispatch_sa_revisions({**reviewed, **prepared})
    assert len(sends) == 1
    assert sends[0].arg["source_revision"] == 2

    current_pass_failure = {
        **reviewed, "sa_revision_tasks": {
            **reviewed["sa_revision_tasks"],
            f"{OWNER}:mechanical": {
                **reviewed["sa_revision_tasks"][f"{OWNER}:mechanical"],
                "checked_revision": 2, "checked_output_id": "output-2",
            },
        },
    }
    assert graph._resumable_sa_revision_requests(current_pass_failure) == []

    late_participant_failure = {
        **reviewed, "sa_revision_dispatch": {
            **reviewed["sa_revision_dispatch"], "target_source_revisions": {OWNER: 1},
        },
    }
    assert graph._resumable_sa_revision_requests(late_participant_failure) == []

    tampered_marker = {
        **reviewed, "sa_revision_dispatch": {
            **reviewed["sa_revision_dispatch"],
            "requests": [{**request, "instruction": "tampered after authorization"}],
        },
    }
    assert graph._resumable_sa_revision_requests(tampered_marker) == []

    tampered_target = {
        **reviewed, "sa_revision_requests": [request],
        "sa_revision_dispatch": {
            **prepared["sa_revision_dispatch"],
            "target_source_revisions": {OWNER: 3},
        },
    }
    assert graph._resumable_sa_revision_requests(tampered_target) == []
    assert not graph._sa_revision_dispatch_allows(tampered_target)


@pytest.mark.parametrize("fresh_finding_present", [False, True])
def test_pharmacy_review_uses_fresh_current_output_findings(monkeypatch, fresh_finding_present):
    owner = "oncology-pharmacy-specialist"
    finding = {"owner": owner, "finding_id": "identity", "description": "Current identity defect",
               "location": "evidence_obligations.e", "repair_instruction": "Reconcile identity",
               "closure_policy": "mechanical_absence"}
    current = {
        "patient_input": "synthetic", "evidence_receipts": [],
        "workflow_validation": {"findings": [] if fresh_finding_present else [finding]},
        "sa_outputs": [{"agent": owner, "output_id": "ph/2", "source_revision": 2,
                        "status": "success", "extraction_method": "structured_response",
                        "output": pharmacy_output()}],
        "sa_revision_tasks": {owner + ":identity": {
            "owner": owner, "finding_id": "identity", "status": "awaiting_clinical_review",
            "required_action": "Reconcile identity", "description": "Identity defect",
            "acceptance_checks": [], "checked_revision": 2, "checked_output_id": "ph/2",
            "attempts": 1, "closure_policy": "mechanical_absence"}},
    }
    monkeypatch.setattr(
        "skills_sa.oncology_pharmacy_sa.scripts.review_contract.validate_review",
        lambda *args: {"status": "issues" if fresh_finding_present else "clear",
                       "findings": [finding] if fresh_finding_present else []})
    verdict = "resolved"
    auditor = Auditor([raw_response(resolutions(submitted_tasks(current), status=verdict)),
                       raw_response(resolutions(submitted_tasks(current), status=verdict))])
    review = review_submitted_revisions(
        current, auditor_config={"model": auditor},
        invoke=lambda call, messages, **kwargs: call(messages))
    assert review["workflow_validation"]["findings"] == ([finding] if fresh_finding_present else [])
    if fresh_finding_present:
        assert review["status"] == "incomplete"
        assert "mechanical-absence" in review["errors"][0]
    else:
        assert review["status"] == "complete"
        updated = submitted_review_audit_update({}, review)
        row = updated["sa_revision_tasks"][owner + ":identity"]
        assert row["status"] == "resolved"
        assert row["current_workflow_finding_present"] is False
        assert row["clinical_review"]["model_review"]["status"] == "resolved"
        assert len(auditor.calls) == 1


def test_r26_patient_quotes_close_mechanically_without_redundant_clinical_review(monkeypatch):
    owner = "oncology-pharmacy-specialist"
    quotes = {
        "ph_pt_myelosupp": "第3周期化疗后IV度中性粒细胞、血小板减少，并出现鼻衄",
        "ph_pt_mri": "右丘脑、右侧颞枕、左颞极、左额、左颞叶、左侧顶叶、左侧大脑脚、小脑蚓部多发斑块状或小圆形轻度强化影",
    }
    tasks = {
        f"{owner}:{finding_id}": {
            "owner": owner, "finding_id": finding_id, "status": "awaiting_clinical_review",
            "target_field": f"pharmacy_citations.{finding_id}",
            "required_action": "Use an exact continuous patient-record quote",
            "description": "Patient quote must be verbatim", "acceptance_checks": [],
            "checked_revision": 1, "checked_output_id": "ph/1", "attempts": 1,
            "closure_policy": "mechanical_absence", "current_workflow_finding_present": False,
        }
        for finding_id in quotes
    }
    tasks[f"{owner}:ph_pt_absent"] = {
        "owner": owner, "finding_id": "ph_pt_absent", "status": "resolved",
        "target_field": "pharmacy_citations.ph_pt_absent", "acceptance_checks": [],
        "checked_revision": 1, "checked_output_id": "ph/1", "attempts": 1,
        "closure_policy": "mechanical_absence", "current_workflow_finding_present": False,
        "clinical_review": {"status": "resolved", "checked_revision": 1,
                            "checked_output_id": "ph/1"},
    }
    current = {
        "patient_input": "\n".join(quotes.values()), "evidence_receipts": [],
        "sa_outputs": [{
            "agent": owner, "output_id": "ph/1", "source_revision": 1,
            "status": "success", "extraction_method": "structured_response",
            "output": pharmacy_output(citations=[{
                "claim_id": finding_id, "claim": "Clinical synthesis",
                "citation": "Patient record", "source_core_summary": quote,
                "evidence_level": "N/A", "claim_type": "patient_observation",
                "evidence_handle": "patient-record",
            } for finding_id, quote in quotes.items()]),
        }],
        "sa_revision_tasks": tasks,
    }
    monkeypatch.setattr(
        "skills_sa.oncology_pharmacy_sa.scripts.review_contract.validate_review",
        lambda *args: {"status": "clear", "findings": []})
    auditor = Auditor([])
    review = review_submitted_revisions(
        current, auditor_config={"model": auditor},
        invoke=lambda call, messages, **kwargs: call(messages))

    assert review["status"] == "complete"
    assert auditor.calls == []
    assert len(review["revision_resolutions"]) == 2
    for finding_id in quotes:
        row = review["sa_revision_tasks"][f"{owner}:{finding_id}"]
        assert row["status"] == "resolved"
        assert row["clinical_review"]["resolution_source"] == "deterministic_mechanical_absence"
        assert "model_review" not in row["clinical_review"]
    assert review["sa_revision_tasks"][f"{owner}:ph_pt_absent"]["status"] == "resolved"
    prior_resolution = {
        "owner": owner, "finding_id": "ph_pt_absent", "status": "resolved",
        "checked_revision": 1, "checked_output_id": "ph/1",
        "rationale": "The absent claim ID was already reconciled",
    }
    previous = {"submitted_revision_review": {
        "status": "complete", "errors": [],
        "reviewed_submission_identities": [_reviewed_submission_identities([prior_resolution])[0]],
        "revision_resolutions": [prior_resolution],
    }}
    audit = submitted_review_audit_update(previous, review)
    reviewed = {**current, "sa_revision_tasks": audit["sa_revision_tasks"],
                "audit_result": audit}
    assert submitted_review_is_current(reviewed)


def test_fixed_quote_closes_while_independent_finding_keeps_review_open(monkeypatch):
    owner = "oncology-pharmacy-specialist"
    independent = {
        "owner": owner, "finding_id": "wv_renal", "kind": "patient_fact",
        "location": "fact_checks.renal", "description": "Renal fact still needs repair",
        "repair_instruction": "Repair the renal fact", "closure_policy": "mechanical_absence",
    }
    current = {
        "patient_input": "原始病历引句", "evidence_receipts": [],
        "sa_outputs": [{
            "agent": owner, "output_id": "ph/1", "source_revision": 1,
            "status": "success", "extraction_method": "structured_response",
            "output": pharmacy_output(citations=[{
                "claim_id": "ph_pt_quote", "claim": "Clinical synthesis",
                "citation": "Patient record", "source_core_summary": "原始病历引句",
                "evidence_level": "N/A", "claim_type": "patient_observation",
            }]),
        }],
        "sa_revision_tasks": {
            f"{owner}:wv_quote": {
                "owner": owner, "finding_id": "wv_quote", "status": "awaiting_clinical_review",
                "target_field": "pharmacy_citations.ph_pt_quote", "acceptance_checks": [],
                "required_action": "Repair quote", "description": "Quote defect",
                "checked_revision": 1, "checked_output_id": "ph/1", "attempts": 1,
                "closure_policy": "mechanical_absence", "current_workflow_finding_present": False,
            },
            f"{owner}:wv_renal": {
                "owner": owner, "finding_id": "wv_renal", "status": "awaiting_clinical_review",
                "target_field": "fact_checks.renal", "acceptance_checks": [],
                "required_action": "Repair renal fact", "description": "Renal fact defect",
                "checked_revision": 1, "checked_output_id": "ph/1", "attempts": 1,
                "closure_policy": "mechanical_absence", "current_workflow_finding_present": True,
            },
        },
    }
    monkeypatch.setattr(
        "skills_sa.oncology_pharmacy_sa.scripts.review_contract.validate_review",
        lambda *args: {"status": "issues", "findings": [independent]})
    auditor = Auditor([raw_response(resolutions([
        {"owner": owner, "finding_id": "wv_renal"},
    ], status="unresolved"))])
    review = review_submitted_revisions(
        current, auditor_config={"model": auditor},
        invoke=lambda call, messages, **kwargs: call(messages))

    quote = review["sa_revision_tasks"][f"{owner}:wv_quote"]
    renal = review["sa_revision_tasks"][f"{owner}:wv_renal"]
    assert quote["status"] == "resolved"
    assert quote["clinical_review"]["resolution_source"] == "deterministic_mechanical_absence"
    assert renal["status"] == "unresolved"
    assert renal["current_workflow_finding_present"] is True
    assert len(auditor.calls) == 1
    audit = submitted_review_audit_update({}, review)
    assert not submitted_review_is_current({
        **current, "sa_revision_tasks": audit["sa_revision_tasks"], "audit_result": audit,
    })


def test_deleted_or_clinically_checked_citation_keeps_negative_review(monkeypatch):
    owner = "oncology-pharmacy-specialist"
    finding_ids = ("deleted", "ph_acceptance", "ph_withdrawn")
    current = {
        "patient_input": "synthetic", "evidence_receipts": [],
        "sa_outputs": [{
            "agent": owner, "output_id": "ph/1", "source_revision": 1,
            "status": "success", "extraction_method": "structured_response",
            "output": pharmacy_output(citations=[{
                "claim_id": claim_id, "claim": "Clinical synthesis",
                "citation": "Synthetic source", "source_core_summary": "exact quote",
                "evidence_level": "Level 4",
            } for claim_id in ("ph_acceptance", "ph_withdrawn")]),
        }],
        "sa_revision_tasks": {
            f"{owner}:{finding_id}": {
                "owner": owner, "finding_id": finding_id, "status": "awaiting_clinical_review",
                "target_field": f"pharmacy_citations.{finding_id}",
                "required_action": "Repair citation", "description": "Citation defect",
                "acceptance_checks": ([{"kind": "nonempty_field",
                                       "path": "pharmacy_assessment.limitations"}]
                                      if finding_id == "ph_acceptance" else []),
                "checked_revision": 1, "checked_output_id": "ph/1", "attempts": 1,
                "closure_policy": "mechanical_absence", "current_workflow_finding_present": False,
                **({"withdrawn_claim_ids": ["ph_withdrawn"]} if finding_id == "ph_withdrawn" else {}),
            }
            for finding_id in finding_ids
        },
    }
    monkeypatch.setattr(
        "skills_sa.oncology_pharmacy_sa.scripts.review_contract.validate_review",
        lambda *args: {"status": "clear", "findings": []})
    auditor = Auditor([raw_response(resolutions(submitted_tasks(current), status="unresolved"))])
    review = review_submitted_revisions(
        current, auditor_config={"model": auditor},
        invoke=lambda call, messages, **kwargs: call(messages))

    assert review["status"] == "complete"
    assert len(auditor.calls) == 1
    for finding_id in finding_ids:
        row = review["sa_revision_tasks"][f"{owner}:{finding_id}"]
        assert row["status"] == "unresolved"
        assert row["clinical_review"]["status"] == "unresolved"
        assert row["clinical_review"].get("resolution_source") != "deterministic_mechanical_absence"


def test_invalid_pharmacy_output_cannot_mechanically_close_old_task(monkeypatch):
    owner = "oncology-pharmacy-specialist"
    key = owner + ":identity"
    current = {
        "patient_input": "synthetic", "evidence_receipts": [],
        "sa_outputs": [{"agent": owner, "output_id": "ph/2", "source_revision": 2,
                        "status": "error", "extraction_method": "direct_structured_completion",
                        "output": {}}],
        "sa_revision_tasks": {key: {
            "owner": owner, "finding_id": "identity", "status": "awaiting_clinical_review",
            "required_action": "Reconcile identity", "description": "Identity defect",
            "acceptance_checks": [], "checked_revision": 2, "checked_output_id": "ph/2",
            "attempts": 1, "closure_policy": "mechanical_absence",
            "current_workflow_finding_present": False}},
    }
    monkeypatch.setattr(
        "skills_sa.oncology_pharmacy_sa.scripts.review_contract.validate_review",
        lambda *args: (_ for _ in ()).throw(AssertionError("invalid Output cannot supply a fresh observation")))
    review = review_submitted_revisions(
        current, auditor_config={"model": Auditor([
            raw_response(resolutions(submitted_tasks(current), status="unresolved"))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    row = review["sa_revision_tasks"][key]
    assert review["status"] == "incomplete"
    assert row["status"] == "awaiting_clinical_review"
    assert row["current_workflow_finding_present"] is True


def test_schema_invalid_pharmacy_output_is_unknown_not_mechanical_absence():
    owner = "oncology-pharmacy-specialist"
    key = owner + ":wv_schema_quote"
    current = {
        "patient_input": "原始病历引句", "evidence_receipts": [],
        "run_contract_context": validate_context({
            "pharmacy_review_v1": True, "evidence_handoff_version": "1.0.0",
            "receipt_run_id": "schema-invalid-test",
        }),
        "sa_outputs": [{
            "agent": owner, "output_id": "ph/2", "source_revision": 2,
            "status": "success", "extraction_method": "structured_response",
            "output": {
                "pharmacy_assessment": {"limitations": "missing required schema fields"},
                "pharmacy_citations": [{
                    "claim_id": "ph_pt_schema", "claim": "Clinical synthesis",
                    "source_core_summary": "原始病历引句",
                }],
            },
        }],
        "sa_revision_tasks": {key: {
            "owner": owner, "finding_id": "wv_schema_quote",
            "status": "awaiting_clinical_review",
            "target_field": "pharmacy_citations.ph_pt_schema",
            "required_action": "Use an exact patient quote", "description": "Quote defect",
            "acceptance_checks": [], "checked_revision": 2, "checked_output_id": "ph/2",
            "attempts": 1, "closure_policy": "mechanical_absence",
            "current_workflow_finding_present": False}},
    }
    prior_resolution = {
        **resolutions(submitted_tasks(current), status="unresolved")[0],
        "checked_revision": 2, "checked_output_id": "ph/2",
    }
    previous = {"submitted_revision_review": {
        "status": "complete", "errors": [],
        "reviewed_submission_identities": [_reviewed_submission_identities([prior_resolution])[0]],
        "revision_resolutions": [prior_resolution],
    }}
    auditor = Auditor([raw_response([prior_resolution])])
    review = review_submitted_revisions(
        current, auditor_config={"model": auditor},
        invoke=lambda call, messages, **kwargs: call(messages))

    assert "workflow_validation" not in review
    assert review["revision_resolutions"] == []
    assert auditor.calls == []
    row = review["sa_revision_tasks"][key]
    assert row["status"] == "unresolved"
    assert row["current_workflow_finding_present"] is True
    assert "Current source output is unavailable or failed exact specialist schema validation" in row[
        "mechanical_failures"]
    audit = submitted_review_audit_update(previous, review)
    retained = audit["submitted_revision_review"]["revision_resolutions"][0]
    assert retained["status"] == "unresolved"
    assert "superseded_review" not in retained
    assert not submitted_review_is_current({
        **current, "sa_revision_tasks": audit["sa_revision_tasks"], "audit_result": audit,
    })


def test_deleted_binding_requires_disclosure_before_independent_review():
    import core.v9_orchestrator_graph as graph
    current = {**state(), "run_contract_context": {"pharmacy_review_v1": True}}
    current["sa_outputs"][0]["output"]["oncology_citations"] = [
        {"claim_id": "replacement-a", "claim": "Split replacement", "evidence_handle": "read-a"},
        {"claim_id": "replacement-b", "claim": "Split replacement", "evidence_handle": "read-b"},
    ]
    current["sa_outputs"][0]["binding_findings"] = []
    key = f"{OWNER}:binding_repair-0"
    current["sa_revision_tasks"] = {key: {
        **task("binding_repair-0", "unresolved"),
        "closure_policy": "mechanical_absence", "baseline_revision": 2,
        "acceptance_checks": [{"kind": "bound_claims", "claim_ids": ["repair-0"]}],
    }}
    auditor = Auditor([raw_response(resolutions([
        {"owner": OWNER, "finding_id": "binding_repair-0"},
    ]))])
    review = review_submitted_revisions(
        current, auditor_config={"model": auditor},
        invoke=lambda call, messages, **kwargs: call(messages))
    row = review["sa_revision_tasks"][key]
    assert review["status"] == "not_required"
    assert review["errors"] == []
    assert row["status"] == "unresolved"
    assert row["withdrawn_claim_ids"] == ["repair-0"]
    assert any(failure.startswith("withdrawal_disclosure_required:repair-0")
               for failure in row["mechanical_failures"])
    assert len(auditor.calls) == 0
    audit = submitted_review_audit_update({}, review)
    reduced = audit["sa_revision_tasks"][key]
    assert reduced["status"] == "unresolved"
    assert reduced["withdrawn_claim_ids"] == ["repair-0"]
    assert graph.route_after_submitted_revision_review({
        **current, "sa_revision_tasks": audit["sa_revision_tasks"], "audit_result": audit,
    }) == "node_prepare_quality_repair"


def test_non_pharmacy_source_owned_withdrawal_disclosure_can_close():
    current = state()
    current["sa_outputs"][0]["output"].update(
        oncology_citations=[],
        local_rejected_alternatives=[
            "repair-0 withdrawn because unsupported; remaining limitation: reassess if new evidence arrives",
        ])
    current["sa_outputs"][0]["binding_findings"] = []
    key = f"{OWNER}:binding_repair-0"
    current["sa_revision_tasks"] = {key: {
        **task("binding_repair-0"),
        "closure_policy": "mechanical_absence", "baseline_revision": 2,
        "acceptance_checks": [{"kind": "bound_claims", "claim_ids": ["repair-0"]}],
    }}
    review = review_submitted_revisions(
        current, auditor_config={"model": Auditor([
            raw_response(resolutions(submitted_tasks(current)))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    audit = submitted_review_audit_update({}, review)
    row = audit["sa_revision_tasks"][key]
    assert review["status"] == "complete"
    assert row["status"] == "resolved"
    assert row["withdrawn_claim_ids"] == ["repair-0"]


def test_resolved_withdrawal_checkpoint_replays_disclosure_gate():
    from core.revision_tracking import evaluate_tasks
    current = state()
    current["sa_outputs"][0]["output"]["oncology_citations"] = []
    current["sa_outputs"][0]["binding_findings"] = []
    key = f"{OWNER}:binding_ro_c3_asco_rec345"
    claim_id = "ro_c3_asco_rec345"
    ledger = {key: {
        **task("binding_ro_c3_asco_rec345", "resolved"),
        "closure_policy": "mechanical_absence", "baseline_revision": 2,
        "current_workflow_finding_present": False,
        "withdrawn_claim_ids": [claim_id],
        "acceptance_checks": [{"kind": "bound_claims", "claim_ids": [claim_id]}],
        "clinical_review": {
            "status": "resolved", "rationale": "Legacy deterministic closure",
            "resolution_source": "deterministic_mechanical_absence",
            "checked_revision": 2, "checked_output_id": "output-2",
        },
    }}
    undisclosed = evaluate_tasks(ledger, current["sa_outputs"], {"findings": []})[key]
    assert undisclosed["status"] == "unresolved"
    assert any(failure.startswith("withdrawal_disclosure_required:" + claim_id)
               for failure in undisclosed["mechanical_failures"])

    current["sa_outputs"][0]["output"]["local_rejected_alternatives"] = [
        claim_id + " withdrawn because the prior wording was unsupported; "
        "remaining limitation: reassess only with direct evidence.",
    ]
    disclosed = evaluate_tasks(ledger, current["sa_outputs"], {"findings": []})[key]
    assert disclosed["status"] == "awaiting_clinical_review"
    assert disclosed["mechanical_failures"] == []
    assert disclosed["legacy_withdrawal_reconciliation"] == {
        "checked_output_id": "output-2", "checked_revision": 2,
    }


@pytest.mark.parametrize("status", ["awaiting_clinical_review", "resolved"])
def test_legacy_binding_without_acceptance_checks_cannot_bypass_withdrawal(status):
    current = state()
    current["sa_outputs"][0]["output"]["oncology_citations"] = []
    current["sa_outputs"][0]["binding_findings"] = []
    key = f"{OWNER}:binding_repair-0"
    current["sa_revision_tasks"] = {key: {
        **task("binding_repair-0", status), "baseline_revision": 2,
        "closure_policy": "mechanical_absence", "acceptance_checks": [],
        "current_workflow_finding_present": False,
    }}
    auditor = Auditor([])
    review = review_submitted_revisions(
        current, auditor_config={"model": auditor},
        invoke=lambda call, messages, **kwargs: call(messages))
    row = review["sa_revision_tasks"][key]
    assert review["status"] == "not_required"
    assert row["status"] == "unresolved"
    assert row["acceptance_checks"] == [{
        "kind": "bound_claims", "path": "", "claim_ids": ["repair-0"],
    }]
    assert any(failure.startswith("withdrawal_disclosure_required:repair-0")
               for failure in row["mechanical_failures"])
    assert auditor.calls == []


def test_nested_citation_replay_fields_cannot_smuggle_withdrawal_disclosure():
    owner = "molecular-pathology-specialist"
    claim_id = "repair-0"
    hidden = (
        claim_id + " withdrawn because unsupported; "
        "remaining limitation: reassess only with direct evidence."
    )
    record = {
        "agent": owner, "output_id": "molecular/2", "source_revision": 2,
        "status": "success", "extraction_method": "structured_response",
        "binding_findings": [],
        "output": {
            "reasoning": "Synthetic molecular assessment",
            "oncokb_evidence_level": None, "variant_details": [],
            "further_testing_required": False, "testing_priority": "none",
            "clinical_trial_options": [], "molecular_citations": [],
            "local_rejected_alternatives": [],
            "drug_safety_disclosures": [{
                "drug_name": "synthetic",
                "citation": {
                    "claim_id": "other-claim", "claim": "Unrelated current claim",
                    "citation": "Synthetic label", "evidence_handle": "read-other",
                    "source_core_summary": hidden, "evidence_level": "Drug label",
                    "tool_args": {"query": hidden},
                },
            }],
        },
    }
    key = f"{owner}:binding_{claim_id}"
    ledger = {key: {
        "owner": owner, "finding_id": f"binding_{claim_id}",
        "status": "awaiting_clinical_review", "target_field": claim_id,
        "required_action": "Bind or withdraw", "description": "Binding defect",
        "checked_output_id": "molecular/2", "checked_revision": 2,
        "baseline_revision": 2, "attempts": 1,
        "closure_policy": "mechanical_absence", "current_workflow_finding_present": False,
        "acceptance_checks": [{"kind": "bound_claims", "claim_ids": [claim_id]}],
    }}
    from core.revision_context import submitted_clinical_observation
    from core.revision_tracking import evaluate_tasks
    assert hidden not in json.dumps(submitted_clinical_observation(record["output"]))
    row = evaluate_tasks(ledger, [record], {"findings": []})[key]
    assert row["status"] == "unresolved"
    assert any(failure.startswith("withdrawal_disclosure_required:" + claim_id)
               for failure in row["mechanical_failures"])


def test_withdrawal_reconciliation_is_bound_to_current_disclosure_content():
    from core.revision_tracking import apply_audit_resolutions, evaluate_tasks
    current = state()
    disclosure = (
        "repair-0 withdrawn because the prior wording was unsupported; "
        "remaining limitation: reassess only with direct evidence."
    )
    current["sa_outputs"][0]["output"].update(
        oncology_citations=[], local_rejected_alternatives=[disclosure])
    current["sa_outputs"][0]["binding_findings"] = []
    key = f"{OWNER}:binding_repair-0"
    ledger = {key: {
        **task("binding_repair-0"), "closure_policy": "mechanical_absence",
        "baseline_revision": 2,
        "acceptance_checks": [{"kind": "bound_claims", "claim_ids": ["repair-0"]}],
    }}
    evaluated = evaluate_tasks(ledger, current["sa_outputs"], {"findings": []})
    marker = evaluated[key]["withdrawal_disclosure_reconciliation"]
    assert len(marker["disclosure_sha256"]) == 64
    resolved = apply_audit_resolutions(evaluated, resolutions([evaluated[key]]))
    replay = evaluate_tasks(resolved, current["sa_outputs"], {"findings": []})[key]
    assert replay["status"] == "resolved"
    assert replay["attempts"] == resolved[key]["attempts"]

    for invalid_hash in (None, "0" * 64):
        forged = {key: dict(resolved[key])}
        forged[key]["withdrawal_disclosure_reconciliation"] = {
            **marker, "disclosure_sha256": invalid_hash,
        }
        rechecked = evaluate_tasks(forged, current["sa_outputs"], {"findings": []})[key]
        assert rechecked["status"] == "awaiting_clinical_review"
        assert rechecked["withdrawal_disclosure_reconciliation"]["disclosure_sha256"] == marker[
            "disclosure_sha256"]

    current["sa_outputs"][0]["output"]["local_rejected_alternatives"] = []
    removed = evaluate_tasks(resolved, current["sa_outputs"], {"findings": []})[key]
    assert removed["status"] == "unresolved"
    assert "withdrawal_disclosure_reconciliation" not in removed
    assert any(failure.startswith("withdrawal_disclosure_required:repair-0")
               for failure in removed["mechanical_failures"])


def test_schema_invalid_output_cannot_complete_independent_review():
    current = state()
    key = f"{OWNER}:binding_repair-0"
    current["sa_revision_tasks"] = {key: {
        **task("binding_repair-0"), "closure_policy": "mechanical_absence",
        "baseline_revision": 2, "withdrawn_claim_ids": ["repair-0"],
        "acceptance_checks": [{"kind": "bound_claims", "claim_ids": ["repair-0"]}],
    }}
    current["sa_outputs"][0]["binding_findings"] = []
    current["sa_outputs"][0]["output"] = {
        "oncology_citations": [],
        "local_rejected_alternatives": [
            "repair-0 withdrawn because unsupported; "
            "remaining limitation: reassess with direct evidence",
        ],
    }
    auditor = Auditor([])
    review = review_submitted_revisions(
        current, auditor_config={"model": auditor},
        invoke=lambda call, messages, **kwargs: call(messages))
    row = review["sa_revision_tasks"][key]
    assert review["status"] == "not_required"
    assert row["status"] == "unresolved"
    assert "Current source output is unavailable or failed exact specialist schema validation" in row[
        "mechanical_failures"]
    assert auditor.calls == []


@pytest.mark.parametrize("malformed_output", [["nonempty-list"], "nonempty-string"])
def test_malformed_output_cannot_crash_withdrawal_marker_replay(malformed_output):
    from core.revision_tracking import evaluate_tasks
    current = state()
    current["sa_outputs"][0]["output"] = malformed_output
    current["sa_outputs"][0]["binding_findings"] = []
    key = f"{OWNER}:binding_repair-0"
    ledger = {key: {
        **task("binding_repair-0", "resolved"), "closure_policy": "mechanical_absence",
        "baseline_revision": 2, "withdrawn_claim_ids": ["repair-0"],
        "acceptance_checks": [{"kind": "bound_claims", "claim_ids": ["repair-0"]}],
        "withdrawal_disclosure_reconciliation": {
            "checked_output_id": "output-2", "checked_revision": 2,
            "claim_ids": ["repair-0"], "disclosure_sha256": "0" * 64,
        },
    }}
    row = evaluate_tasks(ledger, current["sa_outputs"], {"findings": []})[key]
    assert row["status"] == "unresolved"
    assert "withdrawal_disclosure_reconciliation" not in row


@pytest.mark.parametrize("failure_mode", ["new_failed_generation", "missing_owner", "unknown_owner"])
def test_unavailable_latest_generation_cannot_reuse_old_resolved_receipt(failure_mode):
    import core.v9_orchestrator_graph as graph
    current = state()
    current["sa_outputs"][0]["output"].update(
        oncology_citations=[],
        local_rejected_alternatives=[
            "repair-0 withdrawn because unsupported; "
            "remaining limitation: reassess only with direct evidence",
        ])
    current["sa_outputs"][0]["binding_findings"] = []
    key = f"{OWNER}:binding_repair-0"
    current["sa_revision_tasks"] = {key: {
        **task("binding_repair-0"), "closure_policy": "mechanical_absence",
        "baseline_revision": 2, "withdrawn_claim_ids": ["repair-0"],
        "acceptance_checks": [{"kind": "bound_claims", "claim_ids": ["repair-0"]}],
    }}
    first = review_submitted_revisions(
        current, auditor_config={"model": Auditor([
            raw_response(resolutions(submitted_tasks(current)))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    audit = submitted_review_audit_update({}, first)
    resolved_state = {**current, "sa_revision_tasks": audit["sa_revision_tasks"],
                      "audit_result": audit}
    assert submitted_review_is_current(resolved_state)

    record = current["sa_outputs"][0]
    if failure_mode == "new_failed_generation":
        resolved_state["sa_outputs"] = [dict(
            record, output_id="output-3", source_revision=3, status="error")]
    elif failure_mode == "missing_owner":
        resolved_state["sa_outputs"] = []
    else:
        resolved_state["sa_outputs"] = [dict(record, agent="unknown-specialist")]
    auditor = Auditor([])
    replay = review_submitted_revisions(
        resolved_state, auditor_config={"model": auditor},
        invoke=lambda call, messages, **kwargs: call(messages))
    replay_audit = submitted_review_audit_update(audit, replay)
    replay_state = {**resolved_state, "sa_revision_tasks": replay_audit["sa_revision_tasks"],
                    "audit_result": replay_audit}
    assert replay["status"] == "not_required"
    assert replay["sa_revision_tasks"][key]["status"] == "unresolved"
    assert auditor.calls == []
    assert not submitted_review_is_current(replay_state)
    assert graph.route_after_submitted_revision_review(replay_state) == "node_prepare_quality_repair"


@pytest.mark.parametrize("container", [["nonempty"], "nonempty"])
def test_malformed_pharmacy_assessment_is_rejected_before_workflow_validation(container, monkeypatch):
    owner = "oncology-pharmacy-specialist"
    key = f"{owner}:identity"
    output = pharmacy_output()
    output["pharmacy_assessment"] = container
    current = {
        "sa_outputs": [{"agent": owner, "output_id": "ph/2", "source_revision": 2,
                        "status": "success", "extraction_method": "structured_response",
                        "output": output}],
        "sa_revision_tasks": {key: {
            "owner": owner, "finding_id": "identity", "status": "awaiting_clinical_review",
            "required_action": "Reconcile identity", "description": "Identity defect",
            "acceptance_checks": [], "checked_revision": 2, "checked_output_id": "ph/2",
            "attempts": 1, "closure_policy": "mechanical_absence"}},
    }
    monkeypatch.setattr(
        "skills_sa.oncology_pharmacy_sa.scripts.review_contract.validate_review",
        lambda *args: (_ for _ in ()).throw(AssertionError("invalid schema cannot reach validation")))
    auditor = Auditor([])
    review = review_submitted_revisions(
        current, auditor_config={"model": auditor},
        invoke=lambda call, messages, **kwargs: call(messages))
    assert review["status"] == "not_required"
    assert review["sa_revision_tasks"][key]["status"] == "unresolved"
    assert auditor.calls == []


def test_malformed_upstream_is_rejected_before_pharmacy_source_projection(monkeypatch):
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import source_context
    owner = "oncology-pharmacy-specialist"
    key = f"{owner}:identity"
    from tests.unit.test_systemic_contract_v2 import primary as primary_v2
    primary = state()["sa_outputs"][0]
    primary["output"] = primary_v2()
    primary["output"]["systemic_assessment"] = ["nonempty"]
    assert source_context([primary])["source_option_errors"]
    current = {
        "sa_outputs": [primary, {
            "agent": owner, "output_id": "ph/2", "source_revision": 2,
            "status": "success", "extraction_method": "structured_response",
            "output": pharmacy_output(),
        }],
        "sa_revision_tasks": {key: {
            "owner": owner, "finding_id": "identity", "status": "awaiting_clinical_review",
            "required_action": "Reconcile identity", "description": "Identity defect",
            "acceptance_checks": [], "checked_revision": 2, "checked_output_id": "ph/2",
            "attempts": 1, "closure_policy": "mechanical_absence"}},
    }
    monkeypatch.setattr(
        "skills_sa.oncology_pharmacy_sa.scripts.review_contract.validate_review",
        lambda *args: (_ for _ in ()).throw(AssertionError("invalid upstream cannot reach validation")))
    auditor = Auditor([])
    review = review_submitted_revisions(
        current, auditor_config={"model": auditor},
        invoke=lambda call, messages, **kwargs: call(messages))
    assert review["status"] == "not_required"
    assert review["sa_revision_tasks"][key]["status"] == "unresolved"
    assert auditor.calls == []


def test_legacy_awaiting_non_mechanical_binding_requires_disclosure_before_review():
    current = state()
    current["sa_outputs"][0]["output"]["oncology_citations"] = []
    current["sa_outputs"][0]["binding_findings"] = []
    key = f"{OWNER}:binding_repair-0"
    current["sa_revision_tasks"] = {key: {
        **task("binding_repair-0"), "baseline_revision": 2,
        "closure_policy": "independent_review", "withdrawn_claim_ids": ["repair-0"],
        "acceptance_checks": [{"kind": "bound_claims", "claim_ids": ["repair-0"]}],
    }}
    auditor = Auditor([])
    undisclosed = review_submitted_revisions(
        current, auditor_config={"model": auditor},
        invoke=lambda call, messages, **kwargs: call(messages))
    assert undisclosed["status"] == "not_required"
    assert undisclosed["sa_revision_tasks"][key]["status"] == "unresolved"
    assert auditor.calls == []

    current["sa_outputs"][0]["output"]["local_rejected_alternatives"] = [
        "repair-0 withdrawn because the prior wording was unsupported; "
        "remaining limitation: reassess only with direct evidence.",
    ]
    auditor = Auditor([raw_response(resolutions(submitted_tasks(current)))])
    disclosed = review_submitted_revisions(
        current, auditor_config={"model": auditor},
        invoke=lambda call, messages, **kwargs: call(messages))
    assert disclosed["status"] == "complete"
    assert disclosed["sa_revision_tasks"][key]["status"] == "resolved"
    assert len(auditor.calls) == 1


def test_r4_binding_withdrawals_do_not_trigger_duplicate_nlp_gate():
    from core.revision_context import (
        CLAIM_WITHDRAWAL_DISCLOSURE_INSTRUCTION, revision_task_instructions,
    )

    claim_ids = (
        "po_p01", "po_p03", "po_p06", "po_p07", "po_p08",
        "po_p09", "po_p10", "po_p12", "po_p14", "po_p16",
    )
    actual_rev2_alternatives = [
        "不推荐继续把替莫唑胺+阿帕替尼+卡瑞利珠单抗当作长期方案：四~六线期间颅内连续进展（2022-10 颅内PD、2023-02 新发脑病灶），该组合无乳腺癌脑转移III期证据（本轮未取得替莫唑胺相关指南/说明书正文，属来源缺口）；仅在等待复核与局部放疗的2–4周内可作桥接（PO-OPT-1）。",
        "不推荐传统细胞毒单药（紫杉类、蒽环类、卡培他滨或铂类再挑战）作为首选：血脑屏障穿透有限，BCBM 客观缓解率约4–55%、中位PFS多不足4个月，且现有证据不足以支持以常规细胞毒单药作为脑转移的主要治疗（po_e02、po_e05）；本患者另有多轮IV度骨髓抑制史。",
        "不把 Dato-DXd 列为常规选项：仅有单臂II期 TUXEDO-2 数据（CNS ORR 37.5%、mPFS 4.2个月）与未获批状态，且本轮无法取得 NCT 号审计（po_e07、po_e11、GAP-08）。",
        "不在未检测的情况下使用 PARP 抑制剂或 PD-L1 导向免疫联合：gBRCA1/2 与 PD-L1 自2021-11建议后被患者拒绝检测，从未有结果；奥拉帕利/他拉唑帕利与帕博利珠单抗+化疗只能作为检测依赖候选（po_e08、po_e09、GAP-04）。",
        "不启用内分泌治疗或抗HER2治疗：2014年ER弱阳性不作为当前依据，2020-07穿刺与2021-01术后病理均为 ER(-)PR(-)HER2(-)，TNBC缺乏内分泌/抗HER2作用靶点（po_e06）。",
        "不因2021-12~2022-02三线期间“颅内缩小71.4%”而重启吉西他滨+顺铂：该线后出现IV度中性粒细胞与血小板减少、鼻衄、贫血加重及粒缺性发热，骨髓储备已受损；“曾有效”不等于可安全再挑战。",
        "不把“末次化疗结束时间2023-4-16”当作已确认的停药或治疗终止，也不据此判定六线或2023-03伽玛刀失败：病历无停药医嘱/原因，且2023-03-10之后没有复评影像（GAP-02、GAP-05）。",
        "不以贝伐珠单抗单药作为抗肿瘤治疗：本轮可引用证据中其定位仅为立体定向放疗后放射性坏死相关水肿的症状性选择（7.5 mg/kg 每2周、中位4周期，III/B），需前瞻性验证（po_e10）。",
        "不将“影像上多发斑块状轻度强化/非强化灶”直接等同于全部为活动性转移并据此扩大照射或换药：术后改变与放射性坏死可与进展混淆，需放疗科/影像科复核（放疗科与影像科 SA 已分别记录该不确定性）。",
        "不在缺乏血常规、肝肾功能、凝血与体重/BSA 的情况下生成任何绝对剂量或预处理医嘱：本轮所有拟议药物 dose_value 保持 null（GAP-01、GAP-03）。",
    ]
    current = state()
    current["sa_outputs"][0]["output"].update(
        oncology_citations=[], local_rejected_alternatives=actual_rev2_alternatives,
    )
    current["sa_outputs"][0]["binding_findings"] = []
    current["sa_revision_tasks"] = {
        f"{OWNER}:binding_{claim_id}": {
            **task(f"binding_{claim_id}", "unresolved"),
            "target_field": claim_id,
            "required_action": (
                "Fix: call list_run_receipts to find the exact executed search/label receipt; "
                "then call fetch_evidence_receipt with that receipt_id (and the hit/section "
                "selector) to READ the source text; then set the claim's evidence_handle to "
                "the read receipt's returned evidence_handle. A search hit handle (…:hit:N) "
                "is not a read handle. If no supporting source exists, remove or qualify the "
                "claim and disclose that. Source handle: None"
            ),
            "closure_policy": "mechanical_absence", "baseline_revision": 2,
            "acceptance_checks": [{"kind": "bound_claims", "claim_ids": [claim_id]}],
        }
        for claim_id in claim_ids
    }

    prompt_rows = json.loads(revision_task_instructions(
        list(current["sa_revision_tasks"].values())))
    assert len(prompt_rows) == len(claim_ids)
    assert all(row["withdrawal_disclosure_contract"]
               == CLAIM_WITHDRAWAL_DISCLOSURE_INSTRUCTION for row in prompt_rows)
    assert all("exact claim ID" in row["withdrawal_disclosure_contract"]
               and "local_rejected_alternatives" in row["withdrawal_disclosure_contract"]
               and "keep its exact claim_id" in row["withdrawal_disclosure_contract"]
               and "renaming or" in row["withdrawal_disclosure_contract"]
               and "newly independent claim" in row["withdrawal_disclosure_contract"]
               for row in prompt_rows)

    expected = [{"owner": OWNER, "finding_id": f"binding_{claim_id}"}
                for claim_id in claim_ids]
    undisclosed_auditor = Auditor([raw_response(resolutions(expected))])
    undisclosed = review_submitted_revisions(
        current, auditor_config={"model": undisclosed_auditor},
        invoke=lambda call, messages, **kwargs: call(messages))
    assert undisclosed["status"] == "not_required"
    assert undisclosed["errors"] == []
    assert len(undisclosed_auditor.calls) == 0
    assert all(row["current_workflow_finding_present"] is False
               and row["status"] == "unresolved"
               for row in undisclosed["sa_revision_tasks"].values())

    current["sa_outputs"][0]["output"]["local_rejected_alternatives"] += [
        f"{claim_id} withdrawn because the prior wording was unsupported; "
        "remaining limitation: the claim stays unavailable; next action: reassess only "
        "with direct evidence."
        for claim_id in claim_ids
    ]
    expected = [{"owner": OWNER, "finding_id": f"binding_{claim_id}"}
                for claim_id in claim_ids]
    auditor = Auditor([raw_response(resolutions(expected))])
    disclosed = review_submitted_revisions(
        current, auditor_config={"model": auditor},
        invoke=lambda call, messages, **kwargs: call(messages))
    assert disclosed["status"] == "complete"
    assert len(auditor.calls) == 1
    audited = submitted_review_audit_update({}, disclosed)
    assert all(row["status"] == "resolved" for row in audited["sa_revision_tasks"].values())


def test_withdrawal_negative_review_is_not_overridden_by_mechanical_absence():
    import core.v9_orchestrator_graph as graph
    current = {**state(), "run_contract_context": {"pharmacy_review_v1": True}}
    current["sa_outputs"][0]["output"].update(
        oncology_citations=[],
        local_rejected_alternatives=[
            "repair-0 withdrawn because the cited passage did not support the prior wording; "
            "remaining limitation: reassess only if direct evidence becomes available",
        ])
    current["sa_outputs"][0]["binding_findings"] = []
    key = f"{OWNER}:binding_repair-0"
    current["sa_revision_tasks"] = {key: {
        **task("binding_repair-0"),
        "closure_policy": "mechanical_absence", "baseline_revision": 2,
        "acceptance_checks": [{"kind": "bound_claims", "claim_ids": ["repair-0"]}],
    }}
    review = review_submitted_revisions(
        current, auditor_config={"model": Auditor([
            raw_response(resolutions(submitted_tasks(current), status="unresolved"))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    audit = submitted_review_audit_update({}, review)
    reviewed = {**current, "sa_revision_tasks": audit["sa_revision_tasks"],
                "audit_result": audit}
    row = reviewed["sa_revision_tasks"][key]
    assert review["status"] == "complete"
    assert row["status"] == "unresolved"
    assert row["clinical_review"]["status"] == "unresolved"
    assert row["clinical_review"].get("resolution_source") != "deterministic_mechanical_absence"
    assert graph.route_after_submitted_revision_review(reviewed) == "node_prepare_quality_repair"


def test_legacy_withdrawal_reconciliation_can_supersede_old_deterministic_receipt():
    import core.v9_orchestrator_graph as graph
    current = {**state(), "run_contract_context": {"pharmacy_review_v1": True}}
    current["sa_outputs"][0]["output"].update(
        oncology_citations=[],
        local_rejected_alternatives=[
            "repair-0 withdrawn because the cited passage did not support the prior wording; "
            "remaining limitation: reassess only if direct evidence becomes available",
        ])
    current["sa_outputs"][0]["binding_findings"] = []
    key = f"{OWNER}:binding_repair-0"
    current["sa_revision_tasks"] = {key: {
        **task("binding_repair-0"),
        "closure_policy": "mechanical_absence", "baseline_revision": 2,
        "acceptance_checks": [{"kind": "bound_claims", "claim_ids": ["repair-0"]}],
    }}
    first = review_submitted_revisions(
        current, auditor_config={"model": Auditor([
            raw_response(resolutions(submitted_tasks(current)))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    first_audit = submitted_review_audit_update({}, first)
    assert first_audit["sa_revision_tasks"][key]["status"] == "resolved"

    legacy = {**current, "sa_revision_tasks": {
        key_: dict(row) for key_, row in first_audit["sa_revision_tasks"].items()},
              "audit_result": first_audit}
    legacy["sa_revision_tasks"][key].pop("withdrawn_claim_ids")
    second = review_submitted_revisions(
        legacy, auditor_config={"model": Auditor([
            raw_response(resolutions([legacy["sa_revision_tasks"][key]], status="unresolved"))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    second_audit = submitted_review_audit_update(first_audit, second)
    reviewed = {**legacy, "sa_revision_tasks": second_audit["sa_revision_tasks"],
                "audit_result": second_audit}
    row = reviewed["sa_revision_tasks"][key]
    assert second["status"] == "complete"
    assert second_audit["submitted_revision_review"]["status"] == "complete"
    assert row["status"] == "unresolved"
    assert "legacy_withdrawal_reconciliation" not in row
    retained = second_audit["submitted_revision_review"]["revision_resolutions"][0]
    assert retained["status"] == "unresolved"
    assert retained["superseded_review"]["status"] == "resolved"
    assert graph.route_after_submitted_revision_review(reviewed) == "node_prepare_quality_repair"


def test_missing_binding_observation_is_not_explicit_absence():
    current = state()
    current["sa_outputs"][0].pop("binding_findings", None)
    key = f"{OWNER}:binding_repair-0"
    current["sa_revision_tasks"] = {key: {
        **task("binding_repair-0"), "closure_policy": "mechanical_absence",
        "acceptance_checks": [{"kind": "bound_claims", "claim_ids": ["repair-0"]}],
    }}
    review = review_submitted_revisions(
        current, auditor_config={"model": Auditor([
            raw_response(resolutions(submitted_tasks(current), status="unresolved"))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    row = review["sa_revision_tasks"][key]
    assert review["status"] == "complete"
    assert row["status"] == "unresolved"
    assert row["current_workflow_finding_present"] is True
    assert row["clinical_review"].get("resolution_source") != "deterministic_mechanical_absence"


def test_fresh_binding_reopens_old_resolved_task_during_mixed_review():
    import core.v9_orchestrator_graph as graph
    current = {**state(), "run_contract_context": {"pharmacy_review_v1": True}}
    current["sa_outputs"][0]["binding_findings"] = [
        {"claim_id": "old", "reason": "unbound", "recovery": "Bind the executed receipt"}]
    old_key = f"{OWNER}:binding_old"
    identity = {"owner": OWNER, "finding_id": "binding_old",
                "checked_output_id": "output-2", "checked_revision": 2}
    current["sa_revision_tasks"][old_key] = {
        **identity, "status": "resolved", "target_field": "old",
        "required_action": "Bind old", "description": "Old binding", "acceptance_checks": [],
        "closure_policy": "mechanical_absence", "current_workflow_finding_present": False,
        "clinical_review": {**identity, "status": "resolved", "rationale": "Previously clear"},
    }
    review = review_submitted_revisions(
        current, auditor_config={"model": Auditor([
            raw_response(resolutions(submitted_tasks(current)))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    audit = submitted_review_audit_update({}, review)
    reviewed = {**current, "sa_revision_tasks": audit["sa_revision_tasks"],
                "audit_result": audit}
    old = reviewed["sa_revision_tasks"][old_key]
    assert review["status"] == "complete"
    assert old["status"] == "unresolved"
    assert old["current_workflow_finding_present"] is True
    assert not submitted_review_is_current(reviewed)
    assert graph.route_after_submitted_revision_review(reviewed) == "node_prepare_quality_repair"


def test_reopened_old_binding_survives_not_required_review_reduction():
    import core.v9_orchestrator_graph as graph
    current = state(statuses=())
    current["run_contract_context"] = {"pharmacy_review_v1": True}
    current["sa_outputs"][0]["binding_findings"] = [
        {"claim_id": "old", "reason": "unbound", "recovery": "Bind the executed receipt"}]
    key = f"{OWNER}:binding_old"
    identity = {"owner": OWNER, "finding_id": "binding_old",
                "checked_output_id": "output-2", "checked_revision": 2}
    current["sa_revision_tasks"] = {key: {
        **identity, "status": "resolved", "target_field": "old",
        "required_action": "Bind old", "description": "Old binding", "acceptance_checks": [],
        "closure_policy": "mechanical_absence",
        "clinical_review": {**identity, "status": "resolved", "rationale": "Previously clear"},
    }}
    review = review_submitted_revisions(
        current, auditor_config={"model": Auditor([])},
        invoke=lambda call, messages, **kwargs: call(messages))
    audit = submitted_review_audit_update({}, review)
    reviewed = {**current, "sa_revision_tasks": audit["sa_revision_tasks"], "audit_result": audit}
    assert review["status"] == "not_required"
    assert reviewed["sa_revision_tasks"][key]["status"] == "unresolved"
    assert graph.route_after_submitted_revision_review(reviewed) == "node_prepare_quality_repair"


def test_submitted_review_and_pharmacy_share_handoff_context_without_regeneration(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from core.evidence_policy import current_context

    owner = "oncology-pharmacy-specialist"
    key = owner + ":identity"
    run_context = validate_context({
        "pharmacy_review_v1": True, "evidence_handoff_version": "1.0.0",
        "receipt_run_id": "shared-context-test",
    })
    current = {
        "patient_input": "synthetic", "evidence_receipts": [],
        "run_contract_context": run_context,
        "sa_revision_requests": [{
            "agent": owner, "finding_id": "identity", "reason": "Stale pre-review request",
            "instruction": "Reconcile identity", "target_field": "evidence_obligations.e",
        }],
        "workflow_validation": {"findings": []},
        "sa_outputs": [{"agent": owner, "output_id": "ph/2", "source_revision": 2,
                        "status": "success", "extraction_method": "structured_response",
                        "output": pharmacy_output()}],
        "sa_revision_tasks": {key: {
            "owner": owner, "finding_id": "identity", "status": "awaiting_clinical_review",
            "required_action": "Reconcile identity", "description": "Identity defect",
            "acceptance_checks": [], "checked_revision": 2, "checked_output_id": "ph/2",
            "attempts": 1, "closure_policy": "mechanical_absence"}},
    }
    contexts = []

    def clear_review(*args):
        contexts.append(dict(current_context()))
        return {"status": "clear", "findings": []}

    monkeypatch.setattr(
        "skills_sa.oncology_pharmacy_sa.scripts.review_contract.validate_review", clear_review)
    monkeypatch.setattr(graph, "validate_review", clear_review)
    monkeypatch.setattr(graph, "current_review", lambda *args: {"status": "valid"})
    monkeypatch.setattr(graph, "pharmacy_source_context", lambda *args, **kwargs: {
        "source_context_sha256": "source-hash", "source_option_ids": []})
    monkeypatch.setattr(graph, "call_specialist", lambda *args, **kwargs: (
        (_ for _ in ()).throw(AssertionError("a clear handoff-only review cannot buy another SA generation"))))

    review = review_submitted_revisions(
        current, auditor_config={"model": Auditor([raw_response(resolutions(submitted_tasks(current)))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    reviewed_state = {
        **current, "sa_revision_tasks": review["sa_revision_tasks"],
        "workflow_validation": review["workflow_validation"],
        "audit_result": submitted_review_audit_update({}, review),
    }
    result = graph.node_pharmacy_review(reviewed_state)

    assert review["status"] == "complete"
    assert result["sa_revision_requests"] == []
    assert len(contexts) == 2
    assert all(context.get("evidence_handoff_version") == "1.0.0" for context in contexts)
    assert all(context.get("receipt_run_id") == "shared-context-test" for context in contexts)


def test_malformed_output_history_does_not_crash_submitted_review():
    current = state()
    current["sa_outputs"] = [None, *current["sa_outputs"]]
    auditor = Auditor([raw_response(resolutions(submitted_tasks(current)))])
    review = review_submitted_revisions(
        current, auditor_config={"model": auditor},
        invoke=lambda call, messages, **kwargs: call(messages),
    )
    assert review["status"] == "complete"
    assert len(auditor.calls) == 1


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


def test_repeated_review_of_reduced_complete_ledger_is_idempotent():
    import core.v9_orchestrator_graph as graph
    current = {**state(), "run_contract_context": {"pharmacy_review_v1": True}}
    first = review_submitted_revisions(current, auditor_config={
        "model": Auditor([raw_response(resolutions(submitted_tasks(current)))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    first_audit = submitted_review_audit_update({}, first)
    reduced = {
        **current,
        "sa_revision_tasks": first_audit["sa_revision_tasks"],
        "audit_result": first_audit,
    }
    second = review_submitted_revisions(reduced, auditor_config={"model": Auditor([])},
                                        invoke=lambda call, messages, **kwargs: call(messages))
    assert second["status"] == "not_required"
    second_audit = submitted_review_audit_update(first_audit, second)
    replayed = {
        **reduced,
        "sa_revision_tasks": second_audit["sa_revision_tasks"],
        "audit_result": second_audit,
    }
    assert second_audit["submitted_revision_review"]["status"] == "complete"
    assert submitted_review_is_current(replayed)
    assert graph.route_after_submitted_revision_review(replayed) == "node_pharmacy_review"

    without_history = submitted_review_audit_update({}, second)
    orphan = {**reduced, "sa_revision_tasks": without_history["sa_revision_tasks"],
              "audit_result": without_history}
    assert without_history["submitted_revision_review"]["status"] == "not_required"
    assert not submitted_review_is_current(orphan)
    assert graph.route_after_submitted_revision_review(orphan) == graph.END


def test_resolved_mechanical_task_with_current_finding_is_not_current():
    current = state()
    review = review_submitted_revisions(current, auditor_config={
        "model": Auditor([raw_response(resolutions(submitted_tasks(current)))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    audit = submitted_review_audit_update({}, review)
    ledger = audit["sa_revision_tasks"]
    key = next(iter(ledger))
    ledger[key].update(closure_policy="mechanical_absence",
                       current_workflow_finding_present=True)
    assert not submitted_review_is_current({
        **current, "sa_revision_tasks": ledger, "audit_result": audit,
    })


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
    reviewed_state = {
        **current, "sa_revision_tasks": review["sa_revision_tasks"],
        "audit_result": {"submitted_revision_review": review},
    }
    # A reviewed-but-unresolved task still holds the one reserved feedback
    # pass: the reviewer's rationale now reaches the SA and is actionable.
    assert graph.route_after_submitted_revision_review(reviewed_state) == "node_prepare_quality_repair"
    # Once the reserved pass is also spent, arbitration is the bounded stop.
    exhausted = {**reviewed_state,
                 "sa_revision_count": graph.SA_REVISION_BUDGET + graph.SA_REVIEWED_REVISION_BUDGET}
    assert graph.route_after_submitted_revision_review(exhausted) == "node_orchestrator_failure_arbitration"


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


def test_mechanically_unresolved_task_without_review_still_gets_repair_budget():
    """A task that failed only machine checks has no reviewer verdict; its
    named mechanical failures are still actionable repair feedback, so it
    must not silently end the run with revision budget unspent."""
    import core.v9_orchestrator_graph as graph
    current = {**state(("unresolved",)), "sa_revision_count": 0,
               "run_contract_context": {"pharmacy_review_v1": True,
                                        "evidence_handoff_version": "1.0.0"}}
    # No awaiting_clinical_review task exists: the review is not required.
    assert not submitted_tasks(current)
    not_required = {"status": "not_required", "sa_revision_tasks": current["sa_revision_tasks"]}
    routed = graph.route_after_submitted_revision_review({
        **current, "audit_result": {"submitted_revision_review": not_required},
    })
    assert routed == "node_prepare_quality_repair"
    requests = graph.node_prepare_quality_repair({
        **current, "audit_result": {"submitted_revision_review": not_required},
    })["sa_revision_requests"]
    assert [(row["agent"], row["finding_id"]) for row in requests] == [(OWNER, "repair-0")]
    # The bounded stop still applies once every pass, reserved included, is spent.
    exhausted = {**current, "sa_revision_count": graph.SA_REVISION_BUDGET
                 + graph.SA_REVIEWED_REVISION_BUDGET,
                 "audit_result": {"submitted_revision_review": not_required}}
    assert graph.route_after_submitted_revision_review(exhausted) == \
        "node_orchestrator_failure_arbitration"
    # No open actionable requests at all: the run ends without paid repairs.
    empty = {**current, "sa_revision_tasks": {},
             "audit_result": {"submitted_revision_review": not_required}}
    assert graph.route_after_submitted_revision_review(empty) == graph.END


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


def _single_task_batch_limit(source_state):
    from core.audit_identity import (
        REVIEW_IDENTITY_REPAIR_SUFFIX, revision_review_input, revision_review_prompt,
    )
    return max(len(revision_review_prompt(revision_review_input(
        source_state['sa_outputs'], [row])[0]))
        for row in submitted_tasks(source_state)) + len(REVIEW_IDENTITY_REPAIR_SUFFIX) + 1


def test_failed_review_cannot_continue_to_preflight_or_close_any_submission(monkeypatch):
    import core.v9_orchestrator_graph as graph
    current = state(("awaiting_clinical_review", "awaiting_clinical_review", "awaiting_clinical_review"))
    monkeypatch.setattr("core.audit_identity.MAX_SUBMITTED_REVIEW_BATCH_CHARS",
                        _single_task_batch_limit(current))
    auditor = Auditor([raw_response([]), raw_response([]), raw_response([]), raw_response([]),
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


def test_deterministic_mechanical_closure_supersedes_but_preserves_old_model_verdict():
    from core.revision_review import merge_submission_reviews
    identity = _reviewed_submission_identities(submitted_tasks(state()))[0]
    previous = {
        "status": "complete", "errors": [],
        "reviewed_submission_identities": [identity],
        "revision_resolutions": [{**identity, "status": "unresolved",
                                  "rationale": "Old mechanical observation still failed"}],
    }
    current = {
        "status": "complete", "errors": [], "audit_request_receipts": [],
        "reviewed_submission_identities": [identity],
        "revision_resolutions": [{
            **identity, "status": "resolved", "rationale": "Current finding is absent",
            "resolution_source": "deterministic_mechanical_absence",
            "model_review": {**identity, "status": "unresolved", "rationale": "Contrary model verdict"},
        }],
    }
    merged = merge_submission_reviews({"submitted_revision_review": previous}, current)
    assert merged["status"] == "complete"
    row = merged["revision_resolutions"][0]
    assert row["status"] == "resolved"
    assert row["superseded_review"]["status"] == "unresolved"
    assert row["superseded_review"]["rationale"] == "Old mechanical observation still failed"


def test_conflicting_verdict_does_not_mutate_task_ledger():
    current = state()
    identity = submitted_tasks(current)[0]
    first = review_submitted_revisions(current, auditor_config={
        "model": Auditor([raw_response(resolutions(submitted_tasks(current), status="unresolved"))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    audit = submitted_review_audit_update({}, first)
    current["sa_revision_tasks"] = {f"{OWNER}:repair-0": {
        **identity, "status": "awaiting_clinical_review",
    }}
    second = review_submitted_revisions(current, auditor_config={
        "model": Auditor([raw_response(resolutions(submitted_tasks(current), status="resolved"))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    assert second["sa_revision_tasks"][f"{OWNER}:repair-0"]["status"] == "resolved"
    updated = submitted_review_audit_update(audit, second)
    assert updated["submitted_revision_review"]["status"] == "incomplete"
    assert any("conflicts" in error for error in updated["submitted_revision_review"]["errors"])
    row = updated["sa_revision_tasks"][f"{OWNER}:repair-0"]
    assert row["status"] == "awaiting_clinical_review"
    assert "clinical_review" not in row


def test_complete_empty_cannot_inherit_closure_but_identical_retry_is_idempotent():
    import core.v9_orchestrator_graph as graph
    current = state()
    first = review_submitted_revisions(current, auditor_config={
        "model": Auditor([raw_response(resolutions(submitted_tasks(current)))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    audit = submitted_review_audit_update({}, first)
    resolved_ledger = first["sa_revision_tasks"]
    replay = {"status": "complete", "reviewed_submission_identities": [],
              "revision_resolutions": [], "expected_task_identities": [], "errors": []}
    updated = submitted_review_audit_update(audit, replay)
    review = updated["submitted_revision_review"]
    assert review["status"] == "incomplete"
    assert review["revision_resolutions"] == first["revision_resolutions"]
    current.update(sa_revision_tasks=resolved_ledger, audit_result=updated)
    assert not submitted_review_is_current(current)
    assert graph.route_after_submitted_revision_review(current) == graph.END

    identical = {"status": "complete",
                 "reviewed_submission_identities": first["reviewed_submission_identities"],
                 "revision_resolutions": first["revision_resolutions"],
                 "expected_task_identities": first["expected_task_identities"], "errors": []}
    updated = submitted_review_audit_update(audit, identical)
    review = updated["submitted_revision_review"]
    assert review["status"] == "complete"
    assert len(review["revision_resolutions"]) == 1
    current["audit_result"] = updated
    assert submitted_review_is_current(current)
    assert graph.route_after_submitted_revision_review(current) == "node_pharmacy_review"


def _node_with_auditor(monkeypatch, responses, *, transport=False):
    import core.v9_orchestrator_graph as graph
    auditor = Auditor(responses)
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {"model": auditor})
    monkeypatch.setattr(graph, "_invoke_llm_with_retry",
                        lambda call, messages, **kwargs: call(messages))
    monkeypatch.setattr(graph, "_HOLISTIC_TRANSPORT_EXCEPTIONS", (RuntimeError,))
    monkeypatch.setattr(graph, "_is_retryable_llm_error",
                        lambda exc: transport and isinstance(exc, RuntimeError))
    return graph, auditor


def _partial_batches(current, monkeypatch):
    monkeypatch.setattr("core.audit_identity.MAX_SUBMITTED_REVIEW_BATCH_CHARS",
                        _single_task_batch_limit(current))


def test_partial_review_transport_recovers_without_clinical_revision_budget(monkeypatch):
    """A succeeds, B fails; an unchanged A retry plus B/C success closes once."""
    import core.v9_orchestrator_graph as graph
    current = {**state(("awaiting_clinical_review",) * 3), "sa_revision_count": 1}
    _partial_batches(current, monkeypatch)
    rows = submitted_tasks(current)
    graph, auditor = _node_with_auditor(monkeypatch, [
        raw_response(resolutions(rows[:1])), RuntimeError("connection reset"),
        RuntimeError("connection reset"), RuntimeError("connection reset"),
        RuntimeError("connection reset"),
    ], transport=True)
    first_out = graph.node_submitted_revision_review(current)
    assert first_out["submitted_revision_review_retry_count"] == 1
    assert first_out["submitted_revision_review_recovery"]["status"] == "retry_scheduled"
    assert "sa_revision_count" not in first_out
    first_state = {**current, **first_out}
    assert graph.route_after_submitted_revision_review(first_state) == \
        "node_submitted_revision_review"
    assert all(row["status"] == "awaiting_clinical_review"
               for row in first_state["sa_revision_tasks"].values())

    graph, resumed_auditor = _node_with_auditor(monkeypatch, [
        raw_response(resolutions(rows[:1])), raw_response(resolutions(rows[1:2])),
        raw_response(resolutions(rows[2:3])),
    ], transport=True)
    second_out = graph.node_submitted_revision_review(first_state)
    resumed = {**first_state, **second_out}
    review = resumed["audit_result"]["submitted_revision_review"]
    assert review["status"] == "complete"
    assert len(review["revision_resolutions"]) == 3
    assert all(row["status"] == "resolved" for row in resumed["sa_revision_tasks"].values())
    assert resumed["sa_revision_count"] == 1
    assert resumed["submitted_revision_review_retry_count"] == 1
    assert graph.route_after_submitted_revision_review(resumed) == "node_pharmacy_review"
    assert len(auditor.calls) == 3  # A succeeds; B fails transport; C is still attempted.
    assert len(resumed_auditor.calls) == 3
    # Model the actual LangGraph merge_dict_state channel join, rather than
    # merely replacing the dict with the last node return value.
    from core.v9_state import merge_dict_state
    reduced = merge_dict_state(current["sa_revision_tasks"], second_out["sa_revision_tasks"])
    assert all(row["status"] == "resolved" for row in reduced.values())
    assert graph.route_after_submitted_revision_review({
        **resumed, "sa_revision_tasks": reduced}) == "node_pharmacy_review"
    receipt_ids = [row["batch_id"] for row in
                   resumed["audit_result"]["submitted_revision_request_receipts"]]
    assert len(receipt_ids) == len(set(receipt_ids)) == 6


def test_partial_review_conflicting_retry_verdict_fails_closed(monkeypatch):
    current = state(("awaiting_clinical_review",) * 3)
    _partial_batches(current, monkeypatch)
    rows = submitted_tasks(current)
    graph, _ = _node_with_auditor(monkeypatch, [
        raw_response(resolutions(rows[:1])), RuntimeError("connection reset"),
        RuntimeError("connection reset"), RuntimeError("connection reset"),
        RuntimeError("connection reset"),
    ], transport=True)
    first_out = graph.node_submitted_revision_review(current)
    first_state = {**current, **first_out}
    graph, _ = _node_with_auditor(monkeypatch, [
        raw_response(resolutions(rows[:1], status="unresolved")),
        raw_response(resolutions(rows[1:])),  # Invalid C identity: no C verdict is fabricated.
    ], transport=True)
    second_out = graph.node_submitted_revision_review(first_state)
    resumed = {**first_state, **second_out}
    review = resumed["audit_result"]["submitted_revision_review"]
    assert review["status"] == "incomplete"
    assert any("conflicts with an already adjudicated exact generation" in error
               for error in review["errors"])
    assert [row["status"] for row in review["revision_resolutions"]] == ["resolved"]
    # Conflicting new verdicts never enter the returned task delta; the graph
    # reducer must retain every still-awaited submission and stop at END.
    assert all(row["status"] == "awaiting_clinical_review"
               for row in resumed["sa_revision_tasks"].values())
    assert graph.route_after_submitted_revision_review(resumed) == graph.END
    from core.run_artifacts import terminal_execution_reasons
    assert "submitted_revision_clinical_review_incomplete" in terminal_execution_reasons(resumed)


def test_transport_recovery_never_drops_an_uncovered_submission(monkeypatch):
    current = state(("awaiting_clinical_review",) * 3)
    _partial_batches(current, monkeypatch)
    rows = submitted_tasks(current)
    graph, _ = _node_with_auditor(monkeypatch, [
        RuntimeError("connection reset"),
        raw_response(resolutions(rows[1:])),  # Empty A: repair also fails.
        raw_response(resolutions(rows[2:3])),
    ], transport=True)
    out = graph.node_submitted_revision_review(current)
    review = out["audit_result"]["submitted_revision_review"]
    assert review["status"] == "incomplete"
    # A has transport coverage, B has only a contract failure, and C succeeded.
    # Resuming only A could otherwise inherit "complete" while B was unreviewed.
    assert out["submitted_revision_review_retry_count"] == 0
    assert out["submitted_revision_review_recovery"]["action"] == "stop"
    assert graph.route_after_submitted_revision_review({**current, **out}) == graph.END


def test_receipt_history_and_retry_counter_stay_fail_closed(monkeypatch):
    current = state(("awaiting_clinical_review",) * 2)
    _partial_batches(current, monkeypatch)
    rows = submitted_tasks(current)
    graph, _ = _node_with_auditor(monkeypatch, [
        raw_response(resolutions(rows[:1])), RuntimeError("connection reset"),
    ], transport=True)
    out = graph.node_submitted_revision_review(current)
    audit = out["audit_result"]
    # Tampered receipt history cannot turn an unrelated stopped state into a
    # fresh clinical-review attempt with new batch identifiers.
    audit["submitted_revision_review"]["audit_request_receipts"][0]["status"] = "incomplete"
    audit["submitted_revision_review"]["audit_request_receipts"][0]["retryable_transport_failure"] = True
    stopped = graph.node_submitted_revision_review({**current, "audit_result": audit})
    assert stopped["submitted_revision_review_retry_count"] == 0
    assert stopped["submitted_revision_review_recovery"]["action"] == "stop"
    assert graph.route_after_submitted_revision_review({**current, **stopped}) == graph.END


def test_second_transport_failure_cannot_loop_review_or_spend_sa_budget(monkeypatch):
    current = {**state(), "sa_revision_count": 1}
    graph, _ = _node_with_auditor(monkeypatch, [RuntimeError("connection reset")], transport=True)
    first = graph.node_submitted_revision_review(current)
    graph, _ = _node_with_auditor(monkeypatch, [RuntimeError("connection reset")], transport=True)
    second = graph.node_submitted_revision_review({**current, **first})
    assert second["submitted_revision_review_retry_count"] == 1
    assert second["submitted_revision_review_recovery"]["status"] == "exhausted"
    assert "sa_revision_count" not in second
    assert graph.route_after_submitted_revision_review({**current, **second}) == graph.END


def test_nontransport_incomplete_review_does_not_consume_retry_or_revision(monkeypatch):
    current = {**state(), "sa_revision_count": 1}
    graph, auditor = _node_with_auditor(monkeypatch, [ValueError("model wrote 429")] * 2)
    result = graph.node_submitted_revision_review(current)
    assert len(auditor.calls) == 2  # Initial response plus bounded identity repair.
    assert result["submitted_revision_review_retry_count"] == 0
    recovery = result["submitted_revision_review_recovery"]
    assert {key: value for key, value in recovery.items() if key != "submission_identities"} == {
        "action": "stop", "attempt": 0, "budget": 1, "status": "not_required"}
    assert recovery["submission_identities"] == []
    assert "sa_revision_count" not in result
    assert graph.route_after_submitted_revision_review({**current, **result}) == graph.END


def test_compound_report_target_does_not_erase_submitted_clinical_fields():
    from core.audit_identity import _task_source_projection
    current = state()
    output = {
        "reasoning": "private derivation " * 1000,
        "treatment_line": 2,
        "treatment_line_summary": "Synthetic adjuvant therapy does not count as a metastatic line.",
        "systemic_assessment": {
            "decision_context": {"performance_status": {"statement": "No recorded KPS or ECOG."}},
            "treatment_history": [{"end_date_basis": "last_recorded_administration",
                                   "change_reason": "The record does not establish permanent discontinuation."}],
            "evidence_alignment": [{"claim_id": "repair-0", "evidence_ids": ["repair-0"]}],
        },
        "oncology_citations": [{
            "claim_id": "repair-0", "claim": "Synthetic source claim", "citation": "Synthetic source",
            "evidence_handle": "read-0", "evidence_level": "N/A",
            "source_core_summary": "full source passage " * 1000,
            "source_provenance": {"text": "full replay payload", "path": "private/path"},
            "tool_args": {"full": "replay arguments"},
        }],
    }
    task = {**submitted_tasks(current)[0],
            "target_field": "systemic_therapy_recommendation — synthetic report location",
            "acceptance_checks": [{"kind": "nonempty_field", "path": "systemic_assessment.decision_context"}]}
    projected = _task_source_projection(output, task)
    assert projected["treatment_line"] == 2
    assert projected["systemic_assessment"]["decision_context"]["performance_status"]["statement"] == "No recorded KPS or ECOG."
    assert projected["systemic_assessment"]["treatment_history"][0]["end_date_basis"] == "last_recorded_administration"
    assert projected["oncology_citations"][0]["evidence_handle"] == "read-0"
    serialized = json.dumps(projected, ensure_ascii=False)
    for forbidden in ("private derivation", "full source passage", "full replay payload", "replay arguments"):
        assert forbidden not in serialized
    assert len(serialized) < 10_000


def test_radiation_report_label_never_projects_a_real_revision_to_empty_object():
    from core.audit_identity import _task_source_projection
    projected = _task_source_projection({
        "reasoning": "not review input",
        "radionecrosis_risk_score": 0.0,
        "recommended_regimens": [{"modality": "fSRT", "fractions": 5, "intent": "current"}],
        "radiation_citations": [{"claim_id": "rad-1", "claim": "Synthetic irradiation plan",
                                  "citation": "Synthetic source", "evidence_handle": "read-rad"}],
    }, {**task(), "owner": "radiation-oncology-specialist", "target_field": "radiation_plan"})
    assert projected["radionecrosis_risk_score"] == 0.0
    assert projected["recommended_regimens"][0]["modality"] == "fSRT"
    assert projected["radiation_citations"][0]["claim_id"] == "rad-1"


def test_radionecrosis_null_survives_projection_for_contract_convention():
    """The null ("not computed") state must stay visible to the clinical reviewer.

    The schema now permits radionecrosis_risk_score=None as the explicit no-score
    state, and the revision-review prompt convention resolves removal-type repairs
    on that null. If a projection later drops None values, the convention becomes
    unverifiable and the Case21 HA-002 deadlock returns.
    """
    from core.audit_identity import _task_source_projection
    import json as _json
    projected = _task_source_projection({
        "reasoning": "qualitative wording here must NOT be the only carrier",
        "radionecrosis_risk_score": None,
        "local_rejected_alternatives": [
            "再程放疗风险：既往照射、功能区位置、累积剂量不详使风险高于初程（无模型，定性表述）"],
        "radiation_citations": [{"claim_id": "rad-1", "claim": "Synthetic irradiation plan",
                                  "citation": "Synthetic source", "evidence_handle": "read-rad"}],
    }, {**task(), "owner": "radiation-oncology-specialist", "target_field": "radiation_plan"})
    serialized = _json.dumps(projected, ensure_ascii=False)
    assert '"radionecrosis_risk_score": null' in serialized
    assert "再程放疗风险" in serialized


def test_revision_review_system_prompt_states_null_contract_convention():
    """Pin the contract-convention wording so it cannot be deleted silently."""
    from core.audit_identity import revision_review_system_prompt
    prompt = revision_review_system_prompt()
    assert "Contract conventions" in prompt
    assert "removal-type repairs" in prompt
    assert "literal numeric zero is NOT" in prompt


def test_bound_claim_review_stays_narrow_and_cannot_fallback_to_unrelated_claim():
    from core.audit_identity import _task_source_projection
    current = state()
    bound = {**submitted_tasks(current)[0], "target_field": "po_e05",
             "acceptance_checks": [{"kind": "bound_claims", "path": "", "claim_ids": ["po_e05"]}]}
    output = {
        "systemic_assessment": {"decision_gaps": [{"gap_id": "unrelated"}]},
        "oncology_citations": [
            {"claim_id": "po_e05", "claim": "Bound claim", "evidence_handle": "read-exact"},
            {"claim_id": "po_e99", "claim": "Unrelated claim", "evidence_handle": "read-other"},
        ],
    }
    projected = _task_source_projection(output, bound)
    assert projected == {"oncology_citations": [{
        "claim_id": "po_e05", "claim": "Bound claim", "evidence_handle": "read-exact",
    }]}
    noisy = {
        "po_e05": {**output["oncology_citations"][0],
                   "source_core_summary": "source passage " * 100,
                   "source_provenance": {"text": "replay payload", "tool_args_json": "private replay"}},
        "po_e99": output["oncology_citations"][1],
    }
    projected = _task_source_projection({"oncology_citations": list(noisy.values())}, bound)
    assert projected["oncology_citations"][0]["source_core_summary"] == "source passage " * 100
    assert "source_provenance" not in projected["oncology_citations"][0]
    assert _task_source_projection({"oncology_citations": output["oncology_citations"][1:]}, bound) == {}
    for unrelated in (
        {"claim_id": "unrelated", "tool_args": {"target": "po_e05"},
             "evidence_handle": "read-other"},
        {"claim_id": "unrelated", "source_provenance": {"po_e05": "anything"},
         "evidence_handle": "read-other"},
    ):
        assert _task_source_projection({"oncology_citations": [unrelated]}, bound) == {}
    empty_target = {**bound, "target_field": " — report label", "acceptance_checks": [
        {"kind": "bound_claims", "path": "", "claim_ids": ["po_e05"]}]}
    projected = _task_source_projection({"oncology_citations": [
        {"claim": "", "citation": None}, noisy["po_e05"]]}, empty_target)
    assert [claim["claim_id"] for claim in projected["oncology_citations"]] == ["po_e05"]


def test_blocked_review_retains_attempts_and_binding_projection_is_bounded(monkeypatch):
    from core.audit_identity import _task_source_projection, revision_review_input
    current = state()
    bound = {**submitted_tasks(current)[0], "target_field": "repair-0",
             "acceptance_checks": [{"kind": "bound_claims", "claim_ids": ["repair-0"]}]}
    monkeypatch.setattr("core.revision_context.MAX_SUBMITTED_REVIEW_OUTPUT_CHARS", 100)
    with pytest.raises(ValueError, match="bound-claim observation exceeds"):
        _task_source_projection(current["sa_outputs"][0]["output"], bound)
    monkeypatch.setattr("core.revision_context.MAX_SUBMITTED_REVIEW_OUTPUT_CHARS", 80_000)
    projected = revision_review_input(current["sa_outputs"], [bound])[0]['tasks'][0]
    assert projected["attempts"] == 1
    current["sa_revision_tasks"] = {f"{OWNER}:repair-0": bound}
    review = review_submitted_revisions(current, auditor_config={
        "model": Auditor([raw_response(resolutions([bound], status="blocked"))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    assert review["status"] == "complete"
    assert review["sa_revision_tasks"][f"{OWNER}:repair-0"]["status"] == "blocked"


def test_submitted_review_does_not_truncate_clinical_text_or_evidence_identity(monkeypatch):
    from core.revision_context import (
        MAX_SUBMITTED_OBSERVATION_CHARS, MAX_SUBMITTED_REVIEW_OUTPUT_CHARS,
        submitted_clinical_observation,
    )
    with pytest.raises(ValueError, match="cannot be clinically reviewed losslessly"):
        submitted_clinical_observation({
            "treatment_line_summary": "x" * (MAX_SUBMITTED_OBSERVATION_CHARS + 1),
        })
    with pytest.raises(ValueError, match="evidence handles cannot be truncated"):
        submitted_clinical_observation({"oncology_citations": [{
            "claim_id": "exact", "evidence_handle": "h" * (MAX_SUBMITTED_OBSERVATION_CHARS + 1),
        }]})
    surgical = submitted_clinical_observation({"surgical_rationale": [{
        "claim_id": "sx", "claim": "Synthetic option", "source_core_summary": "long source",
        "tool_args": {"private": "replay"},
    }]})
    assert surgical == {"surgical_rationale": [{"claim_id": "sx", "claim": "Synthetic option"}]}
    monkeypatch.setattr("core.revision_context.MAX_SUBMITTED_REVIEW_OUTPUT_CHARS", 100)
    with pytest.raises(ValueError, match="instead of silently dropping evidence"):
        submitted_clinical_observation({"treatment_line_summary": "x" * 101})


def test_every_registered_source_schema_field_is_projected_or_explicitly_excluded():
    from core.revision_context import (
        _EXCLUDED_OBSERVATION_FIELDS, _OBSERVATION_FIELDS, _SOURCE_OUTPUT_SCHEMAS,
    )
    assert _EXCLUDED_OBSERVATION_FIELDS == {
        "reasoning", "payload_version", "contract_id", "contract_version",
    }
    for schema in _SOURCE_OUTPUT_SCHEMAS:
        assert set(schema.model_fields) <= _OBSERVATION_FIELDS | _EXCLUDED_OBSERVATION_FIELDS
    assert "cns_penetrance_level" in _OBSERVATION_FIELDS
    assert "cns_exposure_assessment" in _OBSERVATION_FIELDS


def test_review_projection_size_failure_is_incomplete_and_cannot_close_or_route_to_pharmacy(monkeypatch):
    import core.v9_orchestrator_graph as graph
    monkeypatch.setattr("core.revision_context.MAX_SUBMITTED_REVIEW_OUTPUT_CHARS", 100)
    current = state()
    auditor = Auditor([])
    review = review_submitted_revisions(current, auditor_config={"model": auditor},
                                        invoke=lambda call, messages, **kwargs: call(messages))
    assert review["status"] == "incomplete"
    assert not auditor.calls
    assert "Submitted revision projection failed" in review["errors"][0]
    assert current["sa_revision_tasks"][f"{OWNER}:repair-0"]["status"] == "awaiting_clinical_review"
    assert graph.route_after_submitted_revision_review({
        **current, "audit_result": {"submitted_revision_review": review},
    }) == graph.END


def test_size_aware_batches_preserve_actual_ordered_tasks_and_successful_history(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from core.audit_identity import revision_review_input
    from core.revision_review import submitted_review_audit_update

    current = state(("awaiting_clinical_review", "awaiting_clinical_review", "awaiting_clinical_review"))
    current["sa_revision_tasks"]["radiation-oncology-specialist:repair-2"] = {
        **task("repair-2"), "owner": "radiation-oncology-specialist",
    }
    current["sa_outputs"].append({
        **current["sa_outputs"][0], "agent": "radiation-oncology-specialist",
        "output": {
            "reasoning": "Synthetic radiation review", "is_radioresistant_histology": False,
            "radiation_modality": "none", "dose_fractionation": "No regimen in synthetic test",
            "radionecrosis_risk_score": 0.0, "local_rejected_alternatives": [],
            "recommended_regimens": [],
        },
    })
    rows = list(current["sa_revision_tasks"].values())
    batches = revision_review_input(current["sa_outputs"], rows)
    assert [(task["owner"], task["finding_id"]) for batch in batches for task in batch['tasks']] == [
        (task["owner"], task["finding_id"]) for task in rows]
    assert batches[0]['tasks'][0]["owner"] == OWNER
    assert batches[-1]['tasks'][-1]["owner"] == "radiation-oncology-specialist"
    radiation_identity = tuple(batches[-1]['tasks'][-1][key] for key in
                               ("owner", "checked_output_id", "checked_revision"))
    assert batches[-1]['submitted_outputs'][(*radiation_identity, 'full_clinical')]["radionecrosis_risk_score"] == 0.0

    monkeypatch.setattr("core.audit_identity.MAX_SUBMITTED_REVIEW_BATCH_CHARS",
                        _single_task_batch_limit(current))
    auditor = Auditor([
        raw_response([]),  # first batch malformed; second is not attempted in this probe
    ])
    result = review_submitted_revisions(
        current, auditor_config={"model": auditor},
        invoke=lambda call, messages, **kwargs: call(messages))
    assert result["status"] == "incomplete"
    assert graph.route_after_submitted_revision_review({
        **current, "audit_result": {"submitted_revision_review": result},
    }) == graph.END


def test_successful_later_batch_retains_history_without_partial_ledger_closure(monkeypatch):
    from core.revision_review import submitted_review_audit_update
    current = state(("awaiting_clinical_review", "awaiting_clinical_review", "awaiting_clinical_review"))
    current["sa_outputs"][0]["output"]["oncology_citations"] = current[
        "sa_outputs"][0]["output"]["oncology_citations"][:1]
    rows = submitted_tasks(current)
    monkeypatch.setattr("core.audit_identity.MAX_SUBMITTED_REVIEW_BATCH_CHARS",
                        _single_task_batch_limit(current))
    auditor = Auditor([raw_response([]), raw_response([]), raw_response(resolutions(rows[1:2])),
                       raw_response(resolutions(rows[2:3]))])
    review = review_submitted_revisions(current, auditor_config={"model": auditor},
                                        invoke=lambda call, messages, **kwargs: call(messages))
    assert review["status"] == "incomplete"
    assert len(review["revision_resolutions"]) == 2
    merged = submitted_review_audit_update({}, review)["submitted_revision_review"]
    assert merged["status"] == "incomplete"
    assert len(merged["revision_resolutions"]) == 2
    assert all(row["status"] == "awaiting_clinical_review" for row in current["sa_revision_tasks"].values())


def test_missing_or_mismatched_generation_identity_cannot_close():
    import core.v9_orchestrator_graph as graph
    for checked_output_id, checked_revision, source_revision in (
        (None, None, None), ("output-2", None, 2), ("output-2", 2, None),
        ("output-2", 2, 3),
    ):
        current = state()
        current["sa_revision_tasks"][f"{OWNER}:repair-0"].update(
            checked_output_id=checked_output_id, checked_revision=checked_revision)
        current["sa_outputs"][0].update(output_id=checked_output_id,
                                       source_revision=source_revision)
        auditor = Auditor([])
        review = review_submitted_revisions(
            current, auditor_config={"model": auditor},
            invoke=lambda call, messages, **kwargs: call(messages))
        assert review["status"] == "incomplete"
        assert not auditor.calls
        assert all(row["status"] == "awaiting_clinical_review"
                   for row in current["sa_revision_tasks"].values())
        assert graph.route_after_submitted_revision_review({
            **current, "audit_result": {"submitted_revision_review": review},
        }) == graph.END


def test_currentness_rejects_null_or_malformed_history_identities():
    current = state()
    identity = submitted_tasks(current)[0]
    current["sa_revision_tasks"][f"{OWNER}:repair-0"] = {
        **identity, "status": "resolved",
        "clinical_review": {**identity, "status": "resolved"},
    }
    resolution = {**identity, "status": "resolved", "rationale": "Synthetic resolved receipt"}
    for missing in ("checked_output_id", "checked_revision"):
        broken = {**identity, missing: None}
        current["audit_result"] = {"submitted_revision_review": {
            "status": "complete", "reviewed_submission_identities": [broken],
            "revision_resolutions": [{**resolution, missing: None}],
        }}
        assert not submitted_review_is_current(current)
    current["audit_result"] = {"submitted_revision_review": {
        "status": "complete", "reviewed_submission_identities": "bad history",
        "revision_resolutions": [resolution],
    }}
    assert not submitted_review_is_current(current)
    merged = submitted_review_audit_update(
        {"submitted_revision_review": {"revision_resolutions": "bad history"}},
        {"status": "incomplete", "errors": ["synthetic projection failure"]})
    assert merged["submitted_revision_review"]["revision_resolutions"] == []
    assert "Submitted review history is malformed or inconsistent" in merged["submitted_revision_review"]["errors"]


def test_nested_molecular_citations_drop_replay_without_losing_safety_text():
    from core.revision_context import submitted_clinical_observation
    citation = {
        "claim_id": "nested", "claim": "Synthetic safety evidence",
        "citation": "Synthetic label", "evidence_handle": "read-nested",
        "source_core_summary": "long replay excerpt", "tool_args": {"replay": "private"},
    }
    projected = submitted_clinical_observation({
        "drug_safety_disclosures": [{
            "drug_name": "synthetic-agent", "boxed_warning": "Synthetic warning",
            "citation": citation,
        }],
        "clinical_trial_options": [{
            "trial_id": "NCT-synthetic", "title": "Synthetic trial", "citation": citation,
        }],
    })
    assert projected["drug_safety_disclosures"][0]["boxed_warning"] == "Synthetic warning"
    for container in ("drug_safety_disclosures", "clinical_trial_options"):
        claim = projected[container][0]["citation"]
        assert claim["evidence_handle"] == "read-nested"
        assert "source_core_summary" not in claim and "tool_args" not in claim


def test_incomplete_projection_failure_preserves_actual_error_not_empty_completion():
    from core.revision_review import merge_submission_reviews
    merged = merge_submission_reviews({}, {
        "status": "incomplete", "errors": ["Submitted revision projection failed: synthetic"],
        "revision_resolutions": [],
    })
    assert merged["errors"] == ["Submitted revision projection failed: synthetic"]


def test_size_aware_batches_share_one_payload_per_exact_generation():
    from core.audit_identity import revision_review_input, revision_review_prompt
    current = state(("awaiting_clinical_review", "awaiting_clinical_review"))
    current["sa_outputs"][0]["output"]["oncology_citations"] = [
        {"claim_id": f"c-{index}", "claim": "x" * 100, "evidence_handle": f"read-{index}"}
        for index in range(20)
    ]
    batches = revision_review_input(current["sa_outputs"], submitted_tasks(current))
    assert len(batches) == 1
    batch = batches[0]
    assert len(batch["submitted_outputs"]) == 1
    assert len(batch["tasks"]) == 2
    assert all("submitted_output" not in row for row in batch["tasks"])
    prompt = revision_review_prompt(batch)
    assert prompt.count("read-0") == 1


def test_mismatched_resolution_and_identity_history_cannot_close():
    from core.revision_review import merge_submission_reviews
    current = state()
    identity = submitted_tasks(current)[0]
    current["sa_revision_tasks"][f"{OWNER}:repair-0"] = {
        **identity, "status": "resolved",
        "clinical_review": {**identity, "status": "resolved"},
    }
    resolution = {**identity, "status": "resolved", "rationale": "Exact generation resolved"}
    current["audit_result"] = {"submitted_revision_review": {
        "status": "complete",
        "reviewed_submission_identities": [{**identity, "finding_id": "another"}],
        "revision_resolutions": [resolution],
    }}
    assert not submitted_review_is_current(current)
    merged = merge_submission_reviews(current["audit_result"], {
        "status": "incomplete", "revision_resolutions": [], "errors": []})
    assert merged["status"] == "incomplete"
    assert "malformed or inconsistent" in merged["errors"][0]


def test_failed_or_empty_structured_source_cannot_be_clinically_resolved():
    for status, extraction_method, output in (
        ("error", "raw_text", {"treatment_line": 2}),
        ("success", "structured_response", None),
        ("success", "structured_response", []),
        ("success", "structured_response", {}),
    ):
        current = state()
        current["sa_outputs"][0].update(
            status=status, extraction_method=extraction_method, output=output)
        auditor = Auditor([])
        review = review_submitted_revisions(
            current, auditor_config={"model": auditor},
            invoke=lambda call, messages, **kwargs: call(messages))
        assert review["status"] == "incomplete"
        assert not auditor.calls
        assert review["sa_revision_tasks"][f"{OWNER}:repair-0"]["status"] == "awaiting_clinical_review"


def test_malformed_currentness_shapes_fail_closed_without_crashing():
    identity = submitted_tasks(state())[0]
    task_with_review = {**identity, "status": "resolved",
                        "clinical_review": {**identity, "status": "resolved"}}
    resolution = {**identity, "status": "resolved", "rationale": "Synthetic resolved"}
    review = {"status": "complete", "reviewed_submission_identities": [identity],
              "revision_resolutions": [resolution]}
    valid = {**state(), "sa_revision_tasks": {f"{OWNER}:repair-0": task_with_review},
             "audit_result": {"submitted_revision_review": review}}
    assert submitted_review_is_current(valid)
    for malformed in ("bad", [], 1):
        assert not submitted_review_is_current({
            "sa_revision_tasks": {f"{OWNER}:repair-0": task_with_review, "corrupt": malformed},
            "audit_result": {"submitted_revision_review": review},
        })
    for current in (
        {"sa_revision_tasks": {f"{OWNER}:repair-0": task_with_review},
         "audit_result": {"submitted_revision_review": "bad"}},
        {"sa_revision_tasks": [task_with_review], "audit_result": {"submitted_revision_review": review}},
        {"sa_revision_tasks": {f"{OWNER}:repair-0": {**task_with_review, "clinical_review": ["bad"]}},
         "audit_result": {"submitted_revision_review": review}},
    ):
        assert not submitted_review_is_current(current)


def test_multiple_bound_tasks_share_a_union_projection_without_unrelated_claims():
    from core.audit_identity import revision_review_input, revision_review_prompt
    current = state(("awaiting_clinical_review", "awaiting_clinical_review"))
    for row, claim_id in zip(submitted_tasks(current), ("repair-0", "repair-1")):
        row.update(target_field=claim_id, acceptance_checks=[
            {"kind": "bound_claims", "claim_ids": [claim_id]}])
        current["sa_revision_tasks"][f"{OWNER}:{row['finding_id']}"] = row
    batch = revision_review_input(current["sa_outputs"], submitted_tasks(current))[0]
    projected = next(iter(batch["submitted_outputs"].values()))
    assert [row["claim_id"] for row in projected["oncology_citations"]] == ["repair-0", "repair-1"]
    assert all(row["claim_id"] != "repair-2" for row in projected["oncology_citations"])
    assert len(batch["submitted_outputs"]) == 1
    assert revision_review_prompt(batch).count("read-0") == 1


def test_same_generation_keeps_clinical_and_binding_views_separate():
    from core.audit_identity import revision_review_input
    current = state(("awaiting_clinical_review", "awaiting_clinical_review"))
    current["sa_outputs"][0]["output"]["oncology_citations"] = [{
        "claim_id": "repair-0", "claim": "Submitted repair", "evidence_handle": "read-0"}]
    current["sa_revision_tasks"][f"{OWNER}:repair-1"].update(
        target_field="repair-0",
        acceptance_checks=[{"kind": "bound_claims", "claim_ids": ["repair-0"]}])
    batch = revision_review_input(current["sa_outputs"], submitted_tasks(current))[0]
    projections = {key[-1]: value for key, value in batch["submitted_outputs"].items()}
    assert set(projections) == {"full_clinical", "bound_claims"}
    assert "oncology_citations" in projections["full_clinical"]
    assert projections["bound_claims"]["oncology_citations"][0]["evidence_handle"] == "read-0"
    from core.audit_identity import revision_review_prompt
    prompt = revision_review_prompt(batch)
    clinical = next(row for row in batch["tasks"] if row["finding_id"] == "repair-0")
    binding = next(row for row in batch["tasks"] if row["finding_id"] == "repair-1")
    assert clinical["projection_scope"] == "full_clinical"
    assert binding["projection_scope"] == "bound_claims"
    assert '"finding_id": "repair-0", "checked_revision": 2' in prompt


def test_identity_repair_retains_original_and_repair_request_lineage():
    current = state()
    rows = submitted_tasks(current)
    auditor = Auditor([raw_response([]), raw_response(resolutions(rows))])
    review = review_submitted_revisions(
        current, auditor_config={"model": auditor},
        invoke=lambda call, messages, **kwargs: call(messages))
    receipt = review["audit_request_receipts"][0]
    assert review["status"] == "complete"
    assert receipt["identity_repair_attempted"] is True
    assert receipt["messages"] != receipt["repair_messages"]
    assert auditor.calls[0][1].content == receipt["messages"][1]["content"]
    assert auditor.calls[1][1].content == receipt["repair_messages"][1]["content"]
    assert receipt["messages"][0]["content_sha256"]
    assert receipt["repair_messages"][0]["content_sha256"]


def test_same_verdict_text_on_different_exact_generations_is_legal_history():
    from core.revision_tracking import evaluate_tasks, prepare_tasks
    current = {**state(), "sa_revision_requests": []}
    first = review_submitted_revisions(current, auditor_config={
        "model": Auditor([raw_response(resolutions(submitted_tasks(current), status="unresolved"))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    current.update(
        sa_revision_tasks=first["sa_revision_tasks"],
        audit_result=submitted_review_audit_update({}, first),
        sa_revision_requests=[{"agent": OWNER, "finding_id": "repair-0",
                               "instruction": "Repair the exact generation"}])
    current["sa_revision_tasks"] = prepare_tasks(current, current["sa_outputs"])
    current["sa_outputs"] = [{**current["sa_outputs"][0],
                              "output_id": "output-3", "source_revision": 3}]
    current["sa_revision_tasks"] = evaluate_tasks(
        current["sa_revision_tasks"], current["sa_outputs"])
    second = review_submitted_revisions(current, auditor_config={
        "model": Auditor([raw_response(resolutions(submitted_tasks(current), status="unresolved"))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    audit = submitted_review_audit_update(current["audit_result"], second)
    review = audit["submitted_revision_review"]
    assert review["status"] == "complete"
    assert [row["checked_revision"] for row in review["revision_resolutions"]] == [2, 3]
    assert len({row["rationale"] for row in review["revision_resolutions"]}) == 1


def test_malformed_history_cannot_be_healed_by_later_transport_retry(monkeypatch):
    current = state()
    graph, _ = _node_with_auditor(monkeypatch, [RuntimeError("connection reset")], transport=True)
    out = graph.node_submitted_revision_review({
        **current,
        "audit_result": {"submitted_revision_review": {
            "status": "incomplete", "revision_resolutions": "malformed",
            "reviewed_submission_identities": [], "errors": [],
        }},
    })
    assert out["submitted_revision_review_retry_count"] == 0
    assert out["submitted_revision_review_recovery"]["action"] == "stop"
    assert any("history is malformed or inconsistent" in error
               for error in out["audit_result"]["submitted_revision_review"]["errors"])
    assert graph.route_after_submitted_revision_review({**current, **out}) == graph.END


def test_later_generation_has_independent_transport_retry(monkeypatch):
    current = state()
    graph, _ = _node_with_auditor(monkeypatch, [RuntimeError("connection reset")], transport=True)
    first = graph.node_submitted_revision_review(current)
    later = {
        **current,
        "sa_revision_tasks": {f"{OWNER}:repair-0": {
            **task(), "checked_output_id": "output-3", "checked_revision": 3}},
        "sa_outputs": [{**current["sa_outputs"][0],
                        "output_id": "output-3", "source_revision": 3}],
        "submitted_revision_review_retry_count": first["submitted_revision_review_retry_count"],
        "submitted_revision_review_recovery": first["submitted_revision_review_recovery"],
    }
    graph, _ = _node_with_auditor(monkeypatch, [RuntimeError("connection reset")], transport=True)
    second = graph.node_submitted_revision_review(later)
    assert second["submitted_revision_review_retry_count"] == 1
    assert second["submitted_revision_review_recovery"]["status"] == "retry_scheduled"
    assert graph.route_after_submitted_revision_review({**later, **second}) == \
        "node_submitted_revision_review"
    assert second["submitted_revision_review_recovery"]["submission_identities"][0][
        "checked_revision"] == 3


def test_mixed_pending_generations_retry_only_the_new_generation_budget():
    from core.revision_review import submitted_review_execution_recovery
    old = task("old-repair")
    new = {**task("new-repair"), "checked_output_id": "output-3", "checked_revision": 3}

    def identity(row):
        return {
            "owner": row["owner"], "finding_id": row["finding_id"],
            "checked_output_id": row["checked_output_id"],
            "checked_revision": row["checked_revision"],
        }

    review = {
        "status": "incomplete", "errors": [], "revision_resolutions": [],
        "reviewed_submission_identities": [],
        "audit_request_receipts": [{
            "status": "incomplete", "retryable_transport_failure": True,
            "reviewed_submission_identities": [identity(new)],
        }],
    }
    current = {
        "sa_revision_tasks": {f"{OWNER}:old-repair": old, f"{OWNER}:new-repair": new},
        "audit_result": {"submitted_revision_review": review},
        "submitted_revision_review_retry_count": 1,
        "submitted_revision_review_recovery": {"submission_identities": [identity(old)]},
    }
    recovery = submitted_review_execution_recovery(current)
    assert recovery["action"] == "stop"
    assert recovery["attempt"] == 1

    # The old exhausted generation is no longer awaiting review. The new
    # transport failure therefore has its own independent execution budget.
    current["sa_revision_tasks"] = {f"{OWNER}:new-repair": new}
    recovery = submitted_review_execution_recovery(current)
    assert recovery["action"] == "retry"
    assert recovery["attempt"] == 0
    assert [row["checked_revision"] for row in recovery["submission_identities"]] == [3]

    # Once only the exhausted old generation remains, its first failure cannot
    # borrow the allowance granted to the newer clinical generation.
    current["sa_revision_tasks"] = {f"{OWNER}:old-repair": old}
    review["audit_request_receipts"][0]["reviewed_submission_identities"] = [identity(old)]
    recovery = submitted_review_execution_recovery(current)
    assert recovery["action"] == "stop"
    assert recovery["attempt"] == 1


def test_identity_repair_prompt_respects_the_same_size_limit(monkeypatch):
    from core.audit_identity import (
        REVIEW_IDENTITY_REPAIR_SUFFIX, revision_review_input, revision_review_prompt,
    )
    current = state()
    rows = submitted_tasks(current)
    base_size = len(revision_review_prompt(revision_review_input(
        current["sa_outputs"], rows)[0]))
    monkeypatch.setattr("core.revision_review.MAX_SUBMITTED_REVIEW_BATCH_CHARS",
                        base_size + len(REVIEW_IDENTITY_REPAIR_SUFFIX) - 1)
    auditor = Auditor([raw_response([])])
    review = review_submitted_revisions(
        current, auditor_config={"model": auditor},
        invoke=lambda call, messages, **kwargs: call(messages))
    assert review["status"] == "incomplete"
    assert len(auditor.calls) == 1
    assert "prompt exceeds" in review["errors"][0]
    assert all(row["status"] == "awaiting_clinical_review"
               for row in current["sa_revision_tasks"].values())


def test_missing_repair_contract_or_acceptance_checks_fail_before_model_review():
    for field, value in (("required_action", None), ("required_action", ""),
                         ("acceptance_checks", None)):
        current = state()
        current["sa_revision_tasks"][f"{OWNER}:repair-0"][field] = value
        auditor = Auditor([])
        review = review_submitted_revisions(
            current, auditor_config={"model": auditor},
            invoke=lambda call, messages, **kwargs: call(messages))
        assert review["status"] == "incomplete"
        assert not auditor.calls
        assert review["sa_revision_tasks"][f"{OWNER}:repair-0"]["status"] == "awaiting_clinical_review"


def test_review_history_rejects_invalid_verdicts_instead_of_later_crashing():
    from core.revision_review import merge_submission_reviews, review_message
    identity = submitted_tasks(state())[0]
    ledger = {f"{OWNER}:repair-0": {
        **identity, "status": "resolved",
        "clinical_review": {**identity, "status": "resolved", "rationale": "Exact review"},
    }}
    for changes in (
        {"status": {"bad": "resolved"}}, {"status": "approved"},
        {"rationale": {"bad": "text"}}, {"rationale": ""}, {"rationale": None},
    ):
        review = {"status": "complete", "errors": [],
                  "reviewed_submission_identities": [identity],
                  "revision_resolutions": [{**identity, "status": "resolved",
                                            "rationale": "Exact review", **changes}]}
        assert not submitted_review_is_current({
            "sa_revision_tasks": ledger, "audit_result": {"submitted_revision_review": review}})
        assert_malformed_review_is_incomplete(review)
    for errors in ("bad error", 7, {"bad": "error"}, ["valid", {"bad": "error"}]):
        assert_malformed_review_is_incomplete({
            "status": "complete", "errors": errors,
            "reviewed_submission_identities": [identity],
            "revision_resolutions": [{**identity, "status": "resolved",
                                      "rationale": "Exact review"}],
        })
        for previous in (
            {"status": "incomplete", "errors": ["Earlier incomplete event"],
             "reviewed_submission_identities": [], "revision_resolutions": []},
            {"revision_resolutions": "bad"},
        ):
            merged = merge_submission_reviews(
                {"submitted_revision_review": previous},
                {"status": "incomplete", "errors": errors, "revision_resolutions": []})
            assert merged["status"] == "incomplete"
            assert any("malformed or inconsistent" in error
                       for error in merged["errors"])
            assert "incomplete" in review_message(merged)


def test_current_event_cannot_replace_its_review_receipt_with_verdict_identities():
    from core.revision_review import merge_submission_reviews, submitted_review_audit_update
    old_identity = submitted_tasks(state())[0]
    new_identity = {**old_identity, "checked_output_id": "output-3", "checked_revision": 3}
    previous = {
        "status": "complete", "errors": [],
        "reviewed_submission_identities": [old_identity],
        "revision_resolutions": [{**old_identity, "status": "unresolved",
                                  "rationale": "Earlier generation needs repair"}],
    }
    current = {
        "status": "complete", "errors": [], "reviewed_submission_identities": [],
        "revision_resolutions": [{**new_identity, "status": "resolved",
                                  "rationale": "New generation reviewed"}],
    }
    merged = merge_submission_reviews({"submitted_revision_review": previous}, current)
    assert merged["status"] == "incomplete"
    assert any("event is malformed or inconsistent" in error for error in merged["errors"])
    assert {row["checked_output_id"] for row in merged["revision_resolutions"]} == {"output-2"}
    current["sa_revision_tasks"] = {f"{OWNER}:repair-0": {
        **new_identity, "status": "resolved",
        "clinical_review": {**new_identity, "status": "resolved"},
    }}
    current["audit_result"] = submitted_review_audit_update(
        {"submitted_revision_review": previous}, current)
    assert not submitted_review_is_current(current)


def assert_malformed_review_is_incomplete(review):
    from core.revision_review import merge_submission_reviews, review_message
    merged = merge_submission_reviews(
        {"submitted_revision_review": review},
        {"status": "incomplete", "errors": [], "revision_resolutions": []})
    assert merged["status"] == "incomplete"
    assert merged["revision_resolutions"] == []
    assert any("malformed or inconsistent" in error for error in merged["errors"])
    assert "incomplete" in review_message(merged)


def test_withdrawal_disclosure_is_visible_to_binding_reviewer_without_auto_closure():
    from core.audit_identity import _task_source_projection, revision_review_input
    withdrawn = {**task("binding_ph_22"), "target_field": "ph_22",
                 "withdrawn_claim_ids": ["ph_22"],
                 "acceptance_checks": [{"kind": "bound_claims", "claim_ids": ["ph_22"]}]}
    output = {
        "pharmacy_citations": [{"claim_id": "other", "claim": "Unrelated claim",
                                "evidence_handle": "unrelated"}],
        "pharmacy_assessment": {
            "findings": [{"finding_id": "ph_f10", "assessment":
                          "Withdraw ph_22: the source does not support the prior recommendation; "
                          "do not use it for treatment selection. Reassess only with new direct evidence."}],
            "limitations": "ph_22 was withdrawn; no direct supporting source was obtained.",
        },
    }
    projected = _task_source_projection(output, withdrawn)
    assert "pharmacy_citations" not in projected
    assert "ph_f10" in json.dumps(projected)
    assert "Withdraw ph_22" in json.dumps(projected)
    assert "Unrelated claim" not in json.dumps(projected)
    record = {"agent": OWNER, "output_id": "output-2", "source_revision": 2,
              "status": "success", "extraction_method": "tool_calls", "output": output}
    batches = revision_review_input([record], [withdrawn])
    assert batches[0]["submitted_outputs"][
        (OWNER, "output-2", 2, "bound_claims")] == projected
    # Merely omitting the claim does not reveal an adequate withdrawal rationale.
    undisclosed = _task_source_projection({"pharmacy_citations": []}, withdrawn)
    assert undisclosed == {}


def test_surgical_claim_text_cannot_substitute_for_review_visible_withdrawal_disclosure():
    from core.audit_identity import _task_source_projection
    from core.local_pharmacy_patch import require_complete_withdrawal_disclosure
    disclosure = (
        "NS-C1 withdrawn because the prior wording was unsupported; "
        "remaining limitation: no surgical recommendation; next reassess with direct evidence."
    )
    output = {
        "surgical_rationale": [{
            "claim_id": "NS-DISCLOSURE", "claim": disclosure,
            "citation": "Patient record", "evidence_level": "N/A",
        }],
        "local_rejected_alternatives": [],
    }
    withdrawn = {
        "owner": "neurosurgery-specialist", "finding_id": "scr_NS-C1",
        "target_field": "NS-C1", "withdrawn_claim_ids": ["NS-C1"],
        "acceptance_checks": [{"kind": "bound_claims", "claim_ids": ["NS-C1"]}],
    }
    assert require_complete_withdrawal_disclosure(output, "NS-C1") == {
        "complete": False, "reason": "withdrawal_disclosure_required"}
    assert disclosure not in json.dumps(_task_source_projection(output, withdrawn))
    output["local_rejected_alternatives"] = [disclosure]
    assert require_complete_withdrawal_disclosure(output, "NS-C1")["complete"] is True
    assert disclosure in json.dumps(_task_source_projection(output, withdrawn))


def test_binding_and_workflow_findings_review_the_same_withdrawn_generation():
    from core.revision_tracking import evaluate_tasks
    current = state(("awaiting_clinical_review", "awaiting_clinical_review"))
    rows = submitted_tasks(current)
    binding, workflow = rows
    binding.update(target_field="repair-0", acceptance_checks=[
        {"kind": "bound_claims", "claim_ids": ["repair-0"]}])
    workflow.update(target_field="oncology_citations.repair-0")
    current["sa_outputs"][0]["output"].update(
        oncology_citations=[],
        local_rejected_alternatives=[
            "repair-0 withdrawn because the source does not support its prior wording; "
            "remaining limitation: reassess only with direct evidence",
        ])
    ledger = evaluate_tasks(current["sa_revision_tasks"], current["sa_outputs"])
    assert all(row["status"] == "awaiting_clinical_review" for row in ledger.values())
    current["sa_revision_tasks"] = ledger
    review = review_submitted_revisions(current, auditor_config={
        "model": Auditor([raw_response(resolutions(submitted_tasks(current)))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    assert review["status"] == "complete"
    assert {row["checked_output_id"] for row in review["revision_resolutions"]} == {"output-2"}
    assert all(row["status"] == "resolved" for row in review["sa_revision_tasks"].values())


def test_bound_scope_batching_never_reclassifies_a_single_task_as_unbound(monkeypatch):
    import core.audit_identity as audit_identity
    current = state(("awaiting_clinical_review", "awaiting_clinical_review"))
    bound_rows = submitted_tasks(current)
    for row, claim_id in zip(bound_rows, ("repair-0", "repair-1")):
        row.update(target_field=claim_id, acceptance_checks=[
            {"kind": "bound_claims", "claim_ids": [claim_id]}])
    shared_rows = [dict(row, acceptance_checks=[
        {"kind": "bound_claims", "claim_ids": ["repair-0", "repair-1"]}])
        for row in bound_rows]
    shared_size = max(len(audit_identity.revision_review_prompt(
        audit_identity.revision_review_input(current["sa_outputs"], [row])[0]))
        for row in shared_rows)
    single_size = max(len(audit_identity.revision_review_prompt(
        audit_identity.revision_review_input(current["sa_outputs"], [row])[0]))
        for row in bound_rows)
    assert shared_size > single_size  # Exercises the shared-union batch boundary.
    split_budget = shared_size + len(audit_identity.REVIEW_IDENTITY_REPAIR_SUFFIX)
    monkeypatch.setattr(audit_identity, "MAX_SUBMITTED_REVIEW_BATCH_CHARS", split_budget)
    batches = audit_identity.revision_review_input(current["sa_outputs"], bound_rows)
    assert len(batches) >= 2
    assert all(len(batch["tasks"]) == 1 for batch in batches)
    assert all(next(iter(batch["submitted_outputs"]))[-1] == "bound_claims"
               for batch in batches)
    for batch, task in zip(batches, bound_rows):
        projection = next(iter(batch["submitted_outputs"].values()))
        assert [row["claim_id"] for row in projection["oncology_citations"]] == [
            task["finding_id"]]
    # An individually valid binding task must not be rejected because a claim
    # union belonging to a different batch was included in its size calculation.
    monkeypatch.setattr(audit_identity, "MAX_SUBMITTED_REVIEW_BATCH_CHARS",
                        single_size + len(audit_identity.REVIEW_IDENTITY_REPAIR_SUFFIX))
    assert all(len(batch["tasks"]) == 1 for batch in
               audit_identity.revision_review_input(current["sa_outputs"], bound_rows))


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


def test_completed_review_without_pharmacy_continues_to_preflight():
    import core.v9_orchestrator_graph as graph
    current = {
        **state(),
        "run_contract_context": graph._evidence_reliability_run_context("v1"),
    }
    review = review_submitted_revisions(current, auditor_config={
        "model": Auditor([raw_response(resolutions(submitted_tasks(current)))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    reviewed_state = {
        **current, "sa_revision_tasks": review["sa_revision_tasks"],
        "audit_result": {"submitted_revision_review": review},
    }
    assert graph.route_after_submitted_revision_review(
        reviewed_state) == "node_orchestrator_sa_preflight_review"
    edges = {(edge.source, edge.target) for edge in graph.build_v9_mdt_graph().get_graph().edges}
    assert ("node_submitted_revision_review", "node_orchestrator_sa_preflight_review") in edges


def test_completed_legacy_review_without_pharmacy_continues_to_preflight():
    import core.v9_orchestrator_graph as graph
    current = {**state(), "run_contract_context": {}}
    review = review_submitted_revisions(current, auditor_config={
        "model": Auditor([raw_response(resolutions(submitted_tasks(current)))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    reviewed_state = {
        **current, "sa_revision_tasks": review["sa_revision_tasks"],
        "audit_result": {"submitted_revision_review": review},
    }
    assert graph.route_after_submitted_revision_review(
        reviewed_state) == "node_orchestrator_sa_preflight_review"


def test_non_pharmacy_unresolved_submission_uses_bounded_source_repair():
    import core.v9_orchestrator_graph as graph
    current = {
        **state(("unresolved",)),
        "run_contract_context": graph._evidence_reliability_run_context("v1"),
        "audit_result": {"submitted_revision_review": {"status": "not_required"}},
    }
    assert graph._source_repair_requests(current)
    assert graph.route_after_submitted_revision_review(current) == "node_prepare_quality_repair"
    assert graph.route_after_submitted_revision_review({
        **current, "sa_revision_count": 5,
    }) == "node_orchestrator_failure_arbitration"


def test_non_pharmacy_rejected_clinical_review_uses_bounded_source_repair():
    import core.v9_orchestrator_graph as graph
    current = {
        **state(), "run_contract_context": graph._evidence_reliability_run_context("v1"),
    }
    review = review_submitted_revisions(current, auditor_config={
        "model": Auditor([raw_response(resolutions(submitted_tasks(current), status="unresolved"))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    reviewed_state = {
        **current, "sa_revision_tasks": review["sa_revision_tasks"],
        "audit_result": {"submitted_revision_review": review},
    }
    assert graph._has_rejected_upstream_revision(reviewed_state)
    assert graph.route_after_submitted_revision_review(
        reviewed_state) == "node_prepare_quality_repair"
    assert graph.route_after_submitted_revision_review({
        **reviewed_state, "sa_revision_count": 5,
    }) == "node_orchestrator_failure_arbitration"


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


def test_default_handoff_audit_completes_without_pharmacy(monkeypatch):
    from tests.unit.test_holistic_audit_contract import AuditModel, audit_state, claim_judgment, install_auditor
    current = audit_state()
    current["run_contract_context"] = validate_context({
        "evidence_handoff_version": "1.0.0", "receipt_run_id": "test",
    })
    graph = install_auditor(monkeypatch, AuditModel([
        {"clinical_findings": [], "detected_violations": [], "summary": "Default V1"},
    ], claim_judgment()))
    result = graph.node_evidence_audit(current)
    assert result["audit_result"]["audit_execution_status"] == "complete"
    assert result["audit_result"]["audited_report_sha256"]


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


def test_legacy_nested_negative_verdict_fails_terminal_currentness():
    from core.run_artifacts import terminal_execution_reasons
    current = state()
    review = review_submitted_revisions(current, auditor_config={
        "model": Auditor([raw_response(resolutions(submitted_tasks(current)))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    audit = submitted_review_audit_update({}, review)
    ledger = audit["sa_revision_tasks"]
    key = next(iter(ledger))
    ledger[key].update(closure_policy="mechanical_absence",
                       current_workflow_finding_present=False)
    ledger[key]["clinical_review"].update(
        resolution_source="deterministic_mechanical_absence",
        model_review={"status": "unresolved", "rationale": "Legacy negative clinical verdict"})
    migrated = {**current, "sa_revision_tasks": ledger, "audit_result": audit}
    assert not submitted_review_is_current(migrated)
    assert "submitted_revision_unresolved" in terminal_execution_reasons(migrated)


def test_mechanically_bound_claim_closes_without_llm_review():
    import core.v9_orchestrator_graph as graph
    from core.run_artifacts import terminal_execution_reasons
    current = state()
    current["sa_outputs"][0]["binding_findings"] = []
    key = f"{OWNER}:binding_repair-0"
    current["sa_revision_tasks"] = {key: {
        **task("binding_repair-0", "unresolved"),
        "closure_policy": "mechanical_absence", "baseline_revision": 1,
        "acceptance_checks": [{"kind": "bound_claims", "claim_ids": ["repair-0"]}],
    }}
    auditor = Auditor([])
    review = review_submitted_revisions(
        current, auditor_config={"model": auditor},
        invoke=lambda call, messages, **kwargs: call(messages))
    row = review["sa_revision_tasks"][key]
    assert review["status"] == "complete"
    assert row["status"] == "resolved"
    assert row["clinical_review"]["resolution_source"] == "deterministic_mechanical_absence"
    assert auditor.calls == []
    audit = submitted_review_audit_update({}, review)
    reviewed = {**current, "sa_revision_tasks": audit["sa_revision_tasks"],
                "audit_result": audit}
    assert submitted_review_is_current(reviewed)
    assert graph.route_after_submitted_revision_review(reviewed) == "node_pharmacy_review"
    assert "submitted_revision_unresolved" not in terminal_execution_reasons(reviewed)


@pytest.mark.parametrize("malformed", [["nonempty"], "nonempty"])
def test_malformed_pharmacy_binding_source_is_unresolved_without_auditor(malformed):
    from skills_sa.oncology_pharmacy_sa.tests.fixtures import records
    rows = records()
    pharmacy = rows[-1]
    pharmacy["output"]["pharmacy_assessment"] = malformed
    pharmacy["binding_findings"] = []
    identity = {"owner": pharmacy["agent"], "finding_id": "binding_ph_01",
                "checked_output_id": pharmacy["output_id"],
                "checked_revision": pharmacy["source_revision"]}
    key = pharmacy["agent"] + ":binding_ph_01"
    current = {
        "patient_input": "", "run_contract_context": {"pharmacy_review_v1": True},
        "sa_outputs": rows, "evidence_receipts": [],
        "sa_revision_tasks": {key: {
            **identity, "status": "resolved", "closure_policy": "mechanical_absence",
            "target_field": "ph_01", "baseline_revision": 0, "attempts": 1,
            "acceptance_checks": [{"kind": "bound_claims", "claim_ids": ["ph_01"]}],
            "clinical_review": {**identity, "status": "resolved", "rationale": "Prior closure"},
        }},
    }
    auditor = Auditor([])
    review = review_submitted_revisions(
        current, auditor_config={"model": auditor},
        invoke=lambda call, messages, **kwargs: call(messages))
    assert review["status"] == "not_required"
    assert review["sa_revision_tasks"][key]["status"] == "unresolved"
    assert auditor.calls == []


def test_unreviewed_valid_new_generation_cannot_reuse_only_old_closure():
    from copy import deepcopy
    from core.checkpoint_recovery import REPORT_RECOVERY, execution_recovery_plan
    import core.v9_orchestrator_graph as graph
    current = state()
    review = review_submitted_revisions(current, auditor_config={
        "model": Auditor([raw_response(resolutions(submitted_tasks(current)))])},
        invoke=lambda call, messages, **kwargs: call(messages))
    audit = submitted_review_audit_update({}, review)
    reviewed = {**current, "sa_revision_tasks": audit["sa_revision_tasks"],
                "audit_result": audit, "final_report": '{"synthetic": true}',
                "report_execution_receipt": {"status": "complete"}}
    assert submitted_review_is_current(reviewed)
    reviewed["sa_outputs"] = reviewed["sa_outputs"] + [{
        **reviewed["sa_outputs"][0], "output_id": "output-3", "source_revision": 3,
    }]
    assert not submitted_review_is_current(reviewed)
    assert graph.route_after_submitted_revision_review(reviewed) == graph.END
    with pytest.raises(ValueError, match="complete exact-generation source closure"):
        execution_recovery_plan(
            reviewed, repair_commit="a" * 40, repair_sha256="b" * 40,
            kind=REPORT_RECOVERY, baseline_values=deepcopy(reviewed),
            source_repair_requests=[])
