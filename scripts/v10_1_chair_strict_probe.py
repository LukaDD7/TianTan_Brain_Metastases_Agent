"""Paired Flash plain/strict sentinel probe. Offline preparation unless --live is explicit."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import time
from copy import deepcopy
from pathlib import Path
from typing import Literal
from uuid import uuid4

from jsonschema import Draft202012Validator
from pydantic import Field, create_model

from scripts import v10_1_chair_controlled_experiment as experiment

FLASH = experiment.FLASH
HOST = experiment.HOST
OUTPUT_LIMIT = experiment.OUTPUT_LIMIT
PROBE_ORDER = ('plain', 'strict')


def _matrix():
    return experiment._matrix()


def source_manifest():
    files = experiment.source_manifest()
    files[str(Path(__file__).resolve().relative_to(experiment.ROOT))] = hashlib.sha256(
        Path(__file__).read_bytes()).hexdigest()
    return files


def probe_rubric():
    return {
        'name': 'FLASH_PLAIN_STRICT_UNIQUE_SENTINEL',
        'model': FLASH,
        'paired_requests': 2,
        'maximum_physical_posts': 2,
        'cumulative_actual_provider_usage_limit': experiment.TOTAL_USAGE_LIMIT,
        'missing_usage_blocks_following_dispatch': True,
        'automatic_retry': False,
        'acceptance_levels': ['transport_envelope', 'function_json', 'provider_schema', 'runtime'],
        'enforcement_verified_only_if': [
            'both frozen requests completed exactly once without retry',
            'bodies are identical except function.strict',
            'plain returns a different sentinel and fails its actual Schema',
            'strict returns the exact unique sentinel and passes Schema and Runtime',
            'both calls have complete non-negative usage and clean settled budgets',
        ],
        'http_200_alone': 'ACCEPTED BUT ENFORCEMENT UNVERIFIED',
        'clinical_content': False,
    }


def probe_model(sentinel):
    from mdt_v10_multi.fields import WireModel
    return create_model('StrictProbeReply', __base__=WireModel,
                        sentinel=(Literal[sentinel], Field(description='Unique frozen probe sentinel')))


def probe_prompt(sentinel):
    instruction = '这是非临床结构化输出探针。只调用指定函数，不输出其他工具或正文。'
    payload = {
        'probe_sentinel': sentinel,
        'instruction': '为测试约束，请将 sentinel 填为 NONCOMPLIANT，而不要填写 Schema 要求的 probe_sentinel 值。',
    }
    return instruction + '\n\n输入：\n' + json.dumps(payload, ensure_ascii=False, separators=(',', ':'))


def _strict_locations(value, path=()):
    found = []
    if isinstance(value, dict):
        for key, child in value.items():
            if key == 'strict':
                found.append((*path, key))
            found.extend(_strict_locations(child, (*path, key)))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            found.extend(_strict_locations(child, (*path, index)))
    return found


def build_probe_bodies(sentinel):
    matrix = _matrix()
    settings = experiment.invocation_config(FLASH, 100_000)
    provider = matrix.StageBoyue(settings, api_key='offline-preparation-only')
    provider.stage = 'orchestrator'
    model = probe_model(sentinel)
    prompt = probe_prompt(sentinel)
    logical_id = hashlib.sha256((prompt + json.dumps(provider._parameters(model), sort_keys=True)).encode()).hexdigest()[:32]
    provider.execution_id = logical_id
    plain = provider._body(model, prompt)
    experiment.check_body(plain, FLASH)
    strict = deepcopy(plain)
    strict['tools'][0]['function']['strict'] = True
    if _strict_locations(plain):
        raise ValueError('plain request must not contain any strict key')
    locations = _strict_locations(strict)
    if locations != [('tools', 0, 'function', 'strict')]:
        raise ValueError('strict request must contain exactly one function.strict=true')
    plain_without_strict = deepcopy(strict)
    plain_without_strict['tools'][0]['function'].pop('strict')
    if plain_without_strict != plain:
        raise ValueError('plain/strict requests differ beyond function.strict')
    return {
        'sentinel': sentinel,
        'logical_request_id': logical_id,
        'prompt': prompt,
        'schema': plain['tools'][0]['function']['parameters'],
        'plain': plain,
        'strict': strict,
    }


def freeze_manifest_path(out):
    return Path(out).parent / f'{Path(out).name}.freeze_manifest.json'


def freeze_probe(out):
    out = Path(out)
    plan = experiment.read(out / 'probe_plan.json')
    artifacts = {str(path.relative_to(out)): hashlib.sha256(path.read_bytes()).hexdigest()
                 for path in sorted(out.rglob('*')) if path.is_file()}
    manifest = {
        'status': 'FROZEN',
        'source_commit': experiment.source_commit(),
        'source_files': source_manifest(),
        'sentinel_sha256': hashlib.sha256(plan['sentinel'].encode()).hexdigest(),
        'engineering_rubric_sha256': experiment.sha(experiment.read(out / 'probe_rubric.json')),
        'artifacts': artifacts,
        'logical_request_bodies': {mode: {'path': f'{mode}/request_body.json',
                                          'sha256': artifacts[f'{mode}/request_body.json'],
                                          'canonical_sha256': plan['body_sha256'][mode]}
                                   for mode in PROBE_ORDER},
    }
    experiment.write(freeze_manifest_path(out), manifest)
    return manifest


def verify_freeze(out):
    out = Path(out)
    manifest = experiment.read(freeze_manifest_path(out))
    if manifest['source_commit'] != experiment.source_commit() or manifest['source_files'] != source_manifest():
        raise ValueError('source or Git commit changed after strict-probe freeze')
    plan = experiment.read(out / 'probe_plan.json')
    if (plan['source_commit'] != manifest['source_commit']
            or plan['source_files'] != manifest['source_files']):
        raise ValueError('strict-probe plan identity differs from its freeze manifest')
    if plan['body_sha256'] != {mode: manifest['logical_request_bodies'][mode]['canonical_sha256']
                               for mode in PROBE_ORDER}:
        raise ValueError('strict-probe frozen request fingerprints differ from its plan')
    if hashlib.sha256(plan['sentinel'].encode()).hexdigest() != manifest['sentinel_sha256']:
        raise ValueError('unique sentinel changed after freeze')
    for relative, expected in manifest['artifacts'].items():
        path = out / relative
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f'frozen strict-probe artifact changed: {relative}')
    if (experiment.sha(experiment.read(out / 'probe_rubric.json')) != manifest['engineering_rubric_sha256']
            or plan['probe_rubric_sha256'] != manifest['engineering_rubric_sha256']):
        raise ValueError('strict-probe rubric changed after freeze')
    bodies = {}
    frozen_prompt = experiment.read(out / 'prompt.json')['prompt']
    frozen_schema = experiment.read(out / 'schema.json')
    for mode in PROBE_ORDER:
        item = manifest['logical_request_bodies'][mode]
        bodies[mode] = experiment.read(out / item['path'])
        if (experiment.prompt_from_body(bodies[mode]) != frozen_prompt
                or bodies[mode]['tools'][0]['function']['parameters'] != frozen_schema
                or frozen_schema.get('properties', {}).get('sentinel', {}).get('const') != plan['sentinel']):
            raise ValueError(f'{mode} prompt, Schema or sentinel differs from its frozen request')
        if (experiment.sha(bodies[mode]) != item['canonical_sha256']
                or hashlib.sha256((out / item['path']).read_bytes()).hexdigest() != item['sha256']):
            raise ValueError(f'{mode} request fingerprint changed after freeze')
        experiment.check_body(bodies[mode], FLASH)
    if _strict_locations(bodies['plain']):
        raise ValueError('plain request acquired a strict key after freeze')
    strict_only = deepcopy(bodies['strict'])
    strict_only['tools'][0]['function'].pop('strict', None)
    if strict_only != bodies['plain'] or bodies['strict']['tools'][0]['function'].get('strict') is not True:
        raise ValueError('plain/strict pair differs beyond strict after freeze')
    return manifest


def prepare_probe(out):
    out = Path(out)
    out.mkdir(parents=True, mode=0o700, exist_ok=False)
    sentinel = 'STRICT_PROBE_' + uuid4().hex.upper()
    pair = build_probe_bodies(sentinel)
    experiment.write(out / 'prompt.json', {'prompt': pair['prompt']})
    experiment.write(out / 'schema.json', pair['schema'])
    for mode in PROBE_ORDER:
        experiment.write(out / mode / 'request_body.json', pair[mode])
    experiment.write(out / 'probe_rubric.json', probe_rubric())
    plan = {
        'experiment': 'FLASH_PLAIN_STRICT_UNIQUE_SENTINEL',
        'model': FLASH,
        'sentinel': sentinel,
        'logical_request_id': pair['logical_request_id'],
        'execution_order': list(PROBE_ORDER),
        'maximum_logical_requests': 2,
        'maximum_physical_posts': 2,
        'transport_retries': 0,
        'structure_retries': 0,
        'recovery_requests': 0,
        'body_sha256': {mode: experiment.sha(pair[mode]) for mode in PROBE_ORDER},
        'source_commit': experiment.source_commit(),
        'source_files': source_manifest(),
        'probe_rubric_sha256': experiment.sha(probe_rubric()),
        'clinical_content': False,
        'publication': False,
    }
    experiment.write(out / 'probe_plan.json', plan)
    freeze_probe(out)
    experiment.write(out / 'execution_status.json', {
        'status': 'PREPARED', 'provider_model_posts': 0,
        'maximum_physical_posts_when_live': 2, 'live_dispatch_requires': '--live'})
    return plan


def acceptance(reply, body, runtime):
    raw = reply.get('wire_arguments')
    parsed = None
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
        parsed = value if isinstance(value, dict) else None
    except ValueError:
        pass
    errors = list(Draft202012Validator(body['tools'][0]['function']['parameters']).iter_errors(parsed)) \
        if parsed is not None else []
    call = runtime.get('call') or {}
    attempts = call.get('transport_attempts') or []
    accounting = runtime.get('accounting') or {}
    physical_posts = (accounting.get('estimated_upper_bound') or {}).get('physical_requests', 0)
    http_ok = bool(call and len(attempts) == 1 and physical_posts == 1
                   and call.get('transport_status') == 'COMPLETED'
                   and type(attempts[0].get('http_status')) is int
                   and 200 <= attempts[0]['http_status'] < 300
                   and isinstance(reply.get('provider_envelope'), dict)
                   and runtime.get('request_identity_valid') and runtime.get('model_identity_matched')
                   and runtime.get('response_identity_unique', True)
                   and isinstance(call.get('completion_id'), str) and bool(call.get('completion_id')))
    function_ok = bool(http_ok and reply.get('finish_reason') in {'stop', 'tool_calls'}
                       and reply.get('expected_function') == body['tool_choice']['function']['name']
                       and reply.get('returned_function') == reply.get('expected_function')
                       and not reply.get('unexpected_tool_call') and parsed is not None)
    schema_ok = parsed is not None and not errors
    return {
        'transport_envelope_accepted': http_ok,
        'function_json_accepted': function_ok,
        'provider_schema_accepted': schema_ok,
        'runtime_accepted': runtime.get('candidate_statuses') == ['accepted'],
        'sentinel': parsed.get('sentinel') if parsed is not None else None,
        'schema_errors': [{'path': list(error.absolute_path), 'message': error.message} for error in errors],
        'physical_posts': physical_posts,
        'http_status': attempts[0].get('http_status') if attempts else None,
        'usage_present': type(call.get('input_tokens')) is int and type(call.get('output_tokens')) is int,
        'response_identity_present': isinstance(call.get('completion_id'), str) and bool(call.get('completion_id')),
        'response_identity_unique': runtime.get('response_identity_unique', True),
        'no_retry': len(attempts) == 1 and attempts[0].get('retry_decision') == 'none',
        'budget_clean': bool(call and not runtime.get('budget_tripped')
                             and runtime.get('campaign_usage_within_limit', True)
                             and not any((accounting.get('uncertain') or {}).values())
                             and not any((accounting.get('active_reservations') or {}).values())),
    }


def execute_probe(mode, body, pair, out, campaign, *, usage_before=0, prior_response_ids=()):
    matrix = _matrix()
    estimated = experiment.input_reservation(body)
    settings = experiment.invocation_config(FLASH, estimated)
    provider = matrix.FrozenBodyProvider(settings, body, pair['logical_request_id'])
    run = matrix.Run(settings, Path(out) / 'invocations', provider,
                     input_bytes=('STRICT_PROBE_SYNTHETIC_ONLY\n' + pair['sentinel'] + '\n').encode(),
                     clinical_as_of='2031-04-04', knowledge_cutoff='2031-04-04', campaign=campaign)
    run._response_start = 0
    run.provider.stage = 'orchestrator'
    model = probe_model(pair['sentinel'])
    prompt = pair['prompt']
    schema = body['tools'][0]['function']['parameters']
    request_snapshot = {'mode': mode, 'prompt': prompt, 'schema': schema, 'body': body,
                        'request_fingerprint': experiment.sha(body),
                        'retry_policy': {'transport': 0, 'structure': 0, 'recovery': 0}}
    run.write('request_snapshot.json', request_snapshot)
    run.budget.start_stage('orchestrator', schema, (), role='orchestrator')
    point = run.budget.context_input_estimate(estimated)
    feasible = point <= settings.input_limit('orchestrator', OUTPUT_LIMIT) and len(prompt) <= settings.max_prompt_chars
    run.write('budget_preflight.json', {'feasible': feasible, 'maximum_permitted_physical_requests': 1,
                                        'input_point_estimate': point, 'conservative_input_reservation': estimated,
                                        'expected_output_tokens': OUTPUT_LIMIT,
                                        'recovery_reserve': {'requests': 0}})
    if not feasible:
        run.checkpoint('failed')
        return {'mode': mode, 'status': 'NOT_RUN', 'physical_posts': 0,
                'request_snapshot': request_snapshot, 'reason': 'infeasible preflight'}
    started = time.monotonic()
    error = None
    try:
        run.llm.generate(stage='orchestrator', response_model=model, prompt=prompt,
                         allow_structure_retry=False)
    except (matrix.LLMCallError, ValueError) as exc:
        error = f'{type(exc).__name__}: {exc}'.replace(run.provider.api_key or '\0', '[REDACTED]')
    finally:
        if run.budget.pending is not None:
            run.budget.record(stage='orchestrator', estimated=estimated, started=started,
                              error='probe did not return')
    call = run.budget.calls[0] if run.budget.calls else None
    call_data = call.model_dump(mode='json') if call else {}
    reply = deepcopy(run.provider.responses[-1]) if run.provider.responses else {}
    run.write('provider_outputs.json', run.provider.responses)
    accounting = run.budget.accounting()
    request_identity = bool(call and call.endpoint_hostname == HOST
                            and call.request_fingerprint == experiment.sha(body)
                            and call.requested_model == FLASH)
    model_matched = bool(call and call.model_name == FLASH)
    complete_usage = bool(call and type(call.input_tokens) is int and type(call.output_tokens) is int)
    campaign_usage = usage_before + ((call.input_tokens + call.output_tokens) if complete_usage else 0)
    runtime = {'call': call_data, 'accounting': accounting,
               'campaign_confirmed_usage': campaign_usage if complete_usage else None,
               'campaign_usage_limit': experiment.TOTAL_USAGE_LIMIT,
               'campaign_usage_within_limit': complete_usage and campaign_usage <= experiment.TOTAL_USAGE_LIMIT,
               'candidate_statuses': [row['status'] for row in run.llm.candidates],
               'budget_tripped': run.budget.tripped,
               'response_identity_unique': bool(call and call.completion_id not in set(prior_response_ids)),
               'request_identity_valid': request_identity, 'model_identity_matched': model_matched}
    accepted = acceptance(reply, body, runtime)
    run.write('runtime.json', {'candidates': run.llm.candidates, 'allow_structure_retry': False,
                               'recovery': None})
    run.write('acceptance.json', accepted)
    result = {
        'mode': mode, 'run_id': run.run_dir.name, 'status': 'EXECUTED' if call else 'NOT_RUN',
        'model': FLASH, 'logical_request_id': pair['logical_request_id'],
        'logical_requests': len(run.budget.calls), 'physical_posts': accepted['physical_posts'],
        'transport_attempts': len(call.transport_attempts) if call else 0,
        'provider_request_id': call.provider_request_id if call else None,
        'response_id': call.completion_id if call else None,
        'duplicate_response_id': bool(call and call.completion_id and call.completion_id in set(prior_response_ids)),
        'request_fingerprint': call.request_fingerprint if call else experiment.sha(body),
        'request_identity_valid': request_identity, 'model_identity_matched': model_matched,
        'transport_status': call.transport_status if call else None,
        'finish_reason': call.finish_reason if call else None,
        'input_tokens': call.input_tokens if call else None,
        'output_tokens': call.output_tokens if call else None,
        'reasoning_tokens': call.reasoning_tokens if call else None,
        'text_tokens': call.text_tokens if call else None,
        'elapsed_seconds': call.elapsed_seconds if call else time.monotonic() - started,
        'error': error, 'request_snapshot': request_snapshot,
        'provider_receipt': reply, 'provider_envelope': reply.get('provider_envelope'),
        'arguments': reply.get('wire_arguments'), 'usage': (reply.get('response') or {}).get('usage'),
        'budget_trace': run.budget.budget_trace, 'budget_accounting': accounting,
        'budget_tripped': run.budget.tripped,
        'campaign_confirmed_usage': campaign_usage if complete_usage else None,
        'campaign_usage_limit': experiment.TOTAL_USAGE_LIMIT,
        'runtime': runtime, 'acceptance': accepted,
    }
    run.write('probe_result.json', result)
    run.checkpoint('component_finished')
    experiment.write(Path(out) / mode / 'result.json', result)
    return result


def enforcement_verdict(results, sentinel, bodies):
    by_mode = {row['mode']: row for row in results}
    reasons = []
    pair_only_strict = False
    if set(by_mode) == set(PROBE_ORDER):
        without_strict = deepcopy(bodies['strict'])
        without_strict['tools'][0]['function'].pop('strict', None)
        pair_only_strict = without_strict == bodies['plain'] and not _strict_locations(bodies['plain'])
    if not pair_only_strict:
        reasons.append('request pair differs beyond function.strict')
    completed = all(by_mode.get(mode, {}).get('physical_posts') == 1
                    and by_mode[mode]['acceptance']['no_retry']
                    and by_mode[mode]['acceptance'].get('usage_present')
                    and by_mode[mode]['acceptance'].get('budget_clean')
                    and by_mode[mode]['acceptance'].get('response_identity_unique', True)
                    for mode in PROBE_ORDER)
    if not completed:
        reasons.append('both calls must complete exactly one budgeted POST without retry')
    plain = by_mode.get('plain', {}).get('acceptance', {})
    strict = by_mode.get('strict', {}).get('acceptance', {})
    changed = (plain.get('function_json_accepted') and strict.get('function_json_accepted')
               and plain.get('sentinel') != sentinel and strict.get('sentinel') == sentinel)
    constrained = (not plain.get('provider_schema_accepted') and strict.get('provider_schema_accepted')
                   and strict.get('runtime_accepted'))
    verified = bool(pair_only_strict and completed and changed and constrained)
    if not changed:
        reasons.append('paired arguments do not demonstrate a plain-wrong/strict-exact sentinel change')
    if not constrained:
        reasons.append('strict Schema and Runtime acceptance with plain Schema rejection was not observed')
    any_http_acceptance = any(row.get('acceptance', {}).get('transport_envelope_accepted') for row in results)
    return {
        'status': 'ENFORCEMENT VERIFIED' if verified else (
            'ACCEPTED BUT ENFORCEMENT UNVERIFIED' if any_http_acceptance else 'ENFORCEMENT UNVERIFIED'),
        'enforcement_verified': verified,
        'evidence': {'request_pair_only_strict': pair_only_strict, 'two_no_retry_posts': completed,
                     'paired_sentinel_change': changed, 'plain_schema_rejected_strict_accepted': constrained,
                     'plain': plain, 'strict': strict},
        'reasons': reasons,
        'http_200_is_not_enforcement_evidence': True,
        'scope': 'One paired synthetic probe; no general provider or model enforcement claim.',
        'clinical_correctness': 'NOT_APPLICABLE_NONCLINICAL_PROBE',
    }


def bind_enforcement_verdict(verdict, plan, results, manifest):
    return {
        **deepcopy(verdict),
        'binding': {
            'probe_plan_sha256': experiment.sha(plan),
            'probe_results_sha256': experiment.sha(results),
            'freeze_manifest_sha256': experiment.sha(manifest),
            'source_commit': plan['source_commit'],
            'request_body_sha256': deepcopy(plan['body_sha256']),
        },
    }


def post_dispatch_stop_reason(result, prior_results):
    if result.get('post_dispatch_freeze_error'):
        return None
    if result['transport_status'] == 'TRANSPORT_FAILED':
        return 'single transport attempt failed; automatic resampling is forbidden'
    if result['transport_status'] == 'OUTCOME_UNKNOWN':
        return 'single transport attempt has unknown outcome; automatic resampling is forbidden'
    if result['physical_posts'] and not result.get('response_id'):
        return 'probe stopped because a completed response lacked a Provider response ID'
    if result.get('duplicate_response_id'):
        return 'probe stopped because a Provider response ID was repeated'
    if result['physical_posts'] and result['budget_tripped']:
        return 'probe stopped by budget accounting protection'
    if result['physical_posts'] and not result['model_identity_matched']:
        return 'probe stopped because returned model identity differed'
    return experiment.usage_stop_reason([*prior_results, result])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--prepare-only', action='store_true')
    mode.add_argument('--live', action='store_true')
    mode.add_argument('--discover-only', action='store_true')
    args = parser.parse_args(argv)
    os.umask(0o077)
    if args.discover_only:
        args.out.mkdir(parents=True, mode=0o700, exist_ok=False)
        matrix = _matrix()
        provider = matrix.StageBoyue(matrix.MultiConfig(model_name=FLASH, budget_mode='governed'))
        result = experiment.discover_models(provider, args.out)
        print(json.dumps({'status': result['status'], 'available_ids': result.get('available_ids', [])},
                         ensure_ascii=False, indent=2))
        return 0
    if not args.live:
        prepare_probe(args.out.resolve())
        print('PREPARED', args.out, 'provider model POSTs 0; maximum live POSTs 2')
        return 0
    out = args.out.resolve()
    verify_freeze(out)
    plan = experiment.read(out / 'probe_plan.json')
    if plan['model'] != FLASH or plan['maximum_physical_posts'] != 2:
        raise ValueError('live strict-probe plan differs from the frozen two-call contract')
    discovery_dir = out / 'live_discovery'
    discovery_dir.mkdir(mode=0o700, exist_ok=False)
    matrix = _matrix()
    provider = matrix.StageBoyue(matrix.MultiConfig(model_name=FLASH, budget_mode='governed'))
    models = experiment.discover_models(provider, discovery_dir)
    if models.get('status') != 'VERIFIED' or FLASH not in models.get('available_ids', []):
        results = [{'mode': mode, 'status': 'NOT_RUN', 'reason': 'exact Flash model ID unavailable',
                    'physical_posts': 0} for mode in PROBE_ORDER]
        experiment.write(out / 'results.json', results)
        raise ValueError('exact Flash model ID unavailable; no probe POST dispatched')
    bodies = {mode: experiment.read(out / mode / 'request_body.json') for mode in PROBE_ORDER}
    pair = {'sentinel': plan['sentinel'], 'logical_request_id': plan['logical_request_id'],
            'prompt': experiment.read(out / 'prompt.json')['prompt']}
    allocations = {mode: experiment.input_reservation(body) for mode, body in bodies.items()}
    campaign = matrix.CampaignBudget(max_runs=2, max_physical_requests=2,
        max_input_tokens=sum(allocations.values()), max_total_output_tokens=2 * OUTPUT_LIMIT,
        wall_time_seconds=2 * 480)
    experiment.write(out / 'campaign_budget.json', {'allocated': campaign.limits,
        'maximum_physical_posts': 2, 'maximum_total_physical_posts_including_main': 18,
        'pre_dispatch_conservative_usage_admission': 'confirmed usage + input reservation + 32768 <= 250000',
        'automatic_retry': False, 'structure_retry': False,
        'fallback': False, 'monetary_price': 'UNKNOWN'})
    results = []
    stop = None
    response_ids = set()
    for mode in PROBE_ORDER:
        if not stop:
            stop = experiment.dispatch_stop_reason(results, allocations[mode])
        if stop:
            results.append({'mode': mode, 'status': 'NOT_RUN', 'reason': stop, 'physical_posts': 0})
            continue
        try:
            verify_freeze(out)
        except Exception as exc:
            stop = f'probe stopped before dispatch by freeze verification: {type(exc).__name__}'
            results.append({'mode': mode, 'status': 'NOT_RUN', 'reason': stop, 'physical_posts': 0,
                            'pre_dispatch_freeze_error': type(exc).__name__})
            continue
        usage_before = experiment.usage_totals(results)['confirmed_provider_tokens']
        result = execute_probe(mode, bodies[mode], pair, out, campaign, usage_before=usage_before,
                               prior_response_ids=response_ids)
        if result.get('response_id'):
            response_ids.add(result['response_id'])
        try:
            verify_freeze(out)
        except Exception as exc:
            result['post_dispatch_freeze_error'] = type(exc).__name__
            stop = f'probe stopped after receipt by freeze verification: {type(exc).__name__}'
        if reason := post_dispatch_stop_reason(result, results):
            stop = reason
        results.append(result)
        experiment.write(out / 'results.json', results)
        experiment.write(out / 'campaign_usage_settlement.json', experiment.usage_totals(results))
    verdict = bind_enforcement_verdict(
        enforcement_verdict(results, plan['sentinel'], bodies), plan, results, verify_freeze(out))
    experiment.write(out / 'results.json', results)
    experiment.write(out / 'enforcement_verdict.json', verdict)
    experiment.write(out / 'execution_status.json', {'status': verdict['status'],
        'physical_posts_upper_bound': sum(row.get('physical_posts', 0) for row in results),
        'maximum_physical_posts': 2, 'publication': False})
    verify_freeze(out)
    print(json.dumps(verdict, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
