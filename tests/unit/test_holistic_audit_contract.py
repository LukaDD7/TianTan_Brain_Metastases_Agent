"""Holistic audit has exact repair identities, not just syntactically valid JSON."""
import json

import pytest

from core.audit_identity import (
    HolisticAuditOutput, validate_holistic_audit_output,
    validate_revision_review_batch,
)


def task():
    return {"owner": "primary-oncology-specialist", "finding_id": "duration",
            "status": "awaiting_clinical_review", "checked_revision": 2,
            "checked_output_id": "output-2", "attempts": 1}


def resolution(status="blocked", finding_id="duration"):
    return {"owner": "primary-oncology-specialist", "finding_id": finding_id,
            "status": status, "rationale": "Reviewed exact submitted source Output."}


def test_holistic_output_does_not_accept_a_repair_resolution_channel():
    with pytest.raises(ValueError, match="bounded submitted-revision reviewer"):
        validate_holistic_audit_output(
            HolisticAuditOutput(revision_resolutions=[resolution()]), [task()])


def test_missing_resolution_cannot_be_silently_interpreted_as_repaired_or_failed():
    with pytest.raises(ValueError, match="exact ordered task identities"):
        validate_revision_review_batch({'revision_resolutions': []}, [task()])
    output = validate_holistic_audit_output(HolisticAuditOutput(), [task()])
    assert output['revision_resolutions'] == []


def test_holistic_finding_cannot_masquerade_as_revision_resolution():
    with pytest.raises(ValueError, match="exact ordered task identities"):
        validate_revision_review_batch({'revision_resolutions': [{
            **resolution(), "finding_id": "holistic_new_finding",
        }]}, [task()])


def test_unsubmitted_task_cannot_be_declared_blocked():
    with pytest.raises(ValueError, match="reviewed submitted Output"):
        validate_revision_review_batch({'revision_resolutions': [resolution()]},
                                       [{**task(), "checked_revision": None}])


def audit_state():
    from core.evidence_policy import validate_context
    return {
        "run_contract_context": validate_context({
            "pharmacy_review_v1": True, "evidence_handoff_version": "1.0.0",
            "receipt_run_id": "audit-test",
        }),
        "patient_input": "deidentified source",
        "evidence_receipts": [],
        "sa_outputs": [{"agent": "primary-oncology-specialist", "output_id": "output-2",
                        "source_revision": 2, "status": "success",
                        "extraction_method": "structured_response", "output": {
                            "duration": "Matched endpoint comparison with explicit limits.",
                        }}],
        "sa_revision_tasks": {"primary-oncology-specialist:duration": task()},
        "final_report": json.dumps({"claim_citations": [{
            "claim_id": "duration", "claim": "Matched endpoint comparison",
            "citation": "source", "tool_name": "search_evidence", "verified": True,
        }]}),
    }


class AuditModel:
    def __init__(self, holistic, claim, revision=None):
        self.holistic = holistic
        self.claim = claim
        self.revision = revision

    def with_structured_output(self, schema, include_raw=False):
        model = self

        class Call:
            def invoke(self, messages):
                if schema is HolisticAuditOutput:
                    value = model.holistic.pop(0)
                    if isinstance(value, Exception):
                        raise value
                    parsed = value
                    name = "HolisticAuditOutput"
                elif schema.__name__ == 'RevisionResolutionBatchOutput':
                    parsed = ({'revision_resolutions': model.revision.pop(0)}
                              if model.revision is not None else {'revision_resolutions': [resolution()]})
                    name = schema.__name__
                else:
                    parsed = {"audit_findings": [model.claim]}
                    name = "AuditBatchOutput"
                if not include_raw:
                    return parsed
                from langchain_core.messages import AIMessage
                raw = AIMessage(content="", tool_calls=[{
                    "name": name, "args": parsed, "id": "synthetic-call",
                }])
                raw.response_metadata = {
                    "finish_reason": "tool_calls", "model_name": "synthetic-model",
                    "id": "synthetic-response",
                }
                raw.usage_metadata = {"input_tokens": 10, "output_tokens": 20}
                return {"raw": raw, "parsed": parsed, "parsing_error": None}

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


def test_missing_holistic_findings_get_one_bounded_semantic_repair(monkeypatch):
    valid = {
        "clinical_findings": [], "detected_violations": [],
        "summary": "Exact review completed",
    }
    model = AuditModel([{"revision_resolutions": [resolution()]}, valid], claim_judgment())
    graph = install_auditor(monkeypatch, model)
    result = graph.node_evidence_audit(audit_state())
    audit = result["audit_result"]
    assert audit["audit_execution_status"] == "complete"
    assert audit["summary"] == "Exact review completed"
    assert audit["audit_request_receipts"][0]["identity_repair_attempted"] is True
    assert audit["audit_request_receipts"][0]["repair_scope"] == "clinical_finding_enums"
    holistic_receipt = audit["audit_request_receipts"][0]
    assert "direct structured-output call" in holistic_receipt["messages"][0]["content"]
    assert "Do not invent revision_resolutions" in holistic_receipt["messages"][0]["content"]
    assert holistic_receipt["messages"][0]["content"] != "audit"
    assert holistic_receipt["repair_response_metadata"]["finish_reason"] == "tool_calls"
    repair_receipt = audit["audit_request_receipts"][1]
    assert repair_receipt["batch_id"] == "submitted_revision_review_001"
    assert repair_receipt["status"] == "complete"
    assert "REVIEW BATCH" in repair_receipt["messages"][1]["content"]
    batch_receipt = audit["audit_request_receipts"][2]
    assert batch_receipt["messages"][0]["role"] == "system"
    assert "one direct structured-output call" in batch_receipt["messages"][0]["content"]
    assert batch_receipt["messages"][0]["content"] != "audit"
    assert batch_receipt["response_metadata"]["finish_reason"] == "tool_calls"
    assert batch_receipt["response_metadata"]["token_usage"]["output_tokens"] == 20
    assert batch_receipt["response_metadata"]["tool_call_count"] == 1
    row = result["sa_revision_tasks"]["primary-oncology-specialist:duration"]
    assert row["status"] == "blocked"
    assert row["clinical_review"]["checked_output_id"] == "output-2"


def test_repeated_holistic_failure_is_incomplete_not_lost_semantics(monkeypatch):
    bad = {'clinical_findings': [{'finding_id': 'bad-enums', 'kind': 'not_a_kind',
           'owner': 'orchestrator', 'severity': 'major', 'location': 'plan',
           'description': 'Invalid kind', 'repair_instruction': 'Use registered kind',
           'semantic_support': 'direct', 'patient_applicability': 'applicable'}]}
    graph = install_auditor(monkeypatch, AuditModel([bad, bad], claim_judgment()))
    result = graph.node_evidence_audit(audit_state())
    audit = result["audit_result"]
    assert audit["audit_execution_status"] == "incomplete"
    assert audit["_python_metrics"]["egr"] is None
    assert result["sa_revision_tasks"]["primary-oncology-specialist:duration"]["status"] == "awaiting_clinical_review"
    assert "kind" in audit["holistic_audit_error"]


def test_repeated_holistic_failure_keeps_valid_semantic_findings_incomplete(monkeypatch):
    unsafe = {
        "clinical_findings": [{
            "finding_id": "unsafe-wording", "kind": "report_expression",
            "owner": "orchestrator", "severity": "major", "location": "plan",
            "description": "Submitted repair did not support the current statement.",
            "repair_instruction": "Limit the statement to the source.",
            "semantic_support": "partial", "patient_applicability": "extrapolated",
        }],
        "detected_violations": [{"rule_id": "SI-001", "severity": "critical"}],
        "summary": "Unresolved revision; safety requires review.",
    }
    graph = install_auditor(monkeypatch, AuditModel([{
        'clinical_findings': unsafe['clinical_findings'],
        'detected_violations': unsafe['detected_violations'], 'summary': unsafe['summary'],
        'revision_resolutions': [{'finding_id': 'bad', 'owner': 'x', 'status': 'blocked', 'rationale': 'x'}],
    }] * 2, claim_judgment()))
    result = graph.node_evidence_audit(audit_state())
    audit = result["audit_result"]
    assert audit["audit_execution_status"] == "incomplete"
    assert audit["clinical_findings"][0]["finding_id"] == "unsafe-wording"
    assert audit["detected_violations"][0]["rule_id"] == "SI-001"
    assert audit["summary"] == unsafe["summary"]
    assert audit["_python_metrics"]["egr"] is None
    task = result["sa_revision_tasks"]["primary-oncology-specialist:duration"]
    assert task["status"] == "awaiting_clinical_review"
    assert "Holistic output must not return revision resolutions" in audit["holistic_audit_error"]


def test_bounded_revision_repair_does_not_apply_a_prefix_or_omit_following_batches(monkeypatch):
    from core.audit_identity import revision_review_input
    state = audit_state()
    original = state['sa_revision_tasks']['primary-oncology-specialist:duration']
    second = {**original, 'finding_id': 'second', 'target_field': 'other_claim',
              'checked_output_id': 'output-2'}
    third = {**original, 'finding_id': 'third', 'target_field': 'third_claim',
             'checked_output_id': 'output-2'}
    state['sa_revision_tasks'] = {
        'primary-oncology-specialist:duration': original,
        'primary-oncology-specialist:second': second,
        'primary-oncology-specialist:third': third,
    }
    # The isolated helper test proves two-task batching without a large mock
    # conversation obscuring which receipt belongs to which task.
    batches = revision_review_input(state['sa_outputs'], list(state['sa_revision_tasks'].values()))
    assert len(batches) == 2
    with pytest.raises(ValueError, match='exact ordered task identities'):
        validate_revision_review_batch({'revision_resolutions': []},
                                       list(state['sa_revision_tasks'].values())[:2])


def test_revision_review_failure_keeps_valid_holistic_findings_and_unreviewed_tasks(monkeypatch):
    valid = {'clinical_findings': [], 'detected_violations': [], 'summary': 'Reviewed report'}
    model = AuditModel([valid], claim_judgment(), revision=[[], []])
    graph = install_auditor(monkeypatch, model)
    result = graph.node_evidence_audit(audit_state())
    audit = result['audit_result']
    assert audit['audit_execution_status'] == 'incomplete'
    assert 'duration' in audit['holistic_audit_error']
    assert audit['revision_resolutions'] == []
    assert audit['summary'] == 'Reviewed report'
    assert result['sa_revision_tasks']['primary-oncology-specialist:duration']['status'] == 'awaiting_clinical_review'
    assert audit['audit_request_receipts'][1]['identity_repair_attempted'] is True


def test_transport_failure_does_not_fall_back_to_unstructured_json(monkeypatch):
    graph = install_auditor(monkeypatch, AuditModel([RuntimeError("synthetic transport failure")], claim_judgment()))
    monkeypatch.setattr(graph, "_invoke_llm_with_retry", lambda call, messages, **kwargs: call(messages))
    result = graph.node_evidence_audit(audit_state())
    assert result["audit_result"]["audit_execution_status"] == "incomplete"
    assert "RuntimeError" in result["audit_result"]["holistic_audit_error"]
