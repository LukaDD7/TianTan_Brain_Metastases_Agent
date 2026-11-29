"""Terminal audit statuses must be inspectable without a report artifact."""
import json
import hashlib

from core.run_artifacts import (
    artifact_checks_passed,
    public_report_checks,
    report_source_is_current,
    source_output_identities,
    terminal_execution_reasons,
    terminal_exit_code,
    write_execution_checks,
    write_terminal_artifacts,
)


def test_terminal_process_succeeds_only_when_a_current_report_is_published():
    assert terminal_exit_code({'published': True}) == 0
    assert terminal_exit_code({'published': False}) == 2
    assert terminal_exit_code({}) == 2


def test_missing_parsed_final_report_gets_bounded_unresolved_receipt(tmp_path):
    vals = {
        'run_contract_context': {'evidence_handoff_version': '1.0.0'},
        'gate_1_passed': False, 'gate_2_passed': None, 'gate_3_passed': None,
        'report_execution_receipt': {
            'status': 'incomplete', 'request_id': 'orchestrator_final_report:2',
            'transport_retry_attempt': 1},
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
    assert checks['final_report_request_id'] == 'orchestrator_final_report:2'
    assert checks['report_transport_retry_attempts'] == 1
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


def test_complete_negative_source_review_marks_old_synthesis_stale_without_patient_text(tmp_path):
    identity = {'owner': 'primary-oncology-specialist', 'finding_id': 'repair-1',
                'checked_output_id': 'new-output', 'checked_revision': 2}
    vals = {
        'run_contract_context': {'evidence_handoff_version': '1.0.0'},
        '_latest_checkpoint_config': {'configurable': {'checkpoint_id': 'terminal-checkpoint'}},
        'final_report': '{"mdt_consensus":"sensitive patient text"}',
        'report_execution_receipt': {
            'status': 'complete',
            'source_output_identities': [{'owner': identity['owner'], 'output_id': 'old-output',
                                           'source_revision': 1}],
        },
        'sa_outputs': [{'agent': identity['owner'], 'output_id': 'new-output',
                        'source_revision': 2, 'status': 'success',
                        'extraction_method': 'structured_response',
                        'output': {'assessment': 'synthetic'}}],
        'sa_revision_tasks': {'primary-oncology-specialist:repair-1': {
            **identity, 'status': 'unresolved', 'description': 'sensitive patient text'}},
        'audit_result': {
            'audit_execution_status': 'complete', 'audited_report_sha256': 'old-audit',
            'submitted_revision_review': {'status': 'complete',
                                          'reviewed_submission_identities': [identity]},
        },
        'gate_1_passed': False, 'gate_2_passed': None, 'gate_3_passed': None,
    }
    assert not report_source_is_current(vals)
    reasons = terminal_execution_reasons(vals)
    assert 'submitted_revision_unresolved' in reasons
    assert 'stale_pre_repair_synthesis' in reasons
    assert 'current_report_audit_incomplete' not in reasons
    assert 'pre_repair_synthesis_not_current_final' not in reasons
    text = write_execution_checks(tmp_path, 'stale-thread', vals).read_text()
    assert 'sensitive patient text' not in text
    checks = json.loads(text)
    assert checks['latest_checkpoint_id'] == 'terminal-checkpoint'
    assert checks['source_revision_task_counts'] == {
        'total': 1, 'open': 1, 'resolved': 0, 'by_status': {'unresolved': 1}}
    assert checks['submitted_revision_unresolved_identities'] == [{
        'owner': identity['owner'], 'finding_id': 'repair-1',
        'status': 'unresolved', 'checked_revision': 2}]
    assert checks['report_source_snapshot_present'] is True
    assert checks['report_source_snapshot_current'] is False
    assert checks['pre_repair_draft_sha256']
    assert checks['report_source_output_identities'] != checks['current_source_output_identities']
    assert not artifact_checks_passed({'schema_valid': True,
        'physical_citation_counts': {'failed': 0},
        'legacy_full_report_rules': {'critical_violations': []},
        'structured_action_coverage': 'available',
        'graph_audit_matches_current_draft': True,
        'current_draft_sha256': 'old-audit', 'report_sha256': 'old-artifact'}, vals)


def test_current_source_identities_do_not_depend_on_parallel_output_order():
    left = [{'agent': 'imaging-specialist', 'output_id': 'image-0', 'source_revision': 0},
            {'agent': 'primary-oncology-specialist', 'output_id': 'onc-1', 'source_revision': 1}]
    right = [{'agent': 'primary-oncology-specialist', 'output_id': 'onc-1', 'source_revision': 1},
             {'agent': 'imaging-specialist', 'output_id': 'image-0', 'source_revision': 0}]
    assert source_output_identities(left) == source_output_identities(right)


def test_current_three_gate_report_metadata_is_not_downgraded_without_execution_defect():
    from core.v9_orchestrator_graph import _build_report_metadata
    from core.evidence_policy import evidence_context
    vals = {
        'run_contract_context': {'evidence_handoff_version': '1.0.0'},
        'final_report': '{}', 'gate_1_passed': True, 'gate_2_passed': True, 'gate_3_passed': True,
        'inline_citation_audit_passed': True,
        'report_execution_receipt': {'status': 'complete'},
        'audit_result': {'audit_execution_status': 'complete'},
    }
    with evidence_context(vals['run_contract_context']):
        assert _build_report_metadata(vals)['completion_status'] == 'gates_passed'


def test_current_report_writer_preserves_bounded_checks_and_source_identity(tmp_path, monkeypatch):
    import hashlib
    import skills.evidence_reliability.scripts.report as report_checks_module
    import skills.universal_bm_mdt_skill.scripts.format_report as formatter
    source = [{'agent': 'primary-oncology-specialist', 'output_id': 'onc-1', 'source_revision': 1,
               'status': 'success', 'extraction_method': 'structured_response',
               'output': {'assessment': 'synthetic'}}]
    vals = {
        'run_contract_context': {'evidence_handoff_version': '1.0.0'},
        'final_report': json.dumps({'patient_summary': {}, 'claim_citations': []}),
        'report_execution_receipt': {'status': 'complete',
                                     'source_output_identities': source_output_identities(source)},
        'sa_outputs': source, 'gate_1_passed': True, 'gate_2_passed': True, 'gate_3_passed': True,
        'inline_citation_audit_passed': True,
        'audit_result': {'audit_execution_status': 'complete', 'audited_report_sha256': 'current'},
    }
    monkeypatch.setattr(report_checks_module, 'final_report_checks', lambda *args: {
        'check_version': '1.0.0', 'schema_valid': True, 'physical_citation_counts': {'failed': 0},
        'legacy_full_report_rules': {'critical_violations': []},
        'structured_action_rules': {}, 'structured_action_coverage': 'available',
        'patient_fact_ledger': {'facts': []},
    })
    monkeypatch.setattr(formatter, 'generate_markdown_report', lambda **kwargs: '# synthetic current report')
    monkeypatch.setattr(formatter, 'generate_html_report', lambda **kwargs: '<html>synthetic current report</html>')
    report_raw = json.loads(vals['final_report'])
    report_raw['patient_summary'] = {'patient_id': 'synthetic', 'patient_visit_label': 'independent_case'}
    vals['final_report'] = json.dumps(report_raw)
    vals['audit_result']['audited_report_sha256'] = hashlib.sha256(vals['final_report'].encode()).hexdigest()
    result = write_terminal_artifacts(tmp_path, 'current-thread', vals, latest_checkpoint_id='current-checkpoint')
    assert result['published'] is True
    assert result['completion_status'] == 'gates_passed'
    assert result['report_md_path'].read_text() == '# synthetic current report'
    checks = json.loads(result['checks_path'].read_text())
    assert checks['final_artifact_status'] == 'checks_passed'
    assert checks['latest_checkpoint_id'] == 'current-checkpoint'
    assert checks['report_source_snapshot_current'] is True
    assert checks['execution_reasons'] == []
    assert checks['report_sha256'] == hashlib.sha256(result['report_json_path'].read_bytes()).hexdigest()
    assert checks['schema_valid'] is True


def test_legacy_complete_report_does_not_require_v1_audit_execution_field():
    vals = {
        'final_report': '{}', 'gate_1_passed': True, 'gate_2_passed': True,
        'gate_3_passed': True, 'report_execution_receipt': {'status': 'complete'},
        'audit_result': {'evidence_grounding_rate': 1.0, 'support_consistency_rate': 1.0},
    }
    assert terminal_execution_reasons(vals) == []


def test_stale_synthesis_cli_does_not_publish_report_or_mix_new_sa_outputs(tmp_path, monkeypatch, capsys):
    """Run the real terminal writer on a frozen state, without a graph/LLM call."""
    report = {'patient_summary': {}, 'claim_citations': []}
    vals = {
        'run_contract_context': {'evidence_handoff_version': '1.0.0'},
        'final_report': json.dumps(report), 'patient_input': 'synthetic record',
        'gate_1_passed': False, 'gate_2_passed': True, 'gate_3_passed': None,
        'report_execution_receipt': {'status': 'complete'},
        'audit_result': {'audit_execution_status': 'complete',
                         'submitted_revision_review': {'status': 'complete'}},
    }
    result = write_terminal_artifacts(
        tmp_path, 'frozen-terminal', vals, latest_checkpoint_id='frozen-terminal')
    assert result['published'] is False
    assert result['completion_status'] == 'stale_pre_repair_draft'
    assert result['checks_path'].is_file()
    assert not (tmp_path / 'frozen-terminal' / 'report.json').exists()
    assert not (tmp_path / 'frozen-terminal' / 'report.md').exists()
    assert not (tmp_path / 'frozen-terminal' / 'report.html').exists()
    checks = json.loads(result['checks_path'].read_text())
    assert checks['latest_checkpoint_id'] == 'frozen-terminal'
    assert checks['execution_reasons'] == ['pre_repair_synthesis_not_current_final']
    output = capsys.readouterr().out
    assert 'STALE PRE-REPAIR DRAFT' in output
    assert 'Saved structured JSON report' not in output

def test_gate1_passed_with_unexecuted_gate2_saves_research_report(tmp_path, monkeypatch):
    from skills.evidence_reliability.scripts import report as report_checks_module
    from skills.universal_bm_mdt_skill.scripts import format_report as formatter
    monkeypatch.setattr(report_checks_module, 'final_report_checks', lambda *args: {
        'schema_valid': True, 'physical_citation_counts': {'failed': 0},
        'legacy_full_report_rules': {'critical_violations': []},
        'structured_action_coverage': 'available'})
    monkeypatch.setattr(formatter, 'generate_markdown_report', lambda **kwargs: '# gate 1 passed research report')
    monkeypatch.setattr(formatter, 'generate_html_report', lambda **kwargs: '<html>research-only</html>')
    report = {'report_metadata': {}, 'patient_summary': {}, 'claim_citations': []}
    vals = {
        'run_contract_context': {'evidence_handoff_version': '1.0.0'},
        'final_report': json.dumps(report), 'patient_input': 'synthetic record',
        'gate_1_passed': True, 'gate_2_passed': None, 'gate_3_passed': None,
        'report_execution_receipt': {'status': 'complete'},
        'audit_result': {'audit_execution_status': 'complete',
                         'audited_report_sha256': 'current'},
    }
    vals['audit_result']['audited_report_sha256'] = hashlib.sha256(vals['final_report'].encode()).hexdigest()
    result = write_terminal_artifacts(tmp_path, 'gate1-passed-research', vals)
    assert result['published'] is True
    assert result['completion_status'] == 'research_report_saved_with_unresolved_gates'
    checks = json.loads(result['checks_path'].read_text())
    assert checks['graph_gates']['gate_1_passed'] is True
    assert checks['clinical_approval'] is False
    assert checks['final_artifact_status'] == 'unresolved'


def test_completed_gate1_failure_saves_research_report_without_approval(tmp_path, monkeypatch):
    from skills.evidence_reliability.scripts import report as report_checks_module
    from skills.universal_bm_mdt_skill.scripts import format_report as formatter
    monkeypatch.setattr(report_checks_module, 'final_report_checks', lambda *args: {
        'schema_valid': True, 'physical_citation_counts': {'failed': 0},
        'legacy_full_report_rules': {'critical_violations': []},
        'structured_action_coverage': 'available'})
    monkeypatch.setattr(formatter, 'generate_markdown_report', lambda **kwargs: '# research-only report')
    monkeypatch.setattr(formatter, 'generate_html_report', lambda **kwargs: '<html>research-only</html>')
    report = {'report_metadata': {}, 'patient_summary': {}, 'claim_citations': []}
    vals = {
        'run_contract_context': {'evidence_handoff_version': '1.0.0'},
        'final_report': json.dumps(report), 'patient_input': 'synthetic record',
        'gate_1_passed': False, 'gate_2_passed': None, 'gate_3_passed': None,
        'report_execution_receipt': {'status': 'complete'},
        'audit_result': {'audit_execution_status': 'complete',
                         'audited_report_sha256': 'current'},
    }
    vals['audit_result']['audited_report_sha256'] = hashlib.sha256(vals['final_report'].encode()).hexdigest()
    result = write_terminal_artifacts(tmp_path, 'research-thread', vals)
    assert result['published'] is True
    assert result['completion_status'] == 'research_report_saved_with_unresolved_gates'
    assert result['report_md_path'].read_text() == '# research-only report'
    checks = json.loads(result['checks_path'].read_text())
    assert checks['final_artifact_status'] == 'unresolved'
    assert checks['clinical_approval'] is False
    assert checks['execution_reasons'] == ['artifact_checks_failed']


def test_blocked_terminal_quarantines_prior_report_artifacts(tmp_path):
    directory = tmp_path / 'reused-thread'
    directory.mkdir()
    for name in ('report.json', 'report.md', 'report.html'):
        (directory / name).write_text('prior synthetic report')
    vals = {
        'run_contract_context': {'evidence_handoff_version': '1.0.0'},
        'final_report': '{}', 'report_execution_receipt': {'status': 'complete'},
        'audit_result': {'audit_execution_status': 'complete'},
        'gate_1_passed': False, 'gate_2_passed': None, 'gate_3_passed': None,
    }
    result = write_terminal_artifacts(tmp_path, 'reused-thread', vals)
    assert result['published'] is False
    assert not any((directory / name).exists() for name in ('report.json', 'report.md', 'report.html'))
    for name in ('report.json', 'report.md', 'report.html'):
        assert (directory / 'pre_repair_artifacts' / name).read_text() == 'prior synthetic report'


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
        'final_report': '{"synthetic": "current report"}',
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
        {'final_report': None},
    ):
        assert not artifact_checks_passed(report_checks, {**vals, **change})


def test_final_artifact_requires_current_submitted_source_review(tmp_path):
    report_checks = {
        'schema_valid': True, 'physical_citation_counts': {'failed': 0},
        'legacy_full_report_rules': {'critical_violations': []},
        'graph_audit_matches_current_draft': True, 'structured_action_coverage': 'available',
        'current_draft_sha256': 'current', 'report_sha256': 'artifact',
    }
    identity = {'owner': 'primary-oncology-specialist', 'finding_id': 'f',
                'checked_output_id': 'new', 'checked_revision': 2}
    vals = {
        'final_report': '{"synthetic": "current report"}',
        'gate_1_passed': True, 'gate_2_passed': True, 'gate_3_passed': True,
        'report_execution_receipt': {'status': 'complete'},
        'sa_outputs': [{'agent': identity['owner'], 'output_id': 'new', 'source_revision': 2,
                        'status': 'success', 'extraction_method': 'structured_response',
                        'output': {'reasoning': 'Synthetic primary oncology assessment',
                                   'primary_tumor_type': 'synthetic', 'histology': None,
                                   'systemic_control_status': 'unknown',
                                   'has_targetable_mutation': False,
                                   'cns_penetrance_level': 'unknown',
                                   'recommended_systemic_drug': None, 'oncology_citations': [],
                                   'local_rejected_alternatives': []}}],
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
    vals['audit_result']['submitted_revision_review'] = {'status': 'not_required'}
    assert not artifact_checks_passed(report_checks, vals)
    assert 'submitted_revision_unresolved' in terminal_execution_reasons(vals)
    unpublished = write_terminal_artifacts(tmp_path, 'open-not-required-ledger', vals)
    assert unpublished['published'] is False
    assert not (tmp_path / 'open-not-required-ledger' / 'report.json').exists()
    vals['sa_revision_tasks']['primary-oncology-specialist:f']['status'] = 'resolved'
    vals['audit_result']['submitted_revision_review'] = {
        'status': 'complete', 'reviewed_submission_identities': [identity],
        'revision_resolutions': [{**identity, 'status': 'resolved',
                                  'rationale': 'Exact submitted generation reviewed.'}],
    }
    vals['sa_revision_tasks']['primary-oncology-specialist:f']['clinical_review'] = {
        **identity, 'status': 'resolved'}
    assert artifact_checks_passed(report_checks, vals)


def test_falsy_malformed_revision_ledgers_never_publish(tmp_path):
    report_checks = {
        'schema_valid': True, 'physical_citation_counts': {'failed': 0},
        'legacy_full_report_rules': {'critical_violations': []},
        'graph_audit_matches_current_draft': True, 'structured_action_coverage': 'available',
        'current_draft_sha256': 'current', 'report_sha256': 'artifact',
    }
    for index, malformed in enumerate(([], '', False, 0)):
        vals = {
            'final_report': '{"synthetic": "current report"}',
            'gate_1_passed': True, 'gate_2_passed': True, 'gate_3_passed': True,
            'report_execution_receipt': {'status': 'complete'},
            'sa_revision_tasks': malformed,
            'audit_result': {
                'audit_execution_status': 'complete', 'audited_report_sha256': 'current',
                'submitted_revision_review': {'status': 'not_required'},
            },
        }
        assert 'submitted_revision_unresolved' in terminal_execution_reasons(vals)
        assert not artifact_checks_passed(report_checks, vals)
        result = write_terminal_artifacts(tmp_path, f'malformed-ledger-{index}', vals)
        assert result['published'] is False
        assert not (tmp_path / f'malformed-ledger-{index}' / 'report.json').exists()


def test_final_artifact_requires_real_current_audit_and_artifact_identity():
    report_checks = {
        'schema_valid': True, 'physical_citation_counts': {'failed': 0},
        'legacy_full_report_rules': {'critical_violations': []},
        'graph_audit_matches_current_draft': True, 'structured_action_coverage': 'available',
        'report_sha256': 'artifact',
    }
    vals = {
        'final_report': '{"synthetic": "current report"}',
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


def _stable_terminal_values():
    from skills_sa.oncology_pharmacy_sa.tests.fixtures import records
    rows = records()
    pharmacy = next(row for row in rows
                    if row['agent'] == 'oncology-pharmacy-specialist')
    pharmacy['source_revision'] = 1
    pharmacy['output_id'] = 'test/pharmacy/1'
    return {
        'run_contract_context': {'pharmacy_review_v1': True,
                                 'pharmacy_execution_mode': 'stable_v1'},
        'patient_input': '', 'sa_outputs': rows, 'evidence_receipts': [],
        'sa_revision_tasks': {}, 'final_report': None,
        'report_execution_receipt': {'status': 'complete',
                                     'source_output_identities': source_output_identities(rows)},
        'audit_result': {'audit_execution_status': 'complete',
                         'submitted_revision_review': {'status': 'not_required'}},
        'gate_1_passed': True, 'gate_2_passed': True, 'gate_3_passed': True,
    }


def test_stable_terminal_rejects_stale_pharmacy_despite_saved_clear_validation():
    vals = _stable_terminal_values()
    assert 'stable_pharmacy_review_not_current' not in terminal_execution_reasons(vals)
    primary = next(row for row in vals['sa_outputs']
                   if row['agent'] == 'primary-oncology-specialist')
    primary['source_revision'] = 1
    primary['output_id'] = 'test/primary/1'
    primary['output']['systemic_assessment']['systemic_options'][0]['title'] = 'changed upstream'
    vals['report_execution_receipt']['source_output_identities'] = source_output_identities(
        vals['sa_outputs'])
    vals['workflow_validation'] = {'status': 'clear', 'findings': []}
    reasons = terminal_execution_reasons(vals)
    assert 'stable_pharmacy_review_not_current' in reasons
    assert 'stale_pre_repair_synthesis' not in reasons


def test_stable_terminal_recomputes_unknown_handle_binding():
    from tests.unit.test_local_pharmacy_patch import fixture
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import (
        source_context, validate_review)
    context, store, read, source_fixture = fixture()
    context['pharmacy_execution_mode'] = 'stable_v1'
    vals = _stable_terminal_values()
    vals['run_contract_context'] = context
    vals['patient_input'] = 'synthetic'
    vals['evidence_receipts'] = store.rows()
    pharmacy = next(row for row in vals['sa_outputs']
                    if row['agent'] == 'oncology-pharmacy-specialist')
    pharmacy['output']['pharmacy_citations'] = source_fixture['output']['pharmacy_citations']
    claim = pharmacy['output']['pharmacy_citations'][0]
    claim['evidence_receipt_id'] = read['receipt_id']
    claim['evidence_handle'] = 'Eunknown'
    pharmacy['output']['pharmacy_assessment']['evidence_support_matrix'] = [{
        'clinical_question': 'Synthetic coverage', 'option_ids': ['o1'],
        'component_names': [], 'evidence_ids': ['ph_1'], 'support': 'uncertain',
        'patient_applicability': 'Not assessed',
        'limitations_and_next_step': 'No clinical conclusion',
    }]
    source_hash = source_context(vals['sa_outputs'], vals['patient_input'])[
        'source_context_sha256']
    pharmacy['review_context_sha256'] = source_hash
    pharmacy['output']['pharmacy_assessment']['source_context_sha256'] = source_hash
    pharmacy['binding_findings'] = []
    validation = validate_review(vals['patient_input'], vals['sa_outputs'],
                                 vals['evidence_receipts'], context)
    assert validation['status'] == 'clear'
    vals['final_report'] = json.dumps({'workflow_validation': validation})
    vals['audit_result']['audited_report_sha256'] = 'current'
    report_checks = {
        'schema_valid': True, 'physical_citation_counts': {'failed': 0},
        'legacy_full_report_rules': {'critical_violations': []},
        'graph_audit_matches_current_draft': True,
        'structured_action_coverage': 'available',
        'current_draft_sha256': 'current', 'report_sha256': 'artifact',
    }
    assert 'stable_pharmacy_review_not_current' in terminal_execution_reasons(vals)
    assert not artifact_checks_passed(report_checks, vals)
    from core.v9_orchestrator_graph import _stable_pharmacy_stop_required
    assert _stable_pharmacy_stop_required(vals) is True


def _stable_limitation_values(verdict):
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import validate_review
    from core.run_artifacts import pharmacy_limitation_disclosure
    vals = _stable_terminal_values()
    pharmacy = next(row for row in vals['sa_outputs']
                    if row['agent'] == 'oncology-pharmacy-specialist')
    pharmacy['output']['pharmacy_assessment']['evidence_obligations'] = [{
        'obligation_id': 'ob_limit', 'option_ids': ['o1'],
        'drug_or_regimen': 'synthetic', 'purpose': 'safety',
        'status': 'not_attempted', 'explanation': 'Persistent synthetic limitation',
    }]
    validation = validate_review(vals['patient_input'], vals['sa_outputs'], [],
                                 vals['run_contract_context'])
    finding = next(row for row in validation['findings']
                   if row['closure_policy'] == 'clinical_review')
    identity = {'owner': 'oncology-pharmacy-specialist',
                'finding_id': finding['finding_id'],
                'checked_output_id': pharmacy['output_id'], 'checked_revision': 1}
    task = {**identity, 'status': verdict, 'closure_policy': 'clinical_review',
            'description': finding['description'], 'required_action': 'Disclose the limitation',
            'acceptance_checks': [],
            'clinical_review': {**identity, 'status': verdict,
                                'rationale': 'Exact current Output was independently reviewed'}}
    vals['sa_revision_tasks'] = {
        'oncology-pharmacy-specialist:' + finding['finding_id']: task}
    vals['audit_result']['submitted_revision_review'] = {
        'status': 'complete', 'errors': [],
        'reviewed_submission_identities': [identity],
        'revision_resolutions': [{**identity, 'status': verdict,
                                  'rationale': task['clinical_review']['rationale']}],
    }
    vals['audit_result']['audited_report_sha256'] = 'current'
    disclosure = pharmacy_limitation_disclosure(finding, task, pharmacy)
    vals['workflow_validation'] = {'status': 'clear', 'findings': []}
    vals['final_report'] = json.dumps({
        'workflow_validation': validation,
        'systemic_contract_warnings': [disclosure],
    })
    return vals, disclosure


def test_stable_closed_limitation_routes_instead_of_ending_without_report():
    from core.v9_orchestrator_graph import route_after_submitted_revision_review

    for verdict in ("resolved", "blocked"):
        vals, _ = _stable_limitation_values(verdict)
        vals["final_report"] = None
        assert route_after_submitted_revision_review(vals) == "node_pharmacy_review"


def test_stable_resolved_and_blocked_limitations_require_visible_disclosure():
    from skills.universal_bm_mdt_skill.scripts.format_report import (
        generate_html_report, generate_markdown_report)

    for verdict in ('resolved', 'blocked'):
        vals, disclosure = _stable_limitation_values(verdict)
        assert terminal_execution_reasons(vals) == []
        report_checks = {
            'schema_valid': True, 'physical_citation_counts': {'failed': 0},
            'legacy_full_report_rules': {'critical_violations': []},
            'graph_audit_matches_current_draft': True,
            'structured_action_coverage': 'available',
            'current_draft_sha256': 'current', 'report_sha256': 'artifact',
        }
        assert artifact_checks_passed(report_checks, vals)
        report = json.loads(vals['final_report'])
        report['systemic_assessment'] = None
        assert report['systemic_contract_warnings'] == [disclosure]
        markdown = generate_markdown_report(
            report, 'stable-disclosure', True, {}, vals['sa_outputs'], [])
        html = generate_html_report(
            report, 'stable-disclosure', True, {}, vals['sa_outputs'], [])
        assert disclosure in markdown
        assert disclosure in html

        report['systemic_contract_warnings'] = []
        vals['final_report'] = json.dumps(report)
        assert disclosure not in report['systemic_contract_warnings']
        assert 'stable_pharmacy_review_not_current' in terminal_execution_reasons(vals)
        assert not artifact_checks_passed(report_checks, vals)
