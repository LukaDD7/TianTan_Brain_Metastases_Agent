"""Aggregate local V10.1 receipts without exporting patient or prompt content."""
from __future__ import annotations

import argparse
import csv
import json
import re
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RUNS = ROOT / 'workspace/traces/v10_1_validation'
DEFAULT_OUT = ROOT / 'docs/v10.1/receipts'
MANDATORY = ('prepare', 'imaging', 'primary_oncology', 'molecular_pathology', 'neurosurgery',
             'radiation', 'oncology_pharmacy', 'orchestrator', 'evidence_auditor')
ROLES = {'orchestrator': 'orchestrator', 'revise': 'orchestrator', 're_review': 'evidence_auditor',
         'pharmacy_delta': 'oncology_pharmacy'}
REQUEST_TYPES = {'pharmacy_delta': 'pharmacy_delta_reconciliation', 'revise': 'chair_revision',
                 'evidence_auditor': 'independent_audit', 're_review': 'revision_reaudit'}


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def case_alias(path):
    text = str(path)
    match = re.search(r'case(\d+)', text, re.I)
    if match:
        return f'Case{match.group(1)}'
    if 'transport_synthetic' in text:
        return 'SYNTHETIC_PROVIDER_SMOKE'
    return 'UNKNOWN'


def is_live(call, path):
    endpoint = call.get('endpoint_hostname') or ''
    if endpoint.endswith('.invalid') or '/workflow_' in str(path):
        return False
    return any(call.get(key) is not None for key in ('input_tokens', 'output_tokens', 'provider_request_id',
                                                     'completion_id')) or bool(call.get('transport_attempts'))


def request_type(call, physical_number):
    if physical_number > 1:
        return 'transport_retry'
    if call['stage'] in REQUEST_TYPES:
        return REQUEST_TYPES[call['stage']]
    operation = call.get('operation')
    if operation == 'field_repair':
        return 'field_repair'
    if operation == 'regenerate':
        return 'full_regeneration'
    if call.get('attempt', 1) > 1:
        return 'legacy_structural_recovery_unspecified'
    return 'initial_generation'


def percentile(values, fraction):
    values = sorted(value for value in values if value is not None)
    if not values:
        return None
    position = (len(values) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(values) - 1)
    return round(values[lower] + (values[upper] - values[lower]) * (position - lower), 3)


def raw_usage(run_dir, call):
    identifiers = {call.get('provider_request_id'), call.get('completion_id')} - {None}
    for reply_path in run_dir.glob(f"roles/{call['stage']}/provider_outputs.json"):
        for reply in read(reply_path):
            response = reply.get('response') or {}
            if response.get('id') in identifiers:
                usage = response.get('usage')
                if isinstance(usage, dict):
                    return usage
    return {}


def collect(runs_root):
    requests, runs, receipt_owners = [], [], {}
    for path in sorted(runs_root.rglob('execution.json')):
        execution = read(path)
        all_calls = execution.get('model_calls', [])
        calls = all_calls if any(is_live(call, path) for call in all_calls) else []
        if not calls:
            continue
        run_dir = path.parent
        run_id = execution.get('run_id') or run_dir.name
        config = execution.get('configuration') or execution.get('config') or {}
        stages = execution.get('stages') or []
        by_stage = defaultdict(list)
        for record in stages:
            by_stage[record.get('stage')].append(record)
        run_request_rows = []
        for call_index, call in enumerate(calls, 1):
            attempts = call.get('transport_attempts') or [None]
            usage = raw_usage(run_dir, call)
            details = usage.get('prompt_tokens_details') if isinstance(usage, dict) else {}
            cached = details.get('cached_tokens') if isinstance(details, dict) else None
            for physical_number, attempt in enumerate(attempts, 1):
                last = physical_number == len(attempts)
                attributable = last and (attempt is None or attempt.get('response_received'))
                input_tokens = call.get('input_tokens') if attributable else None
                output_tokens = call.get('output_tokens') if attributable else None
                receipt_id = ((attempt or {}).get('provider_request_id') or (attempt or {}).get('completion_id')
                              or (call.get('provider_request_id') if last else None)
                              or (call.get('completion_id') if last else None))
                if receipt_id:
                    owner = (run_id, call_index, physical_number)
                    if receipt_id in receipt_owners and receipt_owners[receipt_id] != owner:
                        raise ValueError(f'duplicate provider receipt across requests: {receipt_id}')
                    receipt_owners[receipt_id] = owner
                row = {
                    'run_id': run_id, 'case_alias': case_alias(run_dir), 'code_commit': execution.get('commit'),
                    'source_sha256': execution.get('source_sha256'), 'provider': call.get('provider') or 'boyue',
                    'provider_identity_evidence': 'explicit' if call.get('provider') else 'legacy_boyue_configuration',
                    'model': call.get('model_name') or config.get('model_name'), 'stage': call['stage'],
                    'role': call.get('role') or ROLES.get(call['stage'], call['stage']),
                    'request_type': request_type(call, physical_number),
                    'logical_request_id': call.get('logical_request_id'),
                    'attempt_id': (attempt or {}).get('attempt_id'),
                    'request_row_id': f'{run_id}/{call_index}/{physical_number}',
                    'logical_attempt': call.get('attempt', 1), 'physical_attempt': physical_number,
                    'input_tokens': input_tokens, 'output_tokens': output_tokens,
                    'total_tokens': input_tokens + output_tokens if input_tokens is not None and output_tokens is not None else None,
                    'reasoning_tokens': call.get('reasoning_tokens') if attributable else None,
                    'cached_tokens': cached if attributable else None,
                    'configured_max_output_tokens': call.get('max_output_tokens'),
                    'finish_reason': call.get('finish_reason') if attributable else None,
                    'elapsed_seconds': round((attempt or {}).get('elapsed_ms', 0) / 1000, 6) if attempt else call.get('elapsed_seconds'),
                    'transport_status': ((attempt or {}).get('status') or call.get('transport_status')
                                         or ('LEGACY_RESPONSE_RECEIVED' if attributable else 'LEGACY_NO_RESPONSE')),
                    'validation_status': call.get('status') if last else 'not_applicable_transport_attempt',
                    'recovery_status': call.get('operation') or ('legacy_unspecified' if call.get('attempt', 1) > 1 else 'none'),
                    'retry_count': max(0, len(attempts) - 1),
                    'usage_missing': input_tokens is None or output_tokens is None,
                    'outcome_unknown': bool((attempt or {}).get('outcome_unknown', False)),
                    'provider_receipt_id': receipt_id,
                    'error_class': ((attempt or {}).get('failure_kind')
                                    or ('structured_output' if str(call.get('error') or '').startswith('invalid structured') else None)),
                }
                requests.append(row)
                run_request_rows.append(row)
        status = execution.get('status') or execution.get('execution_status')
        completed_stages = {record.get('stage') for record in stages if record.get('execution_status') == 'completed'}
        run_rows = [row for row in run_request_rows]
        confirmed = [row for row in run_rows if not row['usage_missing']]
        runs.append({
            'run_id': run_id, 'case_alias': case_alias(run_dir), 'code_commit': execution.get('commit'),
            'source_sha256': execution.get('source_sha256'), 'provider': 'boyue', 'model': config.get('model_name'),
            'budget_mode': config.get('budget_mode', 'legacy_observe'), 'run_status': status,
            'started_at': execution.get('started_at'), 'finished_at': execution.get('finished_at'),
            'logical_requests': len(calls), 'physical_posts': len(run_rows),
            'transport_retries': sum(max(0, len(call.get('transport_attempts') or []) - 1) for call in calls),
            'structural_recovery_requests': sum(call.get('attempt', 1) > 1 for call in calls),
            'input_tokens_confirmed': sum(row['input_tokens'] or 0 for row in run_rows),
            'output_tokens_confirmed': sum(row['output_tokens'] or 0 for row in run_rows),
            'total_tokens_confirmed': sum(row['total_tokens'] or 0 for row in run_rows),
            'reasoning_tokens_confirmed': sum(row['reasoning_tokens'] or 0 for row in run_rows),
            'cached_tokens_confirmed': sum(row['cached_tokens'] or 0 for row in run_rows),
            'usage_missing_physical_requests': sum(row['usage_missing'] for row in run_rows),
            'outcome_unknown_physical_requests': sum(row['outcome_unknown'] for row in run_rows),
            'truncated_requests': sum(row['finish_reason'] == 'length' for row in run_rows),
            'elapsed_seconds': execution.get('elapsed_seconds'),
            'engineering_closed': bool(execution.get('finished_at') and execution.get('report_sha256')),
            'all_mandatory_roles_completed': all(stage in completed_stages for stage in MANDATORY),
            'chair_generated': 'orchestrator' in completed_stages,
            'independent_review_completed': 'evidence_auditor' in completed_stages or 're_review' in completed_stages,
            'pharmacy_completed': 'oncology_pharmacy' in completed_stages,
            'stage_count': len(stages),
            'component_only': status in {'component_failed', 'component_completed', 'component_finished'},
            'confirmed_usage_request_count': len(confirmed),
        })
    return requests, runs


def stage_summary(requests):
    grouped = defaultdict(list)
    for row in requests:
        grouped[(row['role'], row['stage'])].append(row)
    rows = []
    for (role, stage), items in sorted(grouped.items()):
        inputs = [row['input_tokens'] for row in items if row['input_tokens'] is not None]
        outputs = [row['output_tokens'] for row in items if row['output_tokens'] is not None]
        elapsed = [row['elapsed_seconds'] for row in items if row['elapsed_seconds'] is not None]
        run_count = len({row['run_id'] for row in items})
        rows.append({
            'role': role, 'stage': stage, 'n_physical_requests': len(items), 'n_runs': run_count,
            'mean_physical_requests_per_attempting_run': round(len(items) / run_count, 3),
            'input_p50': percentile(inputs, .5), 'input_p90': percentile(inputs, .9), 'input_max': max(inputs, default=None),
            'output_p50': percentile(outputs, .5), 'output_p90': percentile(outputs, .9), 'output_max': max(outputs, default=None),
            'configured_output_limits': '|'.join(map(str, sorted({row['configured_max_output_tokens'] for row in items
                                                                  if row['configured_max_output_tokens'] is not None}))),
            'truncation_count': sum(row['finish_reason'] == 'length' for row in items),
            'truncation_rate': round(sum(row['finish_reason'] == 'length' for row in items) / len(items), 6),
            'field_repair_count': sum(row['request_type'] == 'field_repair' for row in items),
            'legacy_or_full_regeneration_count': sum(row['request_type'] in {'full_regeneration', 'legacy_structural_recovery_unspecified'} for row in items),
            'transport_failure_count': sum(row['transport_status'] in {'TRANSPORT_FAILED', 'OUTCOME_UNKNOWN'} for row in items),
            'usage_missing_count': sum(row['usage_missing'] for row in items),
            'usage_missing_rate': round(sum(row['usage_missing'] for row in items) / len(items), 6),
            'input_tokens_confirmed_sum': sum(inputs), 'output_tokens_confirmed_sum': sum(outputs),
            'elapsed_p50_seconds': percentile(elapsed, .5), 'elapsed_p90_seconds': percentile(elapsed, .9),
            'elapsed_max_seconds': max(elapsed, default=None),
        })
    return rows


def write_csv(path, rows):
    if not rows:
        raise ValueError(f'no rows for {path}')
    with path.open('w', encoding='utf-8', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runs', type=Path, default=DEFAULT_RUNS)
    parser.add_argument('--out', type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    requests, runs = collect(args.runs)
    args.out.mkdir(parents=True, exist_ok=True)
    write_csv(args.out / 'historical_request_profile.csv', requests)
    write_csv(args.out / 'historical_stage_summary.csv', stage_summary(requests))
    write_csv(args.out / 'historical_run_summary.csv', runs)
    print(json.dumps({'runs': len(runs), 'physical_requests': len(requests),
                      'logical_requests': sum(row['logical_requests'] for row in runs),
                      'input_tokens_confirmed': sum(row['input_tokens_confirmed'] for row in runs),
                      'output_tokens_confirmed': sum(row['output_tokens_confirmed'] for row in runs),
                      'usage_missing_physical_requests': sum(row['usage_missing_physical_requests'] for row in runs)}, indent=2))


if __name__ == '__main__':
    main()
