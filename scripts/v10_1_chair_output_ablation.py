"""One-shot diagnostic POSTs for the Chair output mode and narrative Schema comparison."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import fcntl
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
from uuid import uuid4

from jsonschema import Draft202012Validator
from pydantic import ValidationError

from mdt_v10 import http
from mdt_v10.llm import OutputValidationError
from mdt_v10_multi.budget import StageBoyue
from mdt_v10_multi.chair_assembly import chair_binding, chair_binding_problems
from mdt_v10_multi.recovery import SemanticChairRecovery
from mdt_v10_multi.semantic import validate_semantics
from mdt_v10_multi.transport import TransportAttempt, classify, decode_json, safe_id
from scripts import v10_1_chair_interface_model_matrix as archive
from scripts import v10_1_chair_real_validation as baseline


HISTORY = archive.ROOT / 'workspace/traces/v10_1_chair_real_validation_20261204/campaign'
CONDITIONS = {'A': ('function', False), 'B': ('function', True),
              'C': ('json', False), 'D': ('json', True)}
NARRATIVE_PROPERTIES = {
    'OverallAssessment': ('statement',),
    'ChairDisposition': ('rationale', 'difference'),
    'ChairAction': ('action', 'rationale', 'coordination', 'procedure'),
    'UnresolvedIssue': ('missing_information', 'why_it_matters', 'how_to_obtain',
                        'responsible_specialty', 'decision_branch'),
    'DrugComponent': ('name',),
}
GLOBAL_TOKENS = 250_000
HEADROOM = 50_000
PREFERRED_ACTUAL = 160_000
WAVES = {1: ('B1', 'C1', 'D1'), 2: ('A2', 'D2', 'C2', 'B2')}


def token(value):
    return value if type(value) is int and value >= 0 else None


def sha_bytes(value):
    return hashlib.sha256(value).hexdigest()


def schema_of(body):
    return body['tools'][0]['function']['parameters']


def frozen_baseline(context):
    plan_path = HISTORY / 'experiment_plan.json'
    models_path = HISTORY / 'provider_models.json'
    freeze = archive.read(HISTORY / 'freeze_manifest.json')
    row = archive.read(plan_path)['invocations']['flash-b1']
    folder = HISTORY / 'invocations/flash-b1'
    result = archive.read(folder / 'result.json')
    requests = archive.read(HISTORY / result['run_dir'] / 'roles/orchestrator/provider_requests.json')
    meta, envelope = baseline._read_raw(folder, row)
    body = row['body']
    expected_models = archive.read(models_path)['model_records']
    replay_body = baseline._body(context, baseline._config(baseline.FLASH, row['input_reservation'], 'B'))
    if (sha_bytes(plan_path.read_bytes()) != freeze['artifacts']['experiment_plan.json']
            or sha_bytes(models_path.read_bytes()) != freeze['artifacts']['provider_models.json']
            or archive.sha(body) != row['body_sha256']
            or archive.sha(schema_of(body)) != row['schema_sha256']
            or sha_bytes(body['messages'][0]['content'].encode()) != row['system_prompt_sha256']
            or sha_bytes(body['messages'][1]['content'].encode()) != row['input_sha256']
            or replay_body != body
            or row['model'] != body['model'] or body['model'] != envelope.get('model')
            or baseline.FLASH not in expected_models
            or requests != [{'logical_request_id': row['logical_request_id'],
                             'request_sha256': row['body_sha256'], 'body': body}]
            or result['physical_attempts'] != 1 or meta.get('http_status') != 200 or meta.get('truncated')):
        raise RuntimeError('historical A1 request or response identity mismatch')
    return row, meta, envelope


def relaxed_schema(schema):
    result = deepcopy(schema)
    removed = []
    properties = {'$root': (result['properties'], ('no_action_reason',))}
    properties.update({name: (result['$defs'][name]['properties'], fields)
                       for name, fields in NARRATIVE_PROPERTIES.items()})
    for definition, (fields, names) in properties.items():
        for name in names:
            node = fields[name]
            branches = node.get('anyOf', [node])
            selected = [branch for branch in branches if branch.get('type') == 'string']
            if len(selected) != 1 or selected[0].get('minLength') != 1 or selected[0].get('pattern') != r'\S':
                raise RuntimeError(f'unexpected narrative schema at {definition}/{name}')
            del selected[0]['minLength']
            del selected[0]['pattern']
            removed.append(f'{definition}/{name}')
    return result, removed


def request_body(original, condition, json_mechanism):
    mode, relax = CONDITIONS[condition]
    body = deepcopy(original)
    schema = schema_of(body)
    if relax:
        schema, _ = relaxed_schema(schema)
    if mode == 'function':
        body['tools'][0]['function']['parameters'] = schema
    else:
        function = body.pop('tools')[0]['function']
        del body['tool_choice']
        # A separate user message preserves the original context and system prompt bytes.
        body['messages'].append({'role': 'user', 'content':
            '使用相同的任务与临床输入。直接在回复正文提交一个完整 JSON 对象，'
            '其内容与该工具的参数对象完全相同。只输出 JSON。\n'
            + function['description'] + '\n'
            + json.dumps(schema, ensure_ascii=False, separators=(',', ':'))})
        if json_mechanism == 'native':
            body['response_format'] = {'type': 'json_object'}
    return body, schema


def prepare(out, context, json_mechanism, capability_tokens):
    row, meta, envelope = frozen_baseline(context)
    out.mkdir(parents=True, mode=0o700, exist_ok=False)
    history = out / 'A1'
    history.mkdir(mode=0o700)
    body = row['body']
    a1 = {'body': body, 'schema': schema_of(body), 'mode': 'function', 'relaxed': False,
          'body_sha256': row['body_sha256'], 'schema_sha256': row['schema_sha256'],
          'logical_request_id': row['logical_request_id']}
    archive.write(history / 'request.json', a1)
    (history / 'provider_response.body').write_bytes(
        (HISTORY / 'invocations/flash-b1/provider_response.body').read_bytes())
    original = evaluate(a1, envelope, context, meta['http_status'])
    original.update(origin='historical flash-b1', raw_response=meta, transport=archive.read(
        HISTORY / 'invocations/flash-b1/result.json')['transport'])
    historical_attempt, = original['transport']['transport_attempts']
    original.update(latency_ms=historical_attempt['elapsed_ms'],
                    request_sha256=a1['body_sha256'], schema_sha256=a1['schema_sha256'],
                    logical_request_id=a1['logical_request_id'], attempt_id=historical_attempt['attempt_id'],
                    provider_request_id=historical_attempt.get('provider_request_id'),
                    completion_id=historical_attempt.get('completion_id'))
    archive.write(history / 'result.json', original)
    selected = {}
    campaign_id = uuid4().hex
    for labels in WAVES.values():
        for label in labels:
            condition = label[0]
            modified, schema = request_body(body, condition, json_mechanism)
            mode, relax = CONDITIONS[condition]
            selected[label] = {'body': modified, 'schema': schema, 'mode': mode, 'relaxed': relax,
                'body_sha256': archive.sha(modified), 'schema_sha256': archive.sha(schema),
                'logical_request_id': archive.sha([campaign_id, label])[:32],
                'input_reservation': archive.input_reservation(modified),
                'output_reservation': modified['max_tokens']}
    _, changed_fields = relaxed_schema(schema_of(body))
    wave_limits = {str(wave): sum(reservation(selected[label]) for label in labels)
                   for wave, labels in WAVES.items()}
    plan = {'campaign_id': campaign_id, 'endpoint': baseline.ENDPOINT, 'model': baseline.FLASH,
            'historical_a1_verified': True, 'historical_a1': {
                key: row[key] for key in ('body_sha256', 'schema_sha256', 'system_prompt_sha256',
                                         'input_sha256', 'logical_request_id')},
            'narrative_fields_relaxed': changed_fields, 'json_mechanism': json_mechanism,
            'max_main_posts': 7, 'capability_tokens_charged': capability_tokens,
            'global_token_ceiling': GLOBAL_TOKENS, 'mandatory_headroom': HEADROOM,
            'preferred_actual_ceiling': PREFERRED_ACTUAL,
            'reservation_method': 'Exact compact POST UTF-8 bytes plus 2048 input overhead and max_tokens',
            'wave_worst_case': wave_limits, 'all_worst_case': sum(wave_limits.values()),
            'first_wave_fits': wave_limits['1'] + capability_tokens <= GLOBAL_TOKENS - HEADROOM,
            'source_sha256': archive.sha(archive.source_manifest()),
            'probe_source_sha256': sha_bytes(Path(__file__).read_bytes()), 'requests': selected}
    archive.write(out / 'plan.json', plan)
    archive.write(out / 'preflight.json', {key: value for key, value in plan.items() if key != 'requests'})
    archive.write(out / 'plan_fingerprint.json', {'sha256': archive.sha(plan)})
    return plan


def reservation(row):
    return row['input_reservation'] + row['output_reservation']


def evaluate(row, envelope, context, http_status):
    usage = envelope.get('usage')
    usage = usage if isinstance(usage, dict) else {}
    details = usage.get('completion_tokens_details')
    details = details if isinstance(details, dict) else {}
    choices = envelope.get('choices')
    choice = choices[0] if isinstance(choices, list) and len(choices) == 1 and isinstance(choices[0], dict) else {}
    message = choice.get('message')
    message = message if isinstance(message, dict) else {}
    finish = choice.get('finish_reason')
    calls = message.get('tool_calls')
    if row['mode'] == 'function':
        function = calls[0].get('function') if (isinstance(calls, list) and len(calls) == 1
                                                and isinstance(calls[0], dict)) else None
        expected = row['body']['tool_choice']['function']['name']
        mode_valid = (isinstance(function, dict) and function.get('name') == expected
                      and message.get('function_call') is None)
        raw = function.get('arguments') if mode_valid else None
        finish_ok = finish in ('stop', 'tool_calls')
    else:
        raw = message.get('content')
        mode_valid = isinstance(raw, str) and calls in (None, []) and message.get('function_call') is None
        finish_ok = finish == 'stop'
    try:
        candidate = decode_json(raw) if isinstance(raw, str) else raw
    except (ValueError, RecursionError):
        candidate = None
    model_match = envelope.get('model') == row['body']['model']
    result = {'http_status': http_status, 'actual_model': envelope.get('model'), 'model_identity_matched': model_match,
              'finish_reason': finish, 'completed_output': bool(finish_ok and mode_valid),
              'output_mode_valid': bool(mode_valid), 'json_valid': isinstance(candidate, dict),
              'assistant_text_characters': len(message['content']) if isinstance(message.get('content'), str) else None,
              'reasoning_content_characters': (len(message['reasoning_content'])
                                               if isinstance(message.get('reasoning_content'), str) else None),
              'input_tokens': token(usage.get('prompt_tokens')), 'completion_tokens': token(usage.get('completion_tokens')),
              'total_tokens': token(usage.get('total_tokens')), 'reasoning_tokens': token(details.get('reasoning_tokens')),
              'text_tokens': token(details.get('text_tokens')), 'runtime_binding': 'NOT RUN',
              'semantic_validator': 'NOT RUN', 'first_pass_accepted': False,
              'clinical_correctness': 'REQUIRES CLINICAL REVIEW'}
    if not isinstance(candidate, dict) or not mode_valid:
        return result
    wire_errors = list(Draft202012Validator(row['schema']).iter_errors(candidate))
    result['schema_errors'] = [{'path': list(error.absolute_path), 'rule': error.validator}
                               for error in wire_errors]
    result['wire_schema_valid'] = not wire_errors
    recovery = SemanticChairRecovery('orchestrator', context['schema'], context['refs'],
                                    context['payload'], validate=context['recovery'].validate)
    _, judgments = chair_binding(recovery.binding)
    binding_errors = list(chair_binding_problems(candidate, judgments))
    result['runtime_binding'] = 'REJECT' if binding_errors else 'PASS'
    result['binding_errors'] = [{'path': list(error.path), 'reason': error.reason} for error in binding_errors]
    semantics = validate_semantics(candidate, schema=row['schema'])
    result['semantic_validator'] = semantics['status']
    result['semantic_findings'] = semantics['findings']
    result['narrative_fields'] = narrative_fields(candidate, semantics)
    if finish_ok and model_match and http_status == 200:
        try:
            draft = recovery.submit(candidate, last=False)
        except (OutputValidationError, ValidationError) as exc:
            result['runtime_rejection'] = str(exc)
        else:
            result['first_pass_accepted'] = draft is not None
            if draft is not None:
                result['canonical_draft_sha256'] = archive.sha(draft.model_dump(mode='json'))
        result['runtime_validation'] = recovery.attempts
    return result


def narrative_fields(candidate, semantics):
    from mdt_v10_multi.content import assess_content

    groups = {'overall_assessment': {'statement'}, 'actions': {
        'action', 'rationale', 'coordination', 'procedure', 'prerequisites', 'risks', 'alternatives',
    }, 'specialist_dispositions': {'rationale', 'difference'}, 'unresolved_issues': {
        'missing_information', 'why_it_matters', 'how_to_obtain', 'responsible_specialty', 'decision_branch',
    }}
    findings_by_path = {}
    for finding in semantics['findings']:
        findings_by_path.setdefault(finding['path'], []).append(finding['code'])
    rows = []
    def visit(value, path, selected=False):
        if isinstance(value, dict):
            for field, child in value.items():
                target = field == 'no_action_reason' or field in groups.get(path[0] if path else '', set())
                if field == 'name' and 'components' in path:
                    target = True
                visit(child, (*path, field), target)
        elif isinstance(value, list):
            for i, child in enumerate(value):
                visit(child, (*path, i), selected)
        elif selected and isinstance(value, str):
            label = '/'.join(map(str, path))
            status, reason = assess_content(value)
            rows.append({'path': label, 'value': value, 'characters': len(value.strip()),
                         'text_assessment': status, 'text_reason': reason, 'production_findings': findings_by_path.get(label, [])})
    visit(candidate, ())
    return rows


def post(folder, row, provider):
    started = time.monotonic()
    timeout = baseline.REQUEST_SECONDS
    attempt = TransportAttempt(number=1, timeouts={'total': timeout})
    response_path = folder / 'provider_response.body'
    receipt_path = folder / 'provider_response.json'

    def capture(status, raw, *, truncated):
        if provider.api_key.encode() in raw:
            raise RuntimeError('credential reflected in response')
        with response_path.open('xb') as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        archive.write(receipt_path, {'http_status': status, 'truncated': truncated,
                       'body_sha256': sha_bytes(raw), 'bytes': len(raw), 'attempt_id': attempt.attempt_id,
                       'request_sha256': row['body_sha256'], 'logical_request_id': row['logical_request_id']})

    archive.write(folder / 'attempt_start.json', attempt)
    observer = http.observation.set((attempt, capture, provider.api_key, capture))
    try:
        http.request('POST', provider.url, json=row['body'], timeout_seconds=timeout,
                     headers={'Authorization': f'Bearer {provider.api_key}'})
    except (http.HTTPRequestError, TimeoutError) as exc:
        failure = classify(exc, attempt)
        attempt.failure_kind, attempt.outcome_unknown = failure.kind, failure.unknown
        attempt.status = 'FAILED'
    else:
        attempt.outcome_unknown = False
        attempt.status = 'COMPLETED'
    finally:
        http.observation.reset(observer)
        attempt.elapsed_ms = (time.monotonic() - started) * 1000
        archive.write(folder / 'transport.json', attempt)
    return attempt


def analyze(folder, row, context, attempt):
    meta = archive.read(folder / 'provider_response.json') if (folder / 'provider_response.json').exists() else None
    envelope = {}
    if meta:
        raw = (folder / 'provider_response.body').read_bytes()
        if (sha_bytes(raw) != meta['body_sha256'] or len(raw) != meta['bytes']
                or attempt.attempt_id != meta['attempt_id']
                or row['body_sha256'] != meta['request_sha256']
                or row['logical_request_id'] != meta['logical_request_id']):
            raise RuntimeError('response bytes no longer match their receipt')
        try:
            parsed = decode_json(raw)
        except (ValueError, RecursionError):
            parsed = None
        if isinstance(parsed, dict):
            envelope = parsed
    result = evaluate(row, envelope, context, attempt.http_status)
    result.update(origin='new one-shot POST', raw_response=meta, latency_ms=attempt.elapsed_ms,
                  request_sha256=row['body_sha256'], schema_sha256=row['schema_sha256'],
                  logical_request_id=row['logical_request_id'], attempt_id=attempt.attempt_id,
                  provider_request_id=attempt.provider_request_id, completion_id=safe_id(envelope.get('id')),
                  transport=attempt.model_dump(mode='json'))
    archive.write(folder / 'result.json', result)
    return result


def execute_wave(out, plan, context, wave, jobs):
    provider = StageBoyue(baseline._config(baseline.FLASH, 1, 'B'))
    provider.validate_configuration()
    if provider.url != plan['endpoint'] or provider.url != baseline.ENDPOINT:
        raise RuntimeError('credential configuration does not match the authorized endpoint')
    labels = WAVES[wave]
    previous = WAVES[1] if wave == 2 else ()
    spent = plan['capability_tokens_charged']
    for label in previous:
        result = archive.read(out / label / 'result.json')
        row = plan['requests'][label]
        spent += (result['input_tokens'] if result['input_tokens'] is not None else row['input_reservation'])
        spent += (result['completion_tokens'] if result['completion_tokens'] is not None else row['output_reservation'])
    reserved = sum(reservation(plan['requests'][label]) for label in labels)
    if spent >= PREFERRED_ACTUAL or spent + reserved > GLOBAL_TOKENS - HEADROOM:
        archive.write(out / f'wave_{wave}_not_run.json', {'spent_or_reserved': spent, 'requested': reserved})
        raise RuntimeError('the full balanced wave does not fit the remaining campaign envelope')
    # The lock and exclusive invocation directories survive an interrupted wave. An interrupted slot is never resent.
    if any((out / label).exists() for label in labels):
        raise RuntimeError('a requested invocation already exists')
    archive.write(out / f'wave_{wave}_admission.json', {'spent_or_reserved_before': spent,
                  'balanced_wave_reservation': reserved, 'headroom_after_reservation': GLOBAL_TOKENS - spent - reserved,
                  'admitted': list(labels), 'maximum_concurrency': jobs})
    for label in labels:
        folder = out / label
        folder.mkdir(mode=0o700)
        row = plan['requests'][label]
        if archive.sha(row['body']) != row['body_sha256']:
            raise RuntimeError('request fingerprint changed')
        archive.write(folder / 'request.json', row)
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = {label: pool.submit(post, out / label, plan['requests'][label], provider) for label in labels}
        for label, future in futures.items():
            attempt = future.result()
            analyze(out / label, plan['requests'][label], context, attempt)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out', type=Path)
    parser.add_argument('--json-mechanism', choices=('native', 'prompted'))
    parser.add_argument('--capability-tokens', type=int, default=0,
                        help='Provider usage or conservative reservation for the separate one-shot capability probe')
    parser.add_argument('--wave', type=int, choices=WAVES)
    parser.add_argument('--jobs', type=int, choices=(1, 2, 3, 4), default=1)
    args = parser.parse_args()
    if args.capability_tokens < 0:
        parser.error('capability probe usage must be nonnegative')
    if args.wave is None and args.json_mechanism is None:
        parser.error('specify --json-mechanism for an offline preflight')
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix='chair-ablation-context-') as name:
        context = baseline.capture_contexts(Path(name))['B']
        if args.wave is None:
            plan = prepare(args.out, context, args.json_mechanism, args.capability_tokens)
            print(json.dumps({key: value for key, value in plan.items() if key != 'requests'}, ensure_ascii=False))
        else:
            with (args.out / 'campaign.lock').open('a') as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                plan = archive.read(args.out / 'plan.json')
                if (archive.sha(archive.source_manifest()) != plan['source_sha256']
                        or sha_bytes(Path(__file__).read_bytes()) != plan['probe_source_sha256']
                        or archive.sha(plan) != archive.read(args.out / 'plan_fingerprint.json')['sha256']):
                    raise RuntimeError('runtime source, probe or plan changed after preflight')
                frozen_baseline(context)
                execute_wave(args.out, plan, context, args.wave, args.jobs)


if __name__ == '__main__':
    main()
