"""Holistic audit has exact repair identities, not just syntactically valid JSON."""
import json

import pytest

from core.audit_identity import (
    HolisticAuditOutput, validate_holistic_audit_output,
)


def task():
    return {"owner": "primary-oncology-specialist", "finding_id": "duration",
            "status": "awaiting_clinical_review", "checked_revision": 2,
            "checked_output_id": "output-2", "attempts": 1}


def resolution(status="blocked"):
    return {"owner": "primary-oncology-specialist", "finding_id": "duration",
            "status": status, "rationale": "Reviewed exact submitted source Output."}


def test_every_submitted_revision_requires_exact_resolution():
    output = validate_holistic_audit_output(
        HolisticAuditOutput(revision_resolutions=[resolution()]), [task()])
    assert output["revision_resolutions"][0]["status"] == "blocked"


def test_missing_resolution_cannot_be_silently_interpreted_as_repaired_or_failed():
    with pytest.raises(ValueError, match="Missing exact revision resolutions"):
        validate_holistic_audit_output(HolisticAuditOutput(), [task()])


def test_holistic_finding_cannot_masquerade_as_revision_resolution():
    with pytest.raises(ValueError, match="does not identify"):
        validate_holistic_audit_output(HolisticAuditOutput(revision_resolutions=[{
            **resolution(), "finding_id": "holistic_new_finding",
        }]), [task()])


def test_unsubmitted_task_cannot_be_declared_blocked():
    with pytest.raises(ValueError, match="reviewed submitted Output"):
        validate_holistic_audit_output(HolisticAuditOutput(
            revision_resolutions=[resolution()]), [{**task(), "checked_revision": None}])


def audit_state():
    from core.evidence_policy import validate_context
    return {
        "run_contract_context": validate_context({
            "pharmacy_review_v1": True, "evidence_handoff_version": "1.0.0",
            "receipt_run_id": "audit-test",
        }),
        "patient_input": "deidentified source",
        "evidence_receipts": [],
        "sa_revision_tasks": {"primary-oncology-specialist:duration": task()},
        "final_report": json.dumps({"claim_citations": [{
            "claim_id": "duration", "claim": "Matched endpoint comparison",
            "citation": "source", "tool_name": "search_evidence", "verified": True,
        }]}),
    }


class AuditModel:
    def __init__(self, holistic, claim):
        self.holistic = holistic
        self.claim = claim

    def with_structured_output(self, schema):
        model = self

        class Call:
            def invoke(self, messages):
                if schema is HolisticAuditOutput:
                    value = model.holistic.pop(0)
                    if isinstance(value, Exception):
                        raise value
                    return value
                return {"audit_findings": [model.claim]}

        return Call()


def install_auditor(monkeypatch, model):
    import core.v9_orchestrator_graph as graph
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": model, "system_prompt": "audit",
    })
    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: (_ for _ in ()).throw(
        AssertionError("Holistic structured output must not be replaced by a deepagent")))
    return graph


def claim_judgment():
    from skills.evidence_reliability.tests.unit.test_audit_identity import judgment
    return judgment("duration", True)


def test_missing_resolution_gets_one_identity_repair_then_applies_review(monkeypatch):
    valid = {
        "clinical_findings": [], "detected_violations": [],
        "revision_resolutions": [resolution()], "summary": "Exact review completed",
    }
    model = AuditModel([{}, valid], claim_judgment())
    graph = install_auditor(monkeypatch, model)
    result = graph.node_evidence_audit(audit_state())
    audit = result["audit_result"]
    assert audit["audit_execution_status"] == "complete"
    assert audit["summary"] == "Exact review completed"
    assert audit["audit_request_receipts"][0]["identity_repair_attempted"] is True
    assert audit["audit_request_receipts"][0]["repair_scope"] == "clinical_finding_enums_and_revision_identity"
    row = result["sa_revision_tasks"]["primary-oncology-specialist:duration"]
    assert row["status"] == "blocked"
    assert row["clinical_review"]["checked_output_id"] == "output-2"


def test_repeated_identity_failure_is_incomplete_not_lost_semantics(monkeypatch):
    graph = install_auditor(monkeypatch, AuditModel([{}, {}], claim_judgment()))
    result = graph.node_evidence_audit(audit_state())
    audit = result["audit_result"]
    assert audit["audit_execution_status"] == "incomplete"
    assert audit["_python_metrics"]["egr"] is None
    assert result["sa_revision_tasks"]["primary-oncology-specialist:duration"]["status"] == "awaiting_clinical_review"
    assert "Missing exact revision resolutions" in audit["holistic_audit_error"]


def test_transport_failure_does_not_fall_back_to_unstructured_json(monkeypatch):
    graph = install_auditor(monkeypatch, AuditModel([RuntimeError("synthetic transport failure")], claim_judgment()))
    monkeypatch.setattr(graph, "_invoke_llm_with_retry", lambda call, messages, **kwargs: call(messages))
    result = graph.node_evidence_audit(audit_state())
    assert result["audit_result"]["audit_execution_status"] == "incomplete"
    assert "RuntimeError" in result["audit_result"]["holistic_audit_error"]
