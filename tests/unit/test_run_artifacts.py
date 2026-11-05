"""Terminal audit statuses must be inspectable without a report artifact."""
import json

from core.run_artifacts import artifact_checks_passed, public_report_checks, write_execution_checks


def test_missing_parsed_final_report_gets_bounded_unresolved_receipt(tmp_path):
    vals = {
        'run_contract_context': {'evidence_handoff_version': '1.0.0'},
        'gate_1_passed': False, 'gate_2_passed': None, 'gate_3_passed': None,
        'report_execution_receipt': {'status': 'incomplete'},
        'report_request_receipts': [{
            'batch_id': 'orchestrator_final_report', 'status': 'incomplete',
            'response_metadata': {'finish_reason': 'stop', 'tool_call_count': 0},
            'messages': [{'content_sha256': 'a' * 64}, {'content_sha256': 'b' * 64}],
        }],
    }
    path = write_execution_checks(tmp_path, 'isolated-thread', vals)
    checks = json.loads(path.read_text())
    assert checks['final_artifact_status'] == 'unresolved'
    assert checks['clinical_approval'] is False
    assert checks['final_report_present'] is False
    assert checks['execution_reasons'] == ['final_report_structured_execution_incomplete']
    assert checks['report_request_receipts'][0]['response_metadata']['tool_call_count'] == 0
    assert 'messages' not in checks['report_request_receipts'][0]


def test_incomplete_source_review_has_status_even_without_report(tmp_path):
    vals = {
        'run_contract_context': {'evidence_handoff_version': '1.0.0'},
        'audit_result': {
            'submitted_revision_review': {'status': 'incomplete'},
            'submitted_revision_request_receipts': [{
                'batch_id': 'submitted_revision_review_001', 'status': 'incomplete',
                'reviewed_submission_identities': [{'owner': 'owner', 'finding_id': 'f1'}],
            }],
        },
    }
    checks = json.loads(write_execution_checks(tmp_path, 'source-review-thread', vals).read_text())
    assert checks['execution_reasons'] == ['submitted_revision_clinical_review_incomplete']
    assert checks['submitted_revision_review_status'] == 'incomplete'
    assert checks['graph_gates']['gate_3_passed'] is None


def test_final_checks_do_not_copy_model_or_provider_patient_payloads(tmp_path):
    patient_payload = "synthetic demographics and treatment recommendation"
    vals = {
        'run_contract_context': {'evidence_handoff_version': '1.0.0'},
        'report_execution_receipt': {'status': 'incomplete'},
        'report_request_receipts': [{
            'batch_id': 'orchestrator_final_report', 'status': 'incomplete',
            'response_metadata': {'finish_reason': 'stop', 'raw_provider_payload': patient_payload},
            'error_type': 'OutputParserException',
            'error': f'Could not parse: {patient_payload}',
        }],
        'audit_result': {'submitted_revision_request_receipts': [{
            'batch_id': 'submitted_revision_review_001', 'status': 'incomplete',
            'error': patient_payload,
        }]},
    }
    path = write_execution_checks(tmp_path, 'bounded-error-thread', vals)
    text = path.read_text()
    assert patient_payload not in text
    checks = json.loads(text)
    assert checks['report_request_receipts'][0]['error_type'] == 'OutputParserException'
    assert checks['report_request_receipts'][0]['error_diagnostic']['char_count'] > 0
    assert 'raw_provider_payload' not in checks['report_request_receipts'][0]['response_metadata']
    assert checks['submitted_revision_request_receipts'][0]['error_diagnostic']['sha256']


def test_final_artifact_requires_current_execution_and_all_graph_gates():
    report_checks = {
        'schema_valid': True,
        'physical_citation_counts': {'failed': 0},
        'legacy_full_report_rules': {'critical_violations': []},
        'graph_audit_matches_current_draft': True,
        'structured_action_coverage': 'available',
    }
    vals = {
        'gate_1_passed': True, 'gate_2_passed': True, 'gate_3_passed': True,
        'report_execution_receipt': {'status': 'complete'},
        'audit_result': {'audit_execution_status': 'complete',
                         'audited_report_sha256': 'current'},
    }
    report_checks['current_draft_sha256'] = 'current'
    report_checks['report_sha256'] = 'artifact'
    assert artifact_checks_passed(report_checks, vals)
    for change in (
        {'gate_1_passed': False}, {'gate_2_passed': None}, {'gate_3_passed': False},
        {'report_execution_receipt': {'status': 'incomplete'}},
        {'audit_result': {'audit_execution_status': 'incomplete'}},
    ):
        assert not artifact_checks_passed(report_checks, {**vals, **change})


def test_final_artifact_requires_current_submitted_source_review():
    report_checks = {
        'schema_valid': True, 'physical_citation_counts': {'failed': 0},
        'legacy_full_report_rules': {'critical_violations': []},
        'graph_audit_matches_current_draft': True, 'structured_action_coverage': 'available',
        'current_draft_sha256': 'current', 'report_sha256': 'artifact',
    }
    identity = {'owner': 'primary-oncology-specialist', 'finding_id': 'f',
                'checked_output_id': 'new', 'checked_revision': 2}
    vals = {
        'gate_1_passed': True, 'gate_2_passed': True, 'gate_3_passed': True,
        'report_execution_receipt': {'status': 'complete'},
        'sa_revision_tasks': {'primary-oncology-specialist:f': {
            **identity, 'status': 'awaiting_clinical_review'}},
        'audit_result': {'audit_execution_status': 'complete', 'audited_report_sha256': 'current',
                         'submitted_revision_review': {
                             'status': 'complete',
                             'reviewed_submission_identities': [{**identity, 'checked_output_id': 'old',
                                                                  'checked_revision': 1}],
                         }},
    }
    assert not artifact_checks_passed(report_checks, vals)
    vals['audit_result']['submitted_revision_review'] = {'status': 'incomplete'}
    assert not artifact_checks_passed(report_checks, vals)
    vals['sa_revision_tasks']['primary-oncology-specialist:f']['status'] = 'resolved'
    vals['audit_result']['submitted_revision_review'] = {
        'status': 'complete', 'reviewed_submission_identities': [identity],
        'revision_resolutions': [{**identity, 'status': 'resolved'}],
    }
    vals['sa_revision_tasks']['primary-oncology-specialist:f']['clinical_review'] = {
        **identity, 'status': 'resolved'}
    assert artifact_checks_passed(report_checks, vals)


def test_final_artifact_requires_real_current_audit_and_artifact_identity():
    report_checks = {
        'schema_valid': True, 'physical_citation_counts': {'failed': 0},
        'legacy_full_report_rules': {'critical_violations': []},
        'graph_audit_matches_current_draft': True, 'structured_action_coverage': 'available',
        'report_sha256': 'artifact',
    }
    vals = {
        'gate_1_passed': True, 'gate_2_passed': True, 'gate_3_passed': True,
        'report_execution_receipt': {'status': 'complete'},
        'audit_result': {'audit_execution_status': 'complete'},
    }
    assert not artifact_checks_passed(report_checks, vals)


def test_public_final_checks_allowlist_drops_unknown_payloads_and_provider_text(tmp_path):
    patient_payload = 'synthetic patient or provider payload'
    projected = public_report_checks({
        'schema_valid': True, 'unexpected_model_payload': patient_payload,
        'graph_gates': {'gate_1_passed': True},
        'patient_fact_ledger': {'facts': [{'parameter': 'neutrophils',
                                           'declared_status': 'present',
                                           'observed_at': patient_payload}]},
    })
    assert patient_payload not in json.dumps(projected)
    assert 'unexpected_model_payload' not in projected
    assert projected['patient_fact_ledger']['facts'][0]['observed_at_present'] is True
    vals = {
        'run_contract_context': {'evidence_handoff_version': '1.0.0'},
        'report_request_receipts': [{
            'response_metadata': {'model_name': patient_payload, 'response_id': patient_payload},
        }],
    }
    text = write_execution_checks(tmp_path, 'allowlist-thread', vals).read_text()
    assert patient_payload not in text
    receipt = json.loads(text)['report_request_receipts'][0]
    assert receipt['response_metadata']['model_name_sha256']
    assert receipt['response_metadata']['response_id_sha256']


def test_report_checks_preserve_verdicts_without_patient_quotes_or_schema_payload():
    patient_quote = "synthetic-neutrophil-patient-value"
    projected = public_report_checks({
        'schema_valid': False, 'schema_error': patient_quote,
        'patient_fact_ledger': {'record_sha256': 'abc', 'facts': [{
            'parameter': 'neutrophils', 'source_quote': patient_quote,
            'quote_matches_record': True, 'declared_status': 'current',
        }]},
        'legacy_full_report_rules': {'passed': False, 'critical_violations': [
            {'rule_id': 'SI-001', 'description': patient_quote}]},
    })
    text = json.dumps(projected)
    assert patient_quote not in text
    assert projected['schema_error_present'] is True
    assert projected['legacy_full_report_rules']['critical_violations'] == ['SI-001']
    assert projected['patient_fact_ledger']['facts'][0]['parameter'] == 'neutrophils'
    assert projected['patient_fact_ledger']['facts'][0]['quote_matches_record'] is True


def test_no_report_evidence_audit_never_invokes_holistic_model(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from core.evidence_policy import validate_context
    monkeypatch.setattr(graph, 'get_sa_config', lambda *args, **kwargs: (
        _ for _ in ()).throw(AssertionError('No report means no auditor invocation')))
    result = graph.node_evidence_audit({
        'run_contract_context': validate_context({
            'pharmacy_review_v1': True, 'evidence_handoff_version': '1.0.0'}),
        'final_report': None, 'patient_input': 'synthetic',
    })
    assert result['audit_result']['audit_execution_status'] == 'incomplete'
    assert result['audit_result']['audit_findings'] == []
    assert result['audit_result']['evidence_grounding_rate'] is None
