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


def test_holistic_prompt_requires_executable_and_clinically_safe_repairs():
    from core.audit_identity import holistic_audit_system_prompt

    prompt = holistic_audit_system_prompt()
    normalized = " ".join(prompt.split())
    assert "executable by its named owner" in normalized
    assert "violations have no owner field" in normalized
    assert "source_core_summary, citation_type, claim_type" in normalized
    assert "active_claim_source_owners" in normalized
    assert "never guess an owner" in normalized
    assert "Use owner=orchestrator only for an executable withdrawal" in normalized
    assert "unknown to N/A" in normalized
    assert "routine reassessment in 2-4 weeks is not a sufficient repair" in normalized
    assert "urgent radiation-oncology and neurosurgical assessment" in normalized
    assert "without a fabricated dose or procedure" in normalized
    assert "separate major source finding" in normalized
    assert "Future deterioration/escalation thresholds cannot substitute" in normalized


def test_holistic_input_excludes_claim_evidence_and_upstream_output_bundles():
    from core.audit_identity import holistic_audit_input
    long_source = "FULL UPSTREAM SOURCE " * 500
    report = {
        "mdt_consensus": "current clinical wording remains",
        "systemic_assessment": {
            "systemic_options": [{
                "option_id": "option-current", "when_to_choose": "CURRENT ELIGIBILITY CONDITION",
                "components": [{"drug_name": "synthetic", "dose_value": 137.5, "dose_unit": "mg"}],
            }],
            "monitoring_and_reassessment": [{"monitoring": "CURRENT MONITORING INSTRUCTION"}],
            "nested_citations": [{
                "claim_id": "nested", "claim": "nested claim", "citation": "nested source",
                "source_core_summary": "NESTED SOURCE MUST STAY OUT",
                "read_request": {"tool_name": "forbidden_read"},
                "tool_args_json": "{\"query\": \"forbidden replay\"}",
            }],
        },
        "pharmacy_assessment": {
            "option_reviews": [{"assessment": "CURRENT PHARMACY SAFETY CONCLUSION"}],
            "limitations": "CURRENT PHARMACY LIMITATION",
        },
        "claim_citations": [{
            "claim_id": "active-1", "claim": "active clinical claim", "citation": "source",
            "source_core_summary": long_source, "verified": True,
            "source_agent": "imaging-specialist",
        }],
    }
    prompt = holistic_audit_input(report, "patient", "temporal")
    assert "current clinical wording remains" in prompt
    assert "active-1" in prompt
    assert '"active_claim_source_owners": {"active-1": "imaging-specialist"}' in prompt
    assert "137.5" in prompt and "CURRENT ELIGIBILITY CONDITION" in prompt
    assert "CURRENT MONITORING INSTRUCTION" in prompt
    assert "CURRENT PHARMACY SAFETY CONCLUSION" in prompt
    assert "CURRENT PHARMACY LIMITATION" in prompt
    assert long_source not in prompt
    assert "NESTED SOURCE MUST STAY OUT" not in prompt
    assert "forbidden replay" not in prompt
    assert "active clinical claim" not in prompt
    assert "latest_source_outputs" not in prompt
    assert "read_request" not in prompt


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
        self.holistic_messages = []

    def with_structured_output(self, schema, include_raw=False):
        model = self

        class Call:
            def invoke(self, messages):
                if schema is HolisticAuditOutput:
                    model.holistic_messages.append(messages)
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


def test_oversized_report_projection_fails_closed_without_model_calls(monkeypatch):
    state = audit_state()
    report = json.loads(state["final_report"])
    report["systemic_assessment"] = {
        "monitoring_and_reassessment": [{"monitoring": "x" * 4001}],
    }
    state["final_report"] = json.dumps(report)
    model = AuditModel([], [])
    graph = install_auditor(monkeypatch, model)

    result = graph.node_evidence_audit(state)

    audit = result["audit_result"]
    assert audit["audit_execution_status"] == "incomplete"
    assert audit["audit_execution_error"] == {
        "kind": "audit_contract", "claim_ids": [],
        "reason": "holistic_projection_invalid",
    }
    assert audit["audit_coverage"]["status"] == "incomplete"
    assert audit["audit_findings"] == [] and audit["clinical_findings"] == []
    assert "incomplete" in audit["summary"]
    assert audit["_python_metrics"]["egr"] is None
    assert audit["_python_metrics"]["support_consistency_rate"] is None
    assert result["egr_score"] is None and result["audit_passed"] is False
    assert result["audit_recovery"] == {"status": "not_required", "attempt": 0}
    assert model.holistic_messages == []
    receipt = audit["audit_request_receipts"][0]
    assert receipt["status"] == "not_invoked_for_invalid_projection"
    assert "ValueError" in receipt["error"]
    gated = graph.node_gate_1({**state, **result})
    assert gated["gate_1_passed"] is False
    assert gated["gate_1_metrics"]["egr"] is None


def test_real_graph_holistic_prompt_excludes_active_claim_source(monkeypatch):
    long_source = "ACTIVE SOURCE " * 500
    state = audit_state()
    report = json.loads(state["final_report"])
    report["claim_citations"][0].update({
        "source_core_summary": long_source,
        "tool_args_json": json.dumps({"query": "replay payload must stay out"}),
    })
    state["final_report"] = json.dumps(report)
    response = {"clinical_findings": [], "detected_violations": [], "summary": "Reviewed."}
    model = AuditModel([response], claim_judgment())
    graph = install_auditor(monkeypatch, model)
    result = graph.node_evidence_audit(state)
    assert result["audit_result"]["audit_execution_status"] == "complete"
    system_prompt = model.holistic_messages[0][0].content
    normalized_system = " ".join(system_prompt.split())
    assert "violations have no owner field" in normalized_system
    assert "without a fabricated dose or procedure" in normalized_system
    assert "separate major source finding" in normalized_system
    prompt = model.holistic_messages[0][-1].content
    assert long_source not in prompt
    assert "replay payload must stay out" not in prompt


def test_unmapped_source_provenance_routes_to_withdrawal_not_fake_source_repair():
    import core.v9_orchestrator_graph as graph

    state = audit_state()
    state.update({
        'run_contract_context': {}, 'gate_1_passed': False, 'revision_count': 0,
        'sa_revision_tasks': {}, 'sa_revision_requests': [],
        'audit_result': {
            'audit_execution_status': 'complete',
            'clinical_findings': [valid_finding(
                kind='report_expression', owner='orchestrator',
                description='The source owner is unavailable; no source edit is authorized.',
                repair_instruction=(
                    'Withdraw the unsupported report claim and dependent prose; preserve the limitation.'),
                semantic_support='unsupported', evidence_ids=['duration'],
            )],
            'detected_violations': [],
        },
    })
    claim = json.loads(state['final_report'])['claim_citations'][0]
    assert 'source_agent' not in claim

    assert graph._source_repair_requests(state) == []
    assert graph.route_after_gate_1(state) == 'node_orchestrator_review'


@pytest.mark.parametrize("field", ["response_by_compartment", "change_reason"])
def test_stop_status_narrative_contradiction_enters_blocking_source_review(monkeypatch, field):
    finding = valid_finding(
        finding_id="stop-status-narrative", kind="source_plan",
        owner="primary-oncology-specialist",
        location=f"systemic_assessment.treatment_history.0.{field}",
        description="Narrative contradicts the structured non-permanent-stop status.",
        repair_instruction="Align the narrative, structured date fields and patient quote.",
    )
    response = {"clinical_findings": [finding], "detected_violations": [],
                "summary": "Stop-status narrative requires source review."}
    graph = install_auditor(monkeypatch, AuditModel([response], claim_judgment()))
    state = audit_state()
    result = graph.node_evidence_audit(state)
    assert result["audit_result"]["audit_execution_status"] == "complete"
    requests = graph._source_repair_requests({**state, **result})
    assert [(row["agent"], row["finding_id"], row["target_field"]) for row in requests] == [(
        "primary-oncology-specialist", "stop-status-narrative",
        f"systemic_assessment.treatment_history.0.{field}",
    )]
    gated = graph.node_gate_1({**state, **result})
    assert graph.route_after_gate_1({
        **state, **result, **gated, "revision_count": 0,
    }) == "node_prepare_quality_repair"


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


def test_real_arbitration_prompt_contains_capability_and_urgent_local_therapy_limits(
        monkeypatch, tmp_path):
    from core.v9_orchestrator_graph import node_orchestrator_failure_arbitration

    llm = Mock()
    structured = Mock()
    structured.invoke.return_value = {
        'failure_stage': 'gate_1', 'action': 'stop',
        'rationale': 'Synthetic prompt-capture decision.',
        'warning_disclosure': '', 'report_revision_instruction': '',
        'revision_requests': [],
    }
    llm.with_structured_output.return_value = structured
    monkeypatch.setattr('core.v9_orchestrator_graph.get_brain_client_langchain', lambda: llm)
    state = audit_state()
    state.update({
        'run_contract_context': {}, 'gate_1_passed': False,
        'sa_revision_tasks': {}, 'sa_revision_requests': [],
        'audit_result': {'audit_execution_status': 'complete', 'clinical_findings': []},
    })
    monkeypatch.chdir(tmp_path)

    result = node_orchestrator_failure_arbitration(state)

    assert result['failure_arbitration_decision']['action'] == 'stop'
    prompt = structured.invoke.call_args.args[0][0].content
    normalized_prompt = ' '.join(prompt.split())
    assert '## Capability-Aware Repair' in prompt
    assert 'do not purchase an unclosable `revise_report`' in normalized_prompt
    assert 'cannot repair those fields or convert source `evidence_level=unknown` to `N/A`' in prompt
    assert 'routine reassessment in 2-4 weeks is not a safe repair' in prompt
    assert 'Do not retain an unsupported claim merely to preserve a claim/REF ID' in prompt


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
    assert "valid-sibling" in audit["summary"] and "SI-001" in audit["summary"]
    assert response["summary"] not in audit["summary"]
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
    assert audit["summary"] == (
        "No material clinical findings or current-action safety violations were returned.")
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
    assert "unsafe-wording" in audit["summary"] and "SI-001" in audit["summary"]
    assert unsafe["summary"] not in audit["summary"]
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
    assert audit['summary'] == (
        'No material clinical findings or current-action safety violations were returned.')
    assert result['sa_revision_tasks']['primary-oncology-specialist:duration']['status'] == 'awaiting_clinical_review'
    assert not any(row.get('batch_id', '').startswith('submitted_revision_review')
                   for row in audit['audit_request_receipts'])


def test_transport_failure_does_not_fall_back_to_unstructured_json(monkeypatch):
    graph = install_auditor(monkeypatch, AuditModel([RuntimeError("synthetic transport failure")], claim_judgment()))
    monkeypatch.setattr(graph, "_invoke_llm_with_retry", lambda call, messages, **kwargs: call(messages))
    result = graph.node_evidence_audit(audit_state())
    assert result["audit_result"]["audit_execution_status"] == "incomplete"
    assert "RuntimeError" in result["audit_result"]["holistic_audit_error"]


def test_holistic_model_contract_has_no_free_text_summary_channel():
    from core.audit_identity import HolisticAuditOutput, validate_holistic_audit_output

    assert 'summary' not in HolisticAuditOutput.model_fields
    response = HolisticAuditOutput.model_validate({
        'clinical_findings': [valid_finding()], 'detected_violations': [],
        'summary': 'Material problem hidden only in prose.',
    })
    assert 'summary' not in response.model_dump()
    validated = validate_holistic_audit_output(response, [])
    assert valid_finding()['finding_id'] in validated['summary']
    assert 'hidden only in prose' not in validated['summary']


def test_material_clinical_findings_close_gate_one_instead_of_passing():
    import core.v9_orchestrator_graph as graph

    metrics = graph._audit_quality_metrics({
        'audit_execution_status': 'complete',
        'clinical_findings': [valid_finding()],
        'detected_violations': [],
        'pass_threshold': True,
        'audit_findings': [claim_judgment()],
    })
    assert metrics['has_material_clinical_findings'] is True
    assert metrics['auditor_passed'] is False
    assert metrics['passed'] is False


def test_direct_claim_audit_requires_short_conclusion_not_repeated_source_text():
    from core.audit_identity import active_claim_batch_system_prompt, audit_claim_batch_prompt

    for prompt in (
            active_claim_batch_system_prompt(),
            audit_claim_batch_prompt({'claim_citations': []}, [], 'patient', 'temporal')):
        assert 'at most 240 characters' in prompt
        assert 'Do not repeat the claim' in prompt or 'Never repeat claim text' in prompt


def test_real_handoff_metrics_close_gate_one_for_clinical_findings(monkeypatch):
    response = {
        'clinical_findings': [valid_finding(severity='minor')],
        'detected_violations': [],
    }
    graph = install_auditor(monkeypatch, AuditModel([response], claim_judgment()))
    state = audit_state()

    result = graph.node_evidence_audit(state)
    audit = result['audit_result']
    assert audit['audit_execution_status'] == 'complete'
    assert audit['_python_metrics']['has_material_clinical_findings'] is True
    assert audit['_python_metrics']['auditor_passed'] is False
    assert result['audit_passed'] is False
    gated = graph.node_gate_1({**state, **result})
    assert gated['gate_1_passed'] is False
    assert gated['gate_1_metrics']['has_material_clinical_findings'] is True


def test_long_audit_comment_does_not_discard_clinical_judgment(monkeypatch):
    from core.audit_identity import validate_batch_judgments

    comment = 'SOURCE TEXT ' * 140
    finding = {**claim_judgment(), 'audit_comments': comment}
    findings = validate_batch_judgments(
        [{'claim_id': 'duration', 'claim': 'clinical claim', 'citation': 'source'}],
        {'audit_findings': [finding]})
    assert len(findings) == 1
    assert findings[0]['audit_comments'] == comment
    assert findings[0]['support_consistency'] is True
    assert findings[0]['revision_action'] == 'preserve'

    graph = install_auditor(monkeypatch, AuditModel(
        [{'clinical_findings': [], 'detected_violations': []}], finding))
    result = graph.node_evidence_audit(audit_state())
    assert result['audit_result']['audit_execution_status'] == 'complete'
    assert result['audit_result']['audit_coverage']['status'] == 'complete'
    batches = result['audit_result']['audit_coverage']['batches']
    assert len(batches) == 1
    assert not batches[0].get('repair_attempted', False)
    assert 'repair_raw_response' not in batches[0]
    assert batches[0]['raw_response']['audit_findings'][0]['audit_comments'] == comment


def test_incomplete_holistic_summary_cannot_claim_empty_review():
    from core.audit_identity import deterministic_holistic_summary

    summary = deterministic_holistic_summary({
        'audit_execution_status': 'incomplete',
        'clinical_findings': [], 'detected_violations': [],
    })
    assert 'incomplete' in summary
    assert 'not clinical approval' in summary
    assert not summary.startswith('No material clinical findings')


def test_late_claim_audit_failure_recomputes_holistic_summary(monkeypatch):
    wrong_claim = {**claim_judgment(), 'claim_id': 'unexpected-claim'}
    graph = install_auditor(monkeypatch, AuditModel([{
        'clinical_findings': [], 'detected_violations': [],
    }], wrong_claim))

    result = graph.node_evidence_audit(audit_state())
    audit = result['audit_result']
    assert audit['audit_execution_status'] == 'incomplete'
    assert audit['audit_coverage']['status'] == 'incomplete'
    assert 'incomplete' in audit['summary']
    assert not audit['summary'].startswith('No material clinical findings')
    assert result['audit_passed'] is False
