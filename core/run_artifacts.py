"""Persist bounded terminal status, not clinical text or arbitrary model errors."""
import hashlib
import json
from pathlib import Path


def diagnostic_reference(text):
    """Locate restricted diagnostics without duplicating exception payloads."""
    if not text:
        return None
    text = str(text)
    return {
        'sha256': hashlib.sha256(text.encode()).hexdigest(),
        'char_count': len(text),
    }


def transport_metadata(row):
    """Provider text is not trusted as public telemetry; keep bounded scalars."""
    metadata = row.get('response_metadata') or {}
    return {
        'finish_reason': metadata.get('finish_reason')
        if isinstance(metadata.get('finish_reason'), str) else None,
        'model_name_sha256': (diagnostic_reference(metadata.get('model_name')) or {}).get('sha256'),
        'response_id_sha256': (diagnostic_reference(metadata.get('response_id')) or {}).get('sha256'),
        'tool_call_count': metadata.get('tool_call_count')
        if isinstance(metadata.get('tool_call_count'), int) else None,
        'invalid_tool_call_count': metadata.get('invalid_tool_call_count')
        if isinstance(metadata.get('invalid_tool_call_count'), int) else None,
    }


def _public_rule_verdict(rules):
    return {
        'passed': rules.get('passed') if isinstance(rules.get('passed'), bool) else None,
        'critical_violations': [row.get('rule_id') for row in
                                rules.get('critical_violations') or [] if isinstance(row, dict)],
        'major_violations': [row.get('rule_id') for row in
                             rules.get('major_violations') or [] if isinstance(row, dict)],
        'minor_violations': [row.get('rule_id') for row in
                             rules.get('minor_violations') or [] if isinstance(row, dict)],
    }


def public_report_checks(checks):
    """Allowlisted terminal verdicts, excluding report/patient evidence text."""
    counts = checks.get('physical_citation_counts') or {}
    ledger = checks.get('patient_fact_ledger') or {}
    projected = {
        'check_version': checks.get('check_version'),
        'schema_valid': checks.get('schema_valid') is True,
        'schema_error_present': bool(checks.get('schema_error')),
        'physical_citation_counts': {
            key: counts.get(key) if isinstance(counts.get(key), int) else None
            for key in ('verified', 'failed', 'skipped')
        },
        'legacy_full_report_rules': _public_rule_verdict(checks.get('legacy_full_report_rules') or {}),
        'structured_action_rules': _public_rule_verdict(checks.get('structured_action_rules') or {}),
        'structured_action_count': checks.get('structured_action_count')
        if isinstance(checks.get('structured_action_count'), int) else None,
        'structured_action_scope': checks.get('structured_action_scope')
        if checks.get('structured_action_scope') in {
            'typed_proposed_and_conditional_actions',
            'unavailable_no_typed_actions_conservative_full_report_fallback'} else None,
        'structured_action_coverage': checks.get('structured_action_coverage')
        if checks.get('structured_action_coverage') in {'available', 'unavailable'} else None,
        'rules_disagreement_requires_review': checks.get('rules_disagreement_requires_review') is True,
        'clinical_approval': False,
        'graph_gate_result_unchanged': checks.get('graph_gate_result_unchanged') is True,
        'report_sha256': checks.get('report_sha256'),
        'graph_gates': {key: checks.get('graph_gates', {}).get(key)
                        if isinstance(checks.get('graph_gates', {}).get(key), (bool, type(None))) else None
                        for key in ('gate_1_passed', 'gate_2_passed', 'gate_3_passed')},
        'graph_audited_draft_sha256': checks.get('graph_audited_draft_sha256'),
        'current_draft_sha256': checks.get('current_draft_sha256'),
        'graph_audit_matches_current_draft': checks.get('graph_audit_matches_current_draft') is True,
        'patient_fact_ledger': {
            'record_sha256': ledger.get('record_sha256'),
            'clinical_approval': False,
            'fact_count': len(ledger.get('facts') or []),
            'facts': [{
                'parameter': row.get('parameter'),
                'declared_status': row.get('declared_status'),
                'quote_matches_record': row.get('quote_matches_record'),
                'observed_at_present': row.get('observed_at') is not None,
                'current_value_confirmed': row.get('current_value_confirmed'),
                'source_quote_sha256': (diagnostic_reference(row.get('source_quote')) or {}).get('sha256'),
            } for row in ledger.get('facts') or []],
        },
    }
    return projected


def artifact_checks_passed(report_checks, vals):
    """Only current source closure and a complete three-gate report can pass."""
    from core.revision_review import submitted_review_is_current
    audit = vals.get('audit_result') or {}
    execution = vals.get('report_execution_receipt') or {}
    review = audit.get('submitted_revision_review') or {}
    source_review_closed = review.get('status') in {None, '', 'not_required'} \
        and not (vals.get('sa_revision_tasks') or {})
    if review.get('status') == 'complete':
        source_review_closed = submitted_review_is_current(vals)
    elif review.get('status') == 'incomplete':
        source_review_closed = False
    reviewed_sha = audit.get('audited_report_sha256')
    return (
        source_review_closed
        and reviewed_sha is not None
        and reviewed_sha == report_checks.get('current_draft_sha256')
        and report_checks.get('report_sha256') is not None
        and report_checks.get('schema_valid') is True
        and (report_checks.get('physical_citation_counts') or {}).get('failed') == 0
        and not (report_checks.get('legacy_full_report_rules') or {}).get('critical_violations')
        and report_checks.get('graph_audit_matches_current_draft') is True
        and report_checks.get('structured_action_coverage') == 'available'
        and all(vals.get(key) is True for key in (
            'gate_1_passed', 'gate_2_passed', 'gate_3_passed'))
        and execution.get('status') == 'complete'
        and audit.get('audit_execution_status') == 'complete'
    )


def write_execution_checks(trace_dir, thread_id, vals):
    if not trace_dir or not thread_id:
        return None
    if not (vals.get('run_contract_context') or {}).get('evidence_handoff_version'):
        return None
    report_raw = vals.get('final_report') or ''
    execution = vals.get('report_execution_receipt') or {}
    review = (vals.get('audit_result') or {}).get('submitted_revision_review') or {}
    report_requests = vals.get('report_request_receipts') or []
    requested_reviews = (vals.get('audit_result') or {}).get('submitted_revision_request_receipts') or []
    checks = {
        'final_artifact_status': 'unresolved',
        'clinical_approval': False,
        'graph_gates': {key: vals.get(key) for key in (
            'gate_1_passed', 'gate_2_passed', 'gate_3_passed')},
        'final_report_present': bool(report_raw),
        'final_report_execution_status': execution.get('status', 'not_recorded'),
        'submitted_revision_review_status': review.get('status', 'not_required'),
        'execution_reasons': [],
        'report_request_receipts': [{
            'batch_id': row.get('batch_id'), 'status': row.get('status'),
            'output_contract': row.get('output_contract'),
            'response_metadata': transport_metadata(row),
            'error_type': row.get('error_type'),
            'error_diagnostic': diagnostic_reference(row.get('error')),
            'message_sha256': [message.get('content_sha256') for message in row.get('messages') or []],
        } for row in report_requests],
        'submitted_revision_request_receipts': [{
            'batch_id': row.get('batch_id'), 'status': row.get('status'),
            'expected_task_identities': row.get('expected_task_identities'),
            'reviewed_submission_identities': row.get('reviewed_submission_identities'),
            'error_diagnostic': diagnostic_reference(row.get('error')),
        } for row in requested_reviews],
    }
    if execution.get('status') == 'incomplete':
        checks['execution_reasons'].append('final_report_structured_execution_incomplete')
    if review.get('status') == 'incomplete':
        checks['execution_reasons'].append('submitted_revision_clinical_review_incomplete')
    if not report_raw and not checks['execution_reasons']:
        checks['execution_reasons'].append('no_final_report')
    directory = Path(trace_dir) / thread_id
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / 'final_checks.json'
    path.write_text(json.dumps(checks, ensure_ascii=False, indent=2), encoding='utf-8')
    return path
