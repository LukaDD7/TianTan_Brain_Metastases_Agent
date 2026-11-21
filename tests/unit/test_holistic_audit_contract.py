"""Holistic audit has exact repair identities, not just syntactically valid JSON."""
import json
from unittest.mock import Mock

import pytest

from langgraph.graph import END

from core.audit_identity import (
    HolisticAuditOutput, validate_holistic_audit_output,
    validate_revision_review_batch,
)


def task():
    return {"owner": "primary-oncology-specialist", "finding_id": "duration",
            "status": "awaiting_clinical_review", "checked_revision": 2,
            "checked_output_id": "output-2", "attempts": 1,
            "required_action": "Preserve the matched endpoint comparison.",
            "acceptance_checks": []}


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


def test_persistent_mechanical_finding_cannot_be_semantically_resolved():
    mechanical = {**task(), "closure_policy": "mechanical_absence",
                  "current_workflow_finding_present": True}
    with pytest.raises(ValueError, match="mechanical-absence"):
        validate_revision_review_batch({'revision_resolutions': [resolution("resolved")]}, [mechanical])
    clinical = {**task(), "closure_policy": "clinical_review",
                "current_workflow_finding_present": True}
    rows = validate_revision_review_batch({'revision_resolutions': [resolution("resolved")]}, [clinical])
    assert rows[0]["status"] == "resolved"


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
                    parsed = {"audit_findings": (
                        model.claim if isinstance(model.claim, list) else [model.claim])}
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


def valid_finding(**updates):
    row = {
        "finding_id": "duration-limit", "kind": "report_expression",
        "owner": "orchestrator", "severity": "major",
        "location": "primary_tumor_assessment.duration_comparison",
        "description": "Population median is not an individual stopping date.",
        "repair_instruction": "Keep the individual observation separate from PFS and DOR.",
        "semantic_support": "partial", "patient_applicability": "extrapolated",
        "option_ids": [], "evidence_ids": [],
    }
    return {**row, **updates}


def valid_violation():
    return {
        "rule_id": "SI-001", "rule_name": "KRAS_anti_EGFR_prohibition",
        "severity": "critical", "description": "Current action violates the invariant.",
        "remediation": "Remove the contraindicated action.",
        "clinical_reason": "The current recommendation conflicts with this patient's record.",
    }


def test_transport_schema_exposes_complete_holistic_contract():
    schema = HolisticAuditOutput.model_json_schema()
    finding = schema["$defs"]["ClinicalAuditFinding"]
    assert set(("finding_id", "kind", "owner", "location", "description",
                "repair_instruction", "semantic_support", "patient_applicability")
               ).issubset(finding["required"])
    assert schema["$defs"]["HolisticSafetyViolation"]["required"] == [
        "rule_id", "rule_name", "severity", "description", "remediation", "clinical_reason"]
    assert set(schema["$defs"]["HolisticSafetyViolation"]["properties"]["severity"]["enum"]) == {
        "critical", "major", "minor"}


def test_incomplete_audit_cannot_authorize_source_or_report_repair():
    from core.v9_orchestrator_graph import (
        _infer_failure_stage, _source_repair_requests, route_after_gate_1,
    )
    state = {
        'run_contract_context': {'pharmacy_review_v1': True,
                                 'evidence_handoff_version': '1.0.0'},
        'final_report': json.dumps({'claim_citations': []}),
        'audit_result': {
            'audit_execution_status': 'incomplete',
            'clinical_findings': [valid_finding()],
        },
        'gate_1_passed': False,
    }
    assert _source_repair_requests(state) == []
    assert _infer_failure_stage(state) == 'gate_1'
    assert route_after_gate_1(state) == 'node_orchestrator_failure_arbitration'


def test_no_report_execution_failure_cannot_be_relabelled_as_inline_or_gate_3():
    from core.v9_orchestrator_graph import _infer_failure_stage, route_after_inline_citation_audit
    state = {
        'final_report': None,
        'report_execution_receipt': {'status': 'incomplete'},
        'gate_1_passed': False, 'gate_3_passed': False,
        'inline_citation_audit_passed': False,
        'inline_citation_audit_status': 'fatal_structure_issue',
    }
    assert _infer_failure_stage(state) == 'report_execution'
    assert route_after_inline_citation_audit(state) == 'node_orchestrator_failure_arbitration'


def test_retryable_missing_report_retries_once_without_an_arbitration_llm(monkeypatch):
    from core.v9_orchestrator_graph import (
        node_orchestrator_failure_arbitration, route_after_failure_arbitration,
    )
    llm = Mock()
    monkeypatch.setattr('core.v9_orchestrator_graph.get_brain_client_langchain', llm)
    state = {
        'final_report': None,
        'report_execution_receipt': {
            'status': 'incomplete', 'error_kind': 'structured_report_transport_failure',
            'error_type': 'RuntimeError', 'retryable': True,
            'request_id': 'orchestrator_final_report:1', 'transport_retry_attempt': 0,
        },
        'gate_1_passed': False,
    }
    first = node_orchestrator_failure_arbitration(state)
    assert first['failure_arbitration_decision'] == {
        'failure_stage': 'report_execution', 'action': 'revise_report',
        'request_id': 'orchestrator_final_report:1', 'transport_retry_attempt': 1,
        'rationale': 'Retry structured report execution once after a transient transport failure.',
        'warning_disclosure': '', 'report_revision_instruction': '', 'revision_requests': [],
    }
    assert route_after_failure_arbitration({**state, **first}) == 'node_orchestrator_review'
    llm.assert_not_called()

    second = node_orchestrator_failure_arbitration({**state, **first})
    assert second['failure_arbitration_decision']['action'] == 'stop'
    assert second['failure_arbitration_stage_counts'] == {'report_execution': 2}
    assert route_after_failure_arbitration({**state, **second}) == END
    assert route_after_failure_arbitration({
        **state, **first,
        'failure_arbitration_decision': {**first['failure_arbitration_decision'],
                                         'request_id': 'orchestrator_final_report:other'},
    }) == END
    llm.assert_not_called()


def test_report_contract_recovery_precedes_exhausted_sa_budget(monkeypatch):
    from core.v9_orchestrator_graph import (
        node_orchestrator_failure_arbitration, route_after_failure_arbitration,
    )
    llm = Mock(side_effect=AssertionError('Report execution recovery needs no arbitration LLM'))
    monkeypatch.setattr('core.v9_orchestrator_graph.get_brain_client_langchain', llm)
    state = {
        'final_report': None,
        'report_execution_receipt': {
            'status': 'incomplete', 'error_kind': 'structured_report_contract_failure',
            'error_type': 'ValidationError', 'retryable': True,
            'request_id': 'orchestrator_final_report:2', 'transport_retry_attempt': 0,
            'entry_retry_authorized': False,
        },
        'sa_revision_count': 3, 'sa_base_revision_count': 2,
        'sa_reviewed_revision_count': 1, 'sa_preflight_revision_count': 0,
        'sa_revision_requests': [], 'sa_revision_tasks': {}, 'sa_outputs': [],
        'gate_1_passed': False,
    }
    first = node_orchestrator_failure_arbitration(state)
    decision = first['failure_arbitration_decision']
    assert decision['failure_stage'] == 'report_execution'
    assert decision['action'] == 'revise_report'
    assert decision['request_id'] == 'orchestrator_final_report:2'
    assert decision['transport_retry_attempt'] == 1
    assert first['sa_revision_requests'] == []
    assert route_after_failure_arbitration({**state, **first}) == 'node_orchestrator_review'

    failed_retry = {
        **state, **first,
        'report_execution_receipt': {
            **state['report_execution_receipt'], 'transport_retry_attempt': 1,
            'entry_retry_authorized': True,
        },
    }
    second = node_orchestrator_failure_arbitration(failed_retry)
    assert second['failure_arbitration_decision']['action'] == 'stop'
    assert second['failure_arbitration_decision']['failure_stage'] == 'report_execution'
    assert route_after_failure_arbitration({**failed_retry, **second}) == END
    llm.assert_not_called()


@pytest.mark.parametrize('receipt', [
    {'error_kind': 'structured_report_parse_failure', 'error_type': 'ValueError'},
    {'error_kind': 'structured_report_transport_failure', 'error_type': 'AuthenticationError'},
    {'error_kind': 'missing_structured_report', 'error_type': 'OutputParserException'},
])
def test_nonretryable_or_stopped_missing_report_never_continues_without_content(monkeypatch, receipt):
    from core.v9_orchestrator_graph import (
        node_orchestrator_failure_arbitration, route_after_failure_arbitration,
    )
    state = {'final_report': None, 'gate_1_passed': False,
             'report_execution_receipt': {'status': 'incomplete', **receipt}}
    llm = Mock(side_effect=AssertionError('No report means no clinical arbitration LLM'))
    monkeypatch.setattr('core.v9_orchestrator_graph.get_brain_client_langchain', llm)
    decision = node_orchestrator_failure_arbitration(state)
    assert decision['failure_arbitration_decision']['action'] == 'stop'
    assert decision['failure_arbitration_decision']['failure_stage'] == 'report_execution'
    assert route_after_failure_arbitration({**state, **decision}) == END
    llm.assert_not_called()

    for decision in (
        {'failure_stage': 'gate_1', 'action': 'stop'},
        {'failure_stage': 'gate_1', 'action': 'continue_with_warnings'},
        {'failure_stage': 'gate_1', 'action': 'revise_report'},
        {'failure_stage': 'gate_3', 'action': 'continue_with_warnings'},
    ):
        assert route_after_failure_arbitration({
            **state, 'failure_arbitration_decision': decision}) == END


def test_arbitration_transport_failure_cannot_continue_a_missing_report(monkeypatch):
    from core.v9_orchestrator_graph import node_orchestrator_failure_arbitration
    llm = Mock()
    llm.with_structured_output.return_value.invoke.side_effect = RuntimeError(
        'APIConnectionError: Connection error.')
    monkeypatch.setattr('core.v9_orchestrator_graph.get_brain_client_langchain', lambda: llm)
    monkeypatch.setattr('core.v9_orchestrator_graph.time.sleep', lambda _: None)
    result = node_orchestrator_failure_arbitration({
        'final_report': None, 'gate_1_passed': False,
        'report_execution_receipt': {'status': 'incomplete',
                                     'error_kind': 'missing_structured_report'},
    })
    assert result['failure_arbitration_decision']['action'] == 'stop'
    assert result['failure_arbitration_warning'] == ''


def test_failed_rewrite_can_retry_after_an_unrelated_new_failure():
    from core.v9_orchestrator_graph import node_orchestrator_failure_arbitration
    result = node_orchestrator_failure_arbitration({
        'final_report': None, 'gate_1_passed': False,
        'report_execution_receipt': {'status': 'incomplete',
                                     'error_kind': 'structured_report_transport_failure',
                                     'error_type': 'RuntimeError', 'retryable': True,
                                     'request_id': 'orchestrator_final_report:1'},
        'failure_arbitration_stage_counts': {'inline_citation_audit': 1},
    })
    assert result['failure_arbitration_decision']['action'] == 'revise_report'


def test_legacy_or_forged_missing_request_id_cannot_authorize_retry(monkeypatch):
    from core.v9_orchestrator_graph import (
        _report_execution_retry_authorized, node_orchestrator_failure_arbitration,
        route_after_failure_arbitration,
    )
    llm = Mock(side_effect=AssertionError('No clinical arbitration for legacy execution'))
    monkeypatch.setattr('core.v9_orchestrator_graph.get_brain_client_langchain', llm)
    state = {
        'final_report': None, 'gate_1_passed': False,
        'report_execution_receipt': {
            'status': 'incomplete', 'error_kind': 'structured_report_transport_failure',
            'error_type': 'RuntimeError', 'retryable': True,
        },
    }
    decision = node_orchestrator_failure_arbitration(state)
    assert decision['failure_arbitration_decision']['action'] == 'stop'
    assert route_after_failure_arbitration({**state, **decision}) == END
    for request_id in (None, '', 1):
        forged = {'failure_stage': 'report_execution', 'action': 'revise_report',
                  'request_id': request_id, 'transport_retry_attempt': 1}
        injected = {**state, 'failure_arbitration_decision': forged}
        assert _report_execution_retry_authorized(injected, injected['report_execution_receipt']) is False
        assert route_after_failure_arbitration(injected) == END
    llm.assert_not_called()


def test_consumed_transport_authorization_cannot_rewrite_successful_report():
    from core.v9_orchestrator_graph import (
        _report_execution_retry_pending, route_after_failure_arbitration,
    )
    execution = {'status': 'complete', 'request_id': 'orchestrator_final_report:2',
                 'transport_retry_attempt': 1}
    state = {
        'final_report': json.dumps({'claim_citations': []}),
        'report_execution_receipt': execution,
        'failure_arbitration_decision': {
            'failure_stage': 'report_execution', 'action': 'revise_report',
            'request_id': execution['request_id'], 'transport_retry_attempt': 1,
        },
    }
    assert _report_execution_retry_pending(state, execution) is False
    assert route_after_failure_arbitration(state) == END


@pytest.mark.parametrize('final_report,execution,decision', [
    (None, {'status': 'complete'}, {'failure_stage': 'gate_2', 'action': 'continue_with_warnings'}),
    ('stale prior report', None, {'failure_stage': 'gate_2', 'action': 'continue_with_warnings'}),
])
def test_missing_current_report_cannot_follow_stale_gate_admission(final_report, execution, decision):
    from core.v9_orchestrator_graph import route_after_failure_arbitration
    state = {'final_report': final_report, 'gate_2_passed': False,
             'failure_arbitration_decision': decision}
    if execution is not None:
        state['report_execution_receipt'] = execution
    assert route_after_failure_arbitration(state) == END


def test_blank_findings_and_unknown_safety_severity_cannot_mark_audit_complete():
    from pydantic import ValidationError
    for field in ("finding_id", "location", "description", "repair_instruction"):
        with pytest.raises(ValidationError):
            HolisticAuditOutput(clinical_findings=[valid_finding(**{field: ""})])
    with pytest.raises(ValidationError):
        HolisticAuditOutput(detected_violations=[valid_violation() | {"severity": "not-critical"}])


def test_legacy_auditor_transport_keeps_its_existing_safety_contract():
    from schemas.v6_expert_schemas import AuditorOutput
    output = AuditorOutput.model_validate({
        "reasoning": "Legacy direct audit",
        "evidence_grounding_rate": 0.0,
        "support_consistency_rate": 0.0,
        "audit_findings": [], "pass_threshold": False,
        "revision_suggestions": "Complete safety review",
        "detected_violations": [{
            "rule_id": "SI-001", "rule_name": "legacy", "severity": "critical",
            "description": "legacy", "remediation": "legacy", "clinical_reason": "",
        }],
    })
    assert output.detected_violations[0].clinical_reason == ""


def test_repeated_blank_location_preserves_sibling_but_never_the_blank_row(monkeypatch):
    bad = {"clinical_findings": [valid_finding(location=""), valid_finding(finding_id="valid")],
           "detected_violations": [], "summary": "Blank location is not a valid finding."}
    graph = install_auditor(monkeypatch, AuditModel([bad, bad], claim_judgment()))
    result = graph.node_evidence_audit(audit_state())
    assert result["audit_result"]["audit_execution_status"] == "incomplete"
    assert [row["finding_id"] for row in result["audit_result"]["clinical_findings"]] == ["valid"]


def test_missing_location_repair_restates_every_required_field(monkeypatch):
    bad = {"clinical_findings": [{key: value for key, value in valid_finding().items()
                                  if key != "location"}],
           "detected_violations": [], "summary": "Location missing"}
    fixed = {"clinical_findings": [valid_finding()], "detected_violations": [],
             "summary": "Complete finding location"}
    graph = install_auditor(monkeypatch, AuditModel([bad, fixed], claim_judgment()))
    result = graph.node_evidence_audit(audit_state())
    audit = result["audit_result"]
    assert audit["audit_execution_status"] == "complete"
    assert audit["clinical_findings"][0]["location"].startswith("primary_tumor_assessment")
    receipt = audit["audit_request_receipts"][0]
    repair = receipt["repair_messages"][0]["content"]
    assert "BOUNDED REVISION-IDENTITY REPAIR" in repair
    for field in ("finding_id", "kind", "owner", "severity", "location", "description",
                  "repair_instruction", "semantic_support", "patient_applicability"):
        assert field in repair
    assert "exact current-report module, field, option ID or claim ID" in repair
    assert receipt["identity_repair_attempted"] is True


def test_repeated_missing_location_preserves_valid_siblings_without_closure(monkeypatch):
    response = {
        "clinical_findings": [
            {key: value for key, value in valid_finding(finding_id="missing-location").items()
             if key != "location"},
            valid_finding(finding_id="valid-sibling"),
        ],
        "detected_violations": [valid_violation()],
        "summary": "One malformed finding does not erase the valid safety evidence.",
    }
    graph = install_auditor(monkeypatch, AuditModel([response, response], claim_judgment()))
    result = graph.node_evidence_audit(audit_state())
    audit = result["audit_result"]
    assert audit["audit_execution_status"] == "incomplete"
    assert [row["finding_id"] for row in audit["clinical_findings"]] == ["valid-sibling"]
    assert audit["detected_violations"][0]["rule_id"] == "SI-001"
    assert audit["summary"] == response["summary"]
    assert audit["_python_metrics"]["egr"] is None
    assert result["sa_revision_tasks"]["primary-oncology-specialist:duration"]["status"] == "awaiting_clinical_review"
    errors = audit["audit_request_receipts"][0]["preserved_semantic_row_errors"]
    assert errors[0]["index"] == 0 and "location" in errors[0]["error"]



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
    assert audit["audit_request_receipts"][0]["repair_scope"] == "complete_clinical_and_safety_contract"
    holistic_receipt = audit["audit_request_receipts"][0]
    assert "direct structured-output call" in holistic_receipt["messages"][0]["content"]
    assert "Do not invent revision_resolutions" in holistic_receipt["messages"][0]["content"]
    assert holistic_receipt["messages"][0]["content"] != "audit"
    assert holistic_receipt["repair_response_metadata"]["finish_reason"] == "tool_calls"
    repair_receipt = audit["audit_request_receipts"][1]
    assert repair_receipt["batch_id"] == "active_claims_001"
    assert "AUTHORITATIVE ACTIVE-CLAIM BATCH" in repair_receipt["messages"][1]["content"]
    assert repair_receipt["response_metadata"]["finish_reason"] == "tool_calls"
    assert repair_receipt["response_metadata"]["token_usage"]["output_tokens"] == 20
    assert repair_receipt["response_metadata"]["tool_call_count"] == 1
    # Source submissions have their own graph node, not a duplicate report-audit call.
    assert not any(row.get('batch_id', '').startswith('submitted_revision_review')
                   for row in audit['audit_request_receipts'])
    row = result["sa_revision_tasks"]["primary-oncology-specialist:duration"]
    assert row["status"] == "awaiting_clinical_review"
    assert row.get("clinical_review") is None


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
        "detected_violations": [valid_violation()],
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
    # Force a small deterministic budget: all tasks remain, but no prefix is
    # silently mistaken for a complete ordered review.
    from core.audit_identity import REVIEW_IDENTITY_REPAIR_SUFFIX, revision_review_prompt
    all_rows = list(state['sa_revision_tasks'].values())
    single_size = max(len(revision_review_prompt(revision_review_input(state['sa_outputs'], [task])[0]))
                      for task in all_rows)
    monkeypatch.setattr('core.audit_identity.MAX_SUBMITTED_REVIEW_BATCH_CHARS',
                        single_size + len(REVIEW_IDENTITY_REPAIR_SUFFIX) + 1)
    batches = revision_review_input(state['sa_outputs'], list(state['sa_revision_tasks'].values()))
    assert len(batches) >= 2
    from core.audit_identity import submitted_review_identity
    assert [submitted_review_identity(task) for batch in batches for task in batch['tasks']] == [
        submitted_review_identity(task) for task in state['sa_revision_tasks'].values()]
    assert all('attempts' in task for batch in batches for task in batch['tasks'])
    with pytest.raises(ValueError, match='exact ordered task identities'):
        validate_revision_review_batch({'revision_resolutions': []},
                                       list(state['sa_revision_tasks'].values())[:2])


def test_revision_review_failure_keeps_valid_holistic_findings_and_unreviewed_tasks(monkeypatch):
    valid = {'clinical_findings': [], 'detected_violations': [], 'summary': 'Reviewed report'}
    model = AuditModel([valid], claim_judgment(), revision=[[], []])
    graph = install_auditor(monkeypatch, model)
    result = graph.node_evidence_audit(audit_state())
    audit = result['audit_result']
    assert audit['audit_execution_status'] == 'complete'
    assert 'holistic_audit_error' not in audit
    assert audit['revision_resolutions'] == []
    assert audit['summary'] == 'Reviewed report'
    assert result['sa_revision_tasks']['primary-oncology-specialist:duration']['status'] == 'awaiting_clinical_review'
    assert not any(row.get('batch_id', '').startswith('submitted_revision_review')
                   for row in audit['audit_request_receipts'])


def test_transport_failure_does_not_fall_back_to_unstructured_json(monkeypatch):
    graph = install_auditor(monkeypatch, AuditModel([RuntimeError("synthetic transport failure")], claim_judgment()))
    monkeypatch.setattr(graph, "_invoke_llm_with_retry", lambda call, messages, **kwargs: call(messages))
    result = graph.node_evidence_audit(audit_state())
    assert result["audit_result"]["audit_execution_status"] == "incomplete"
    assert "RuntimeError" in result["audit_result"]["holistic_audit_error"]
