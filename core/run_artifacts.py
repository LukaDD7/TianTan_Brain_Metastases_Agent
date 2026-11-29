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


def source_output_identities(outputs):
    """Identify exact SA generations used by a synthesis or terminal state."""
    latest = {}
    for row in outputs or []:
        if isinstance(row, dict) and row.get('agent'):
            latest[row['agent']] = row
    return sorted([{
        'owner': agent,
        'output_id': row.get('output_id') if isinstance(row.get('output_id'), str) else None,
        'source_revision': row.get('source_revision')
        if isinstance(row.get('source_revision'), int) else None,
    } for agent, row in latest.items()], key=lambda row: row['owner'])


def report_source_is_current(vals):
    """A newer SA generation makes the old synthesis a historical draft."""
    expected = (vals.get('report_execution_receipt') or {}).get('source_output_identities')
    if expected is None:
        # Preserve rendering of legacy drafts. Negative source reviews are still
        # fail-closed; exact source freshness exists in all newly generated runs.
        return True
    return expected == source_output_identities(vals.get('sa_outputs'))


def unavailable_clinical_outputs(outputs, invoked_agents=None):
    """Return invalid current sources, including missing invoked generations."""
    from core.clinical_output_admission import valid_clinical_output
    latest = {}
    unavailable = []
    for row in outputs or []:
        if isinstance(row, dict) and isinstance(row.get('agent'), str) and row['agent'].strip():
            latest[row['agent']] = row
        else:
            unavailable.append({
                'agent': None, 'status': 'failed',
                'error_type': 'malformed_clinical_output_record',
                'error_message': 'Specialist Output record lacks a valid agent identity.',
            })
    unavailable.extend(row for row in latest.values() if not valid_clinical_output(row))
    if invoked_agents is not None:
        unavailable.extend({
            'agent': agent, 'status': 'failed',
            'error_type': 'missing_clinical_output_record',
            'error_message': f'{agent}: no current structured Output record exists.',
        } for agent in invoked_agents if agent not in latest)
    return unavailable


def has_unavailable_clinical_output(outputs, invoked_agents=None):
    """No rejected, missing, empty or provenance-less current source is valid."""
    return bool(unavailable_clinical_outputs(outputs, invoked_agents))


def _invoked_agents(vals):
    return list(dict.fromkeys([
        *(vals.get('stage_1_agents') or []), *(vals.get('stage_2_agents') or []),
    ]))


def _submitted_source_review_closed(vals):
    from core.revision_review import submitted_review_is_current
    ledger = vals.get('sa_revision_tasks')
    if ledger is not None and not isinstance(ledger, dict):
        return False
    review = (vals.get('audit_result') or {}).get('submitted_revision_review') or {}
    status = review.get('status')
    if status in {None, '', 'not_required'}:
        return not ledger
    if status == 'complete':
        return (submitted_review_is_current(vals)
                or submitted_review_is_current(
                    vals, allow_stable_pharmacy_blocked=True))
    return False


def pharmacy_limitation_disclosure(finding, task, record):
    review = task.get('clinical_review') or {}
    return (
        f"Admitted pharmacy limitation {finding['finding_id']} "
        f"(output_id={record.get('output_id')}, source_revision={record.get('source_revision')}, "
        f"review_status={review.get('status')}): {finding.get('description')} "
        f"Independent review rationale: {review.get('rationale')}")


def stable_pharmacy_admission(vals):
    context = vals.get('run_contract_context') or {}
    if not (context.get('pharmacy_review_v1')
            and context.get('pharmacy_execution_mode') == 'stable_v1'):
        return None
    from copy import deepcopy
    from core.evidence_policy import evidence_context
    from core.evidence_receipts import ReceiptStore, bind_claim_receipts
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import (
        PHARMACY_AGENT, current_review, validate_review)
    latest = {}
    for row in vals.get('sa_outputs') or []:
        if isinstance(row, dict) and row.get('agent'):
            latest[row['agent']] = row
    outputs = list(latest.values())
    record = latest.get(PHARMACY_AGENT) or {}
    patient = vals.get('patient_input', '')
    receipts = vals.get('evidence_receipts') or []
    details = {'current': False, 'validation': None, 'record': record,
               'disclosures': []}
    try:
        with evidence_context(context):
            if current_review(outputs, patient) is None:
                return details
            validation = validate_review(patient, outputs, receipts, context)
            details['validation'] = validation
            binding_context = deepcopy(context)
            if context.get('evidence_handoff_version'):
                run_id = context.get('receipt_run_id')
                if not isinstance(run_id, str) or not run_id.strip():
                    return details
                binding_context['_receipt_store'] = ReceiptStore(
                    binding_context, f'{run_id}/{PHARMACY_AGENT}', receipts)
            output = deepcopy(record.get('output') or {})
            for field, claims in output.items():
                if field.endswith('_citations') and isinstance(claims, list):
                    if bind_claim_receipts(claims, receipts, binding_context):
                        return details
    except (ValueError, TypeError, KeyError, AttributeError):
        return details
    if record.get('binding_findings'):
        return details
    ledger = vals.get('sa_revision_tasks')
    if ledger is not None and not isinstance(ledger, dict):
        return details
    ledger = ledger or {}
    current = True
    for task in ledger.values():
        if not isinstance(task, dict) or task.get('owner') != PHARMACY_AGENT:
            continue
        if task.get('status') not in {'resolved', 'blocked'}:
            current = False
    for finding in validation.get('findings') or []:
        if finding.get('owner') != PHARMACY_AGENT:
            continue
        task = ledger.get(PHARMACY_AGENT + ':' + str(finding.get('finding_id'))) or {}
        review = task.get('clinical_review') or {}
        exact_output = (task.get('checked_output_id') == record.get('output_id')
                        and task.get('checked_revision') == record.get('source_revision'))
        exact_review = (review.get('checked_output_id') == record.get('output_id')
                        and review.get('checked_revision') == record.get('source_revision'))
        status = review.get('status')
        admitted = (exact_output and exact_review and task.get('status') == status
                    and status in {'resolved', 'blocked'}
                    and isinstance(review.get('rationale'), str)
                    and bool(review.get('rationale').strip()))
        closure = finding.get('closure_policy', task.get('closure_policy'))
        if not admitted or closure == 'mechanical_absence':
            current = False
        else:
            details['disclosures'].append(
                pharmacy_limitation_disclosure(finding, task, record))
    report_raw = vals.get('final_report')
    if report_raw:
        try:
            report = json.loads(report_raw)
        except (ValueError, TypeError):
            return details
        if not isinstance(report, dict) or report.get('workflow_validation') != validation:
            return details
        warnings = report.get('systemic_contract_warnings') or []
        if (not isinstance(warnings, list)
                or any(disclosure not in warnings
                       for disclosure in details['disclosures'])):
            return details
    details['current'] = current
    return details


def _stable_pharmacy_review_is_current(vals):
    details = stable_pharmacy_admission(vals)
    return True if details is None else details['current']


def terminal_execution_reasons(vals):
    """Bounded, machine-readable reasons a terminal draft is not a fresh final."""
    audit = vals.get('audit_result') or {}
    review = audit.get('submitted_revision_review') or {}
    execution = vals.get('report_execution_receipt') or {}
    reasons = []
    if has_unavailable_clinical_output(vals.get('sa_outputs'), _invoked_agents(vals)):
        reasons.append('missing_clinical_execution_provenance')
    if execution.get('status') == 'incomplete':
        reasons.append('final_report_structured_execution_incomplete')
    ledger = vals.get('sa_revision_tasks')
    legacy_empty_complete = (review.get('status') == 'complete'
                             and isinstance(ledger, dict) and not ledger)
    if review.get('status') == 'incomplete':
        reasons.append('submitted_revision_clinical_review_incomplete')
    elif (ledger is not None and not legacy_empty_complete
          and not _submitted_source_review_closed(vals)):
        reasons.append('submitted_revision_unresolved')
    if not report_source_is_current(vals):
        reasons.append('stale_pre_repair_synthesis')
    if not _stable_pharmacy_review_is_current(vals):
        reasons.append('stable_pharmacy_review_not_current')
    if vals.get('final_report') and (
            vals.get('citation_ref_postprocess_errors')
            or vals.get('inline_citation_audit_status') == 'fatal_structure_issue'):
        reasons.append('fatal_claim_lineage_or_citation_structure')
    if vals.get('final_report') and (
            (audit.get('audit_execution_status') is not None
             and audit.get('audit_execution_status') != 'complete')
            or ((vals.get('run_contract_context') or {}).get('evidence_handoff_version')
                and audit.get('audit_execution_status') != 'complete')):
        reasons.append('current_report_audit_incomplete')
    if vals.get('final_report') and not reasons and vals.get('gate_3_passed') is not True:
        if not (audit.get('audit_execution_status') == 'complete'
                and audit.get('audited_report_sha256')
                and vals.get('gate_1_passed') is not None
                and vals.get('gate_2_passed') is None
                and vals.get('gate_3_passed') is None):
            reasons.append('pre_repair_synthesis_not_current_final')
    if not vals.get('final_report') and not reasons:
        reasons.append('no_final_report')
    return reasons


def artifact_checks_passed(report_checks, vals):
    """Only current source closure and a complete three-gate report can pass."""
    audit = vals.get('audit_result') or {}
    execution = vals.get('report_execution_receipt') or {}
    source_review_closed = _submitted_source_review_closed(vals)
    reviewed_sha = audit.get('audited_report_sha256')
    return (
        bool(vals.get('final_report'))
        and not has_unavailable_clinical_output(vals.get('sa_outputs'), _invoked_agents(vals))
        and source_review_closed
        and report_source_is_current(vals)
        and _stable_pharmacy_review_is_current(vals)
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
        and not vals.get('citation_ref_postprocess_errors')
        and vals.get('inline_citation_audit_status') != 'fatal_structure_issue'
    )


def terminal_exit_code(terminal_artifacts):
    return 0 if terminal_artifacts.get('published') is True else 2


def write_terminal_artifacts(trace_dir, thread_id, vals, *, latest_checkpoint_id=None,
                             write_patient_session_index=False):
    """Publish a current report or a bounded stale-terminal receipt, never both.

    A pre-repair synthesis remains in the checkpoint. It is not rendered with
    newer SA Outputs into a superficially fresh JSON/Markdown/HTML artifact.
    """
    import hashlib
    from core.v9_orchestrator_graph import (
        _apply_patient_identity, _apply_report_metadata, _latest_sa_outputs)

    state = dict(vals)
    if latest_checkpoint_id is not None:
        state['_latest_checkpoint_config'] = {'configurable': {'checkpoint_id': latest_checkpoint_id}}
    reasons = terminal_execution_reasons(state)
    report_raw = state.get('final_report') or ''
    publish = bool(report_raw) and not reasons
    directory = Path(trace_dir) / thread_id
    directory.mkdir(parents=True, exist_ok=True)
    result = {
        'published': publish, 'execution_reasons': reasons,
        'completion_status': 'failed_or_incomplete', 'checks_path': None,
        'report_json_path': None, 'report_md_path': None, 'report_html_path': None,
    }
    if not publish:
        if report_raw:
            print('⚠️ MDT ENDED WITH A STALE PRE-REPAIR DRAFT; NO CURRENT FINAL REPORT')
            print(f'Terminal reasons: {reasons}')
            print('⚠️ Retained the pre-repair synthesis only in the checkpoint; '
                  'no report.json/report.md/report.html was published.')
        # A fresh isolated run must not publish an old draft. If a caller reuses
        # a thread directory, move prior report files out of the active names
        # rather than deleting or presenting them as the current final report.
        for name in ('report.json', 'report.md', 'report.html'):
            artifact = directory / name
            if not artifact.is_file():
                continue
            quarantine = directory / 'pre_repair_artifacts' / name
            quarantine.parent.mkdir(exist_ok=True)
            suffix = 1
            while quarantine.exists():
                quarantine = directory / 'pre_repair_artifacts' / f'{artifact.stem}_{suffix}{artifact.suffix}'
                suffix += 1
            artifact.replace(quarantine)
            print(f'📦 Quarantined prior report artifact: {quarantine}')
        result['completion_status'] = 'stale_pre_repair_draft' if report_raw else 'failed_or_incomplete'
        result['checks_path'] = write_execution_checks(trace_dir, thread_id, state)
        return result

    from skills.evidence_reliability.scripts.report import final_report_checks
    json_path = directory / 'report.json'
    report = json.loads(report_raw)
    _apply_patient_identity(report, state)
    _apply_report_metadata(report, state)
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding='utf-8')
    if (state.get('run_contract_context') or {}).get('evidence_handoff_version'):
        checks = final_report_checks(
            report, state.get('patient_input', ''),
            _latest_sa_outputs(state.get('sa_outputs') or []),
            state.get('evidence_receipts') or [], state['run_contract_context'])
        checks['graph_gates'] = {key: state.get(key) for key in (
            'gate_1_passed', 'gate_2_passed', 'gate_3_passed')}
        checks['graph_audited_draft_sha256'] = (state.get('audit_result') or {}).get('audited_report_sha256')
        checks['current_draft_sha256'] = hashlib.sha256(report_raw.encode()).hexdigest()
        checks['graph_audit_matches_current_draft'] = (
            checks['graph_audited_draft_sha256'] == checks['current_draft_sha256'])
        checks['report_sha256'] = hashlib.sha256(json_path.read_bytes()).hexdigest()
        artifact_ok = artifact_checks_passed(checks, state)
        checks = public_report_checks(checks)
        checks['final_artifact_status'] = 'checks_passed' if artifact_ok else 'unresolved'
        checks['execution_reasons'] = [] if artifact_ok else ['artifact_checks_failed']
        report['report_metadata']['final_artifact_status'] = checks['final_artifact_status']
        if not artifact_ok:
            report['report_metadata'].update(
                completion_status='research_report_saved_with_unresolved_gates',
                research_use_only=True)
        json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding='utf-8')
        checks['report_sha256'] = hashlib.sha256(json_path.read_bytes()).hexdigest()
        checks_path = write_execution_checks(trace_dir, thread_id, state)
        public = json.loads(checks_path.read_text(encoding='utf-8'))
        public.update(checks)
        checks_path.write_text(json.dumps(public, ensure_ascii=False, indent=2), encoding='utf-8')
        result['checks_path'] = checks_path
    print(f'📂 Saved structured JSON report to: {json_path}')

    sa_outputs = _latest_sa_outputs(state.get('sa_outputs') or [])
    from skills.universal_bm_mdt_skill.scripts.format_report import (
        generate_html_report, generate_markdown_report)
    renderer_args = dict(
        report_dict=report, thread_id=thread_id, gate_3_passed=state.get('gate_3_passed'),
        safety_audit=json.loads(state.get('safety_audit_json') or '{}'),
        sa_outputs=sa_outputs, conflict_records=state.get('conflict_records') or [],
        kendall_w=state.get('kendall_w_approx'), pairwise_kappa=state.get('pairwise_kappa'),
        conflicts_detected=state.get('conflicts_detected') or 0,
        audit_result=state.get('audit_result'), gate_1_passed=state.get('gate_1_passed'),
        gate_1_metrics=state.get('gate_1_metrics'), egr_score=state.get('egr_score'))
    md_path = directory / 'report.md'
    html_path = directory / 'report.html'
    md_path.write_text(generate_markdown_report(**renderer_args), encoding='utf-8')
    html_path.write_text(generate_html_report(**renderer_args), encoding='utf-8')
    print(f'📄 Saved clinician HTML report to: {html_path}')
    print(f'📄 Saved Markdown compatibility report to: {md_path}')
    if write_patient_session_index:
        from core.v9_orchestrator_graph import update_patient_session_index
        update_patient_session_index(trace_dir, thread_id, report)
    result.update(
        completion_status=(report.get('report_metadata') or {}).get('completion_status'),
        report_json_path=json_path, report_md_path=md_path, report_html_path=html_path)
    return result



def public_harness_observability(vals):
    """Numeric execution counters only; no prompts, report text or model errors."""
    metrics = vals.get('harness_observability') or {}
    latest = {}
    generations = {}
    for row in vals.get('sa_outputs') or []:
        if isinstance(row, dict) and row.get('agent'):
            latest[row['agent']] = row
            generations[row['agent']] = generations.get(row['agent'], 0) + 1
    return {
        'node_executions': {
            str(name): {
                'execution_count': row.get('execution_count'),
                'total_duration_ms': row.get('total_duration_ms'),
                'last_duration_ms': row.get('last_duration_ms'),
            } for name, row in (metrics.get('node_executions') or {}).items()
            if isinstance(row, dict)
        },
        'llm_request_count': metrics.get('llm_request_count')
            if isinstance(metrics.get('llm_request_count'), int) else 0,
        'llm_requests': [{
            'node_label': row.get('node_label'),
            'request_id': row.get('request_id'),
            'request_text_chars': row.get('request_text_chars'),
            'duration_ms': row.get('duration_ms'),
            'status': row.get('status'),
            'error_type': row.get('error_type'),
            'token_usage': row.get('token_usage') or {},
        } for row in metrics.get('llm_requests') or [] if isinstance(row, dict)],
        'sa_generation_counts': generations,
        'sa_tool_call_counts': {name: len(row.get('tool_calls_made') or [])
                                for name, row in latest.items()},
        'local_pharmacy_patch_count': sum(
            isinstance(row.get('local_evidence_patch'), dict) for row in latest.values()),
        'sa_schema_recovery_count': vals.get('sa_schema_recovery_count') or 0,
        'sa_revision_count': vals.get('sa_revision_count') or 0,
        'sa_base_revision_count': vals.get('sa_base_revision_count') or 0,
        'sa_reviewed_revision_count': vals.get('sa_reviewed_revision_count') or 0,
        'sa_preflight_revision_count': vals.get('sa_preflight_revision_count') or 0,
        'report_revision_count': vals.get('revision_count') or 0,
        'evidence_receipt_count': len(vals.get('evidence_receipts') or []),
    }


def write_execution_checks(trace_dir, thread_id, vals):
    if not trace_dir or not thread_id:
        return None
    if not (vals.get('run_contract_context') or {}).get('evidence_handoff_version'):
        return None
    report_raw = vals.get('final_report') or ''
    execution = vals.get('report_execution_receipt') or {}
    review = (vals.get('audit_result') or {}).get('submitted_revision_review') or {}
    from core.revision_tracking import live_task_ledger
    tasks = [task if isinstance(task, dict) else {'status': 'invalid'}
             for task in live_task_ledger(vals.get('sa_revision_tasks')).values()]
    task_counts = {}
    for task in tasks:
        status = task.get('status') if isinstance(task.get('status'), str) else 'unknown'
        task_counts[status] = task_counts.get(status, 0) + 1
    open_count = sum(count for status, count in task_counts.items() if status != 'resolved')
    report_requests = vals.get('report_request_receipts') or []
    requested_reviews = (vals.get('audit_result') or {}).get('submitted_revision_request_receipts') or []
    checks = {
        'final_artifact_status': 'unresolved',
        'clinical_approval': False,
        'graph_gates': {key: vals.get(key) for key in (
            'gate_1_passed', 'gate_2_passed', 'gate_3_passed')},
        'final_report_present': bool(report_raw),
        'pre_repair_draft_sha256': hashlib.sha256(report_raw.encode()).hexdigest()
        if report_raw and not report_source_is_current(vals) else None,
        'pre_repair_draft_audited_sha256': (vals.get('audit_result') or {}).get('audited_report_sha256')
        if report_raw else None,
        'final_report_execution_status': execution.get('status', 'not_recorded'),
        'final_report_request_id': execution.get('request_id'),
        'report_transport_retry_attempts': execution.get('transport_retry_attempt'),
        'submitted_revision_review_status': review.get('status', 'not_required'),
        'source_revision_task_counts': {
            'total': len(tasks), 'open': open_count,
            'resolved': task_counts.get('resolved', 0), 'by_status': task_counts,
        },
        'submitted_revision_unresolved_identities': sorted([{
            'owner': task.get('owner'), 'finding_id': task.get('finding_id'),
            'status': task.get('status'),
            'checked_revision': task.get('checked_revision')
            if isinstance(task.get('checked_revision'), int) else None,
        } for task in tasks if task.get('status') != 'resolved'],
            key=lambda row: (str(row.get('owner')), str(row.get('finding_id')))),
        'report_source_snapshot_present': (execution.get('source_output_identities') is not None),
        'report_source_snapshot_current': report_source_is_current(vals),
        'report_source_output_identities': execution.get('source_output_identities'),
        'current_source_output_identities': source_output_identities(vals.get('sa_outputs')),
        'latest_checkpoint_id': ((vals.get('_latest_checkpoint_config') or {})
                                 .get('configurable', {}) or {}).get('checkpoint_id'),
        'execution_reasons': terminal_execution_reasons(vals),
        'harness_observability': public_harness_observability(vals),
        'report_request_receipts': [{
            'batch_id': row.get('batch_id'), 'request_id': row.get('request_id'),
            'status': row.get('status'),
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
    directory = Path(trace_dir) / thread_id
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / 'final_checks.json'
    path.write_text(json.dumps(checks, ensure_ascii=False, indent=2), encoding='utf-8')
    return path
