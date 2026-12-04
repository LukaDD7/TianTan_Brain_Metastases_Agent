"""Frozen B/C Chair component campaign on the authorized synthetic Run 2 snapshot."""
from __future__ import annotations

import argparse
from copy import deepcopy
import fcntl
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import re
from types import SimpleNamespace
from uuid import uuid4

from mdt_v10.llm import BudgetExhausted, LLMCallError, ReceiptWriteError
from mdt_v10_multi.budget import MultiConfig, StageBoyue
from mdt_v10_multi.safety import assess_chair_readiness
from mdt_v10_multi.transport import decode_json, safe_id
from scripts import v10_1_chair_interface_model_matrix as archive


FLASH = 'deepseek-v4.1-flash'
COMPARATOR = 'deepseek-v4-pro'
ENDPOINT = f'https://{archive.HOST}/v1/chat/completions'
TOKEN_CAP = 250_000
PREFERRED_HEADROOM = 50_000
OUTPUT_LIMIT = 8_192
REQUEST_SECONDS = 480
FIRST_ROUND = (('flash', 'B'), ('comparator', 'C'), ('flash', 'C'), ('comparator', 'B'))
EXECUTION_ORDER = tuple((slot, condition, repeat) for repeat, sequence in
                        ((1, FIRST_ROUND), (2, reversed(FIRST_ROUND))) for slot, condition in sequence)
MAX_PHYSICAL_ATTEMPTS = len(EXECUTION_ORDER)


class IntegrityError(ReceiptWriteError):
    """An experiment artifact or request no longer matches the frozen inputs."""


def _sha_file(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _config(model, input_tokens, condition):
    return MultiConfig(model_name=model, reasoning_effort='low', budget_mode='governed',
                       max_model_requests=1, max_physical_requests=1, max_recovery_requests=0,
                       max_transport_retries=0, max_output_tokens=OUTPUT_LIMIT,
                       max_input_tokens=max(1, input_tokens), max_total_output_tokens=OUTPUT_LIMIT,
                       max_total_tokens=max(1, input_tokens) + OUTPUT_LIMIT,
                       request_timeout_seconds=REQUEST_SECONDS, wall_time_seconds=REQUEST_SECONDS,
                       finalize_reserve_seconds=0, external_tools=[], max_tool_calls=0, max_http_calls=0,
                       chair_interface='semantic', chair_projection=condition == 'C')


def _sources():
    paths = archive.source_manifest()
    for path in [Path(__file__).resolve(), archive.ROOT / 'scripts/v10_1_chair_real_acceptance.py']:
        paths[str(path.relative_to(archive.ROOT))] = _sha_file(path)
    return paths


def capture_contexts(out):
    """Use the current public Chair entry point and the same pinned upstream inputs for B and C."""
    patient = archive.FIXTURE.read_bytes()
    contexts = {}
    for condition in ('B', 'C'):
        run, prepared = archive.restore(archive.RUN2, patient, out / condition)
        run.config = run.config.model_copy(update={'chair_interface': 'semantic',
                                                   'chair_projection': condition == 'C'})
        context = archive.capture(run, lambda: run.chair(prepared, synthesis_mode='provisional'))
        audit = archive.read(run.run_dir / 'chair_handoff_audit.json')
        if (audit['projection_enabled'] != (condition == 'C')
                or not audit['retention_invariants']['passed']
                or type(context['recovery']).__name__ != 'SemanticChairRecovery'):
            raise IntegrityError(f'{condition} did not preserve the expected Chair interface and inputs')
        context.update(run=run, prepared=prepared, specialists=run.specialists, projection_audit=audit)
        contexts[condition] = context
    base, projected = (contexts[condition]['payload'] for condition in ('B', 'C'))
    if base['missing_opinions'] != projected['missing_opinions'] or base['independent_judgments'] != projected['independent_judgments']:
        raise IntegrityError('B/C have different missing opinions or independent judgments')
    return contexts


def _body(context, config):
    provider = StageBoyue(config, api_key='offline-preparation-only')
    provider.stage = 'orchestrator'
    return provider._body(context['recovery'].contract.schema, context['prompt'])


def _comparison_body(body):
    """Remove only the experimental variables, leaving tool and request parameters exact."""
    if tuple(message['role'] for message in body['messages']) != ('system', 'user'):
        raise IntegrityError('the frozen Chair request must contain the system and user messages')
    return {key: value for key, value in body.items() if key not in ('model', 'messages')} | {
        'messages': body['messages'][:1]}


def _preflight(plan):
    entries = plan['invocations']
    eligible = [key for key, row in entries.items() if not row['preflight_reasons']]
    amounts = {key: row['input_reservation'] + row['output_reservation'] for key, row in entries.items()}
    full_tokens = sum(amounts.values())
    eligible_tokens = sum(amounts[key] for key in eligible)
    return {
        'global_token_cap': TOKEN_CAP,
        'preferred_headroom': PREFERRED_HEADROOM,
        'maximum_physical_attempts': MAX_PHYSICAL_ATTEMPTS,
        'full_plan_worst_case': full_tokens,
        'full_plan_headroom': TOKEN_CAP - full_tokens,
        'all_eligible_worst_case': eligible_tokens,
        'unconditional_full_plan_feasible': len(eligible) == len(entries) and full_tokens <= TOKEN_CAP,
        'eligible_worst_case_by_model': {slot: sum(amounts[key] for key in eligible if entries[key]['model_slot'] == slot)
                                         for slot in ('flash', 'comparator')},
        'admission_policy': 'Interleave the frozen slots while protecting the remaining Flash budget. '
                            'Revisit deferred Comparator slots in their original order after the first pass.',
        'input_reservation_method': 'UTF-8 bytes of the exact frozen POST body plus 2048 tokens of overhead',
        'publication': False,
    }


def make_plan(contexts, discovery, *, flash=FLASH, comparator=COMPARATOR):
    if flash == comparator:
        raise ValueError('Flash and Comparator require separate exact Provider model IDs')
    campaign_id = uuid4().hex
    invocations = {}
    available = set(discovery.get('available_ids', [])) if discovery.get('status') == 'VERIFIED' else set()
    baseline = None
    for slot, condition, repeat in EXECUTION_ORDER:
        invocation = f'{slot}-{condition.lower()}{repeat}'
        model = flash if slot == 'flash' else comparator
        context = contexts[condition]
        body = _body(context, _config(model, 1, condition))
        basis = _comparison_body(body)
        baseline = basis if baseline is None else baseline
        if (basis != baseline or body['max_tokens'] != OUTPUT_LIMIT or body['model'] != model
                or len(body['tools']) != 1 or 'strict' in body['tools'][0]['function']
                or body['tool_choice']['function']['name'] != body['tools'][0]['function']['name']):
            raise IntegrityError('B/C differ in generation settings, prompt, tool choice or schema')
        input_tokens = archive.input_reservation(body)
        config = _config(model, input_tokens, condition)
        local_point = (input_tokens + 3) // 4 + 1024
        reasons = []
        if model not in available:
            reasons.append('exact Provider model ID was not verified by discovery')
        if local_point > config.input_limit('orchestrator', OUTPUT_LIMIT) or len(context['prompt']) > config.max_prompt_chars:
            reasons.append('runtime input limit cannot fit the request')
        model_record = discovery.get('model_records', {}).get(model) or {}
        provider_window = model_record.get('context_length')
        provider_output = model_record.get('max_output_tokens')
        if type(provider_window) is int and provider_window > 0 and input_tokens + OUTPUT_LIMIT > provider_window:
            reasons.append('conservative request exceeds the Provider-disclosed context length')
        if type(provider_output) is int and 0 < provider_output < OUTPUT_LIMIT:
            reasons.append('Provider-disclosed output cap is below the common output limit')
        invocations[invocation] = {
            'experiment_invocation_id': invocation, 'logical_request_id': archive.sha([campaign_id, invocation])[:32],
            'condition': condition, 'model_slot': slot, 'repeat': repeat, 'model': model,
            'body': body, 'body_sha256': archive.sha(body),
            'system_prompt_sha256': hashlib.sha256(body['messages'][0]['content'].encode()).hexdigest(),
            'schema_sha256': archive.sha(body['tools'][0]['function']['parameters']),
            'input_sha256': hashlib.sha256(body['messages'][1]['content'].encode()).hexdigest(),
            'input_reservation': input_tokens, 'output_reservation': OUTPUT_LIMIT,
            'input_point_estimate': local_point, 'preflight_reasons': reasons,
        }
    plan = {'campaign_id': campaign_id, 'provider_endpoint': ENDPOINT, 'models': {'flash': flash, 'comparator': comparator},
            'fixture': 'SYNTHETIC_MDT_CASE_001', 'execution_order': list(invocations), 'invocations': invocations}
    plan['preflight'] = _preflight(plan)
    return plan


def prepare(out, discovery, *, flash=FLASH, comparator=COMPARATOR):
    from scripts.v10_1_chair_real_acceptance import rubric

    out.mkdir(parents=True, mode=0o700, exist_ok=False)
    source, snapshot = _sources(), archive.input_snapshot()
    contexts = capture_contexts(out / 'preparation')
    plan = make_plan(contexts, discovery, flash=flash, comparator=comparator)
    archive.write(out / 'experiment_plan.json', plan)
    archive.write(out / 'campaign_preflight.json', plan['preflight'])
    archive.write(out / 'provider_models.json', discovery)
    archive.write(out / 'engineering_rubric.json', rubric())
    for condition, context in contexts.items():
        archive.write(out / condition / 'context.json', context['payload'])
        archive.atomic_write_text(out / condition / 'prompt.txt', context['prompt'])
        archive.write(out / condition / 'projection_audit.json', context['projection_audit'])
    frozen_paths = ['experiment_plan.json', 'campaign_preflight.json', 'provider_models.json', 'engineering_rubric.json']
    frozen_paths += [f'{condition}/{name}' for condition in contexts
                     for name in ('context.json', 'prompt.txt', 'projection_audit.json')]
    frozen = {'source_commit_at_preparation': archive.source_commit(), 'source_files': source,
              'input_snapshot': snapshot, 'artifacts': {name: _sha_file(out / name) for name in frozen_paths}}
    archive.write(out / 'freeze_manifest.json', frozen)
    verify_freeze(out, frozen)
    return plan


def verify_freeze(out, frozen):
    if archive.read(out / 'freeze_manifest.json') != frozen:
        raise IntegrityError('frozen experiment manifest changed')
    if _sources() != frozen['source_files'] or archive.input_snapshot() != frozen['input_snapshot']:
        raise IntegrityError('frozen runtime, validator, prompt or source snapshot changed')
    for name, expected in frozen['artifacts'].items():
        if _sha_file(out / name) != expected:
            raise IntegrityError(f'frozen experiment artifact changed: {name}')


class CampaignLedger:
    """One write-ahead reservation per invocation, with confirmed and unknown usage kept separate."""

    def __init__(self, out, plan):
        self.path = out / 'campaign_ledger.json'
        self.plan = plan
        self.rows = {}
        self.stop_reason = None
        if self.path.exists():
            saved = archive.read(self.path)
            if saved['plan_sha256'] != archive.sha(plan):
                raise IntegrityError('campaign ledger belongs to a different experiment plan')
            self.rows = saved['reservations']
            self.stop_reason = saved['stop_reason']

    def totals(self):
        confirmed = unknown = active = logical = attempts = posts = 0
        for invocation, state in self.rows.items():
            plan = self.plan['invocations'][invocation]
            if state['state'] == 'active':
                active += plan['input_reservation'] + plan['output_reservation']
                continue
            result = state['result']
            logical += result['logical_requests']
            attempts += result['physical_attempts']
            posts += result['physical_posts_upper_bound']
            if not result['physical_posts_upper_bound']:
                continue
            for field, reserve in (('input_tokens', 'input_reservation'), ('output_tokens', 'output_reservation')):
                if result[field] is None:
                    unknown += plan[reserve]
                else:
                    confirmed += result[field]
        return {'confirmed_usage': confirmed, 'reserved_unknown_usage': unknown,
                'active_reservations': active, 'remaining_capacity': TOKEN_CAP - confirmed - unknown - active,
                'logical_requests': logical, 'physical_attempts': attempts, 'physical_posts_upper_bound': posts}

    def save(self):
        archive.write(self.path, {'plan_sha256': archive.sha(self.plan), 'reservations': self.rows,
                                  'stop_reason': self.stop_reason, **self.totals()})

    def admission_failure(self, invocations):
        totals = self.totals()
        required = sum(self.plan['invocations'][key]['input_reservation'] +
                       self.plan['invocations'][key]['output_reservation'] for key in invocations)
        if required > totals['remaining_capacity']:
            return f'worst-case reservation {required:,} exceeds remaining capacity {totals["remaining_capacity"]:,}'
        active = sum(row['state'] == 'active' for row in self.rows.values())
        if totals['physical_attempts'] + active + len(invocations) > MAX_PHYSICAL_ATTEMPTS:
            return 'remaining physical attempt capacity is insufficient'
        return None

    def reserve(self, invocation):
        if invocation in self.rows:
            raise IntegrityError('an existing reservation cannot be recreated')
        if reason := self.admission_failure([invocation]):
            raise BudgetExhausted(reason)
        self.rows[invocation] = {'state': 'active'}
        self.save()

    def settle(self, invocation, result):
        if self.rows.get(invocation, {}).get('state') != 'active':
            raise IntegrityError('an inactive reservation cannot be settled again')
        plan = self.plan['invocations'][invocation]
        if (result['logical_request_id'] != plan['logical_request_id'] or result['body_sha256'] != plan['body_sha256']
                or result['experiment_invocation_id'] != invocation or result['model'] != plan['model']):
            raise IntegrityError('settlement does not match the exact planned logical request')
        if not (0 <= result['physical_posts_upper_bound'] <= result['physical_attempts'] <= result['logical_requests'] <= 1):
            raise IntegrityError('the original request has an invalid attempt count')
        for field in ('input_tokens', 'output_tokens'):
            value = result[field]
            if value is not None and (type(value) is not int or value < 0 or not result['physical_posts_upper_bound']):
                raise IntegrityError('the original request has invalid Provider usage')
        self.rows[invocation] = {'state': 'settled' if result['physical_posts_upper_bound'] else 'released',
                                 'result': result}
        self.stop_reason = self.stop_reason or _global_stop(self, result)
        self.save()

    def skip(self, invocation, reason):
        if invocation in self.rows:
            raise IntegrityError('a reserved invocation cannot become an unscheduled invocation')
        self.rows[invocation] = {'state': 'not_run', 'result': _empty_result(self.plan['invocations'][invocation], reason)}
        self.save()


def _empty_result(row, reason):
    keys = ('experiment_invocation_id', 'logical_request_id', 'body_sha256', 'condition', 'model_slot', 'repeat', 'model')
    return {key: row[key] for key in keys} | {'status': 'NOT RUN', 'reason': reason, 'failure_kind': None,
        'logical_requests': 0, 'physical_attempts': 0, 'physical_posts_upper_bound': 0,
        'input_tokens': None, 'output_tokens': None, 'component_pass': False}


class ComponentProvider(archive.FrozenBodyProvider):
    def complete(self, *, stage, response_model, prompt, timeout_seconds):
        actual = StageBoyue._body(self, response_model, prompt)
        actual['tools'][0]['function']['name'] = response_model.__name__
        actual['tool_choice']['function']['name'] = response_model.__name__
        if actual != self.frozen_body:
            raise IntegrityError('production request no longer matches the frozen POST body')
        return super().complete(stage=stage, response_model=response_model, prompt=prompt, timeout_seconds=timeout_seconds)


class ComponentRun(archive.Run):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.llm.generate = partial(self.llm.generate, allow_structure_retry=False)

    def reserve_after(self, stage):
        if stage != 'orchestrator':
            raise IntegrityError('the component campaign admits only Chair model requests')
        return ()


def _raw_capture(folder, run, row):
    def capture(status, body, *, truncated):
        if run.provider.api_key.encode() in body:
            raise IntegrityError('the Provider response contained an authentication credential')
        call = run.budget.pending
        if not call or not call.transport_attempts or (call.logical_request_id != row['logical_request_id']
                or call.request_fingerprint != row['body_sha256']):
            raise IntegrityError('the Provider response has no matching request receipt')
        target = folder / 'provider_response.body'
        try:
            with target.open('xb') as handle:
                handle.write(body)
                handle.flush()
                os.fsync(handle.fileno())
            archive.write(folder / 'provider_response.json', {'http_status': status, 'truncated': truncated,
                          'body_sha256': hashlib.sha256(body).hexdigest(), 'bytes': len(body),
                          'experiment_invocation_id': row['experiment_invocation_id'],
                          'logical_request_id': call.logical_request_id, 'request_sha256': call.request_fingerprint,
                          'attempt_id': call.transport_attempts[-1].attempt_id})
        except OSError as exc:
            raise ReceiptWriteError('raw Provider response could not be persisted') from exc
    return capture


def _read_raw(folder, row):
    meta_path = folder / 'provider_response.json'
    body_path = folder / 'provider_response.body'
    if not meta_path.exists():
        if body_path.exists():
            raise IntegrityError('captured Provider bytes lack a response receipt')
        return {}, {}
    meta = archive.read(meta_path)
    if (meta['experiment_invocation_id'] != row['experiment_invocation_id']
            or meta['logical_request_id'] != row['logical_request_id'] or meta['request_sha256'] != row['body_sha256']):
        raise IntegrityError('captured Provider receipt belongs to a different logical request')
    raw = body_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != meta['body_sha256'] or len(raw) != meta['bytes']:
        raise IntegrityError('captured Provider response no longer matches its fingerprint')
    try:
        envelope = decode_json(raw)
    except (ValueError, RecursionError):
        envelope = None
    return meta, envelope if isinstance(envelope, dict) else {}


def _campaign_failure(status, envelope, outcome_unknown):
    error = envelope.get('error')
    error = error if isinstance(error, dict) else {}
    code = error.get('code') or error.get('type')
    code = code.lower() if isinstance(code, str) else None
    message = error.get('message')
    message = message.lower() if isinstance(message, str) else ''
    if status in (401, 403):
        return 'AUTHENTICATION'
    if status == 400:
        if code in {'model_not_found', 'unknown_model', 'unsupported_model', 'model_not_supported', 'invalid_model'}:
            return 'MODEL_UNAVAILABLE'
        if re.search(r'\b(?:unknown model|model not found|model .{1,120} (?:does not exist|is not available))\b', message):
            return 'MODEL_UNAVAILABLE'
        if re.search(r'\b(?:this|the) model does not support\b.*\b(?:reasoning_effort|tool_choice|temperature|max_tokens)\b', message):
            return 'MODEL_CONFIGURATION_UNSUPPORTED'
        return 'HTTP_400'
    if status == 429:
        return 'RATE_LIMITED'
    if status is not None and 500 <= status < 600:
        return 'PROVIDER_WIDE_OUTAGE' if error.get('scope') == 'provider' and code in {
            'provider_unavailable', 'service_unavailable', 'gateway_unavailable'} else 'PROVIDER_HTTP_ERROR'
    if status is not None and not 200 <= status < 300:
        return f'HTTP_{status}'
    return 'OUTCOME_UNKNOWN' if outcome_unknown else None


def _usage(envelope):
    usage = envelope.get('usage')
    usage = usage if isinstance(usage, dict) else {}
    return {target: value if type(value) is int and value >= 0 else None
            for field, target in (('prompt_tokens', 'input_tokens'), ('completion_tokens', 'output_tokens'))
            for value in [usage.get(field)]}


def _possible_post(attempt):
    if (attempt.outcome_unknown or attempt.response_received or attempt.http_status is not None
            or 'REQUEST_WRITING' in attempt.phases or 'REQUEST_SENT' in attempt.phases):
        return True
    # Only observed pre-write connection phases establish that a transport error made no POST.
    return attempt.phase not in {'CONNECTING', 'CONNECTED'}


def _transport_result(row, call, meta, envelope):
    result = _empty_result(row, None)
    attempts = call.transport_attempts if call else []
    possible_posts = sum(_possible_post(attempt) for attempt in attempts)
    status_code = attempts[-1].http_status if attempts else meta.get('http_status')
    outcome_unknown = any(attempt.outcome_unknown or (_possible_post(attempt) and attempt.http_status is None)
                          for attempt in attempts)
    failure = _campaign_failure(status_code, envelope, outcome_unknown)
    usage = _usage(envelope)
    if meta and (not attempts or meta['attempt_id'] != attempts[-1].attempt_id or meta['http_status'] != status_code):
        raise IntegrityError('captured Provider response does not match the transport attempt')
    if call is not None and possible_posts:
        for name in usage:
            actual = getattr(call, name)
            if actual is not None:
                if usage[name] is not None and usage[name] != actual:
                    raise IntegrityError('Provider usage differs from the execution receipt')
                usage[name] = actual
    if failure is None:
        if not possible_posts:
            failure = 'PRE_WRITE_TRANSPORT_FAILURE' if attempts else 'LOCAL_PREFLIGHT_FAILURE'
        elif not meta:
            failure = 'MISSING_RAW_RESPONSE'
        elif any(value is None for value in usage.values()):
            failure = 'MISSING_USAGE'
    return {**result, **usage, 'status': 'EXECUTED' if possible_posts else 'NOT RUN',
            'http_status': status_code, 'outcome_unknown': outcome_unknown, 'failure_kind': failure,
            'logical_requests': int(call is not None), 'physical_attempts': len(attempts),
            'physical_posts_upper_bound': possible_posts, 'raw_response': meta or None,
            'response_id': call.completion_id if call else None,
            'transport': call.model_dump(mode='json') if call else None}


def execute_one(row, context, out, *, run_callback=None):
    """Submit one original Chair request through Run.chair with zero repair or transport retries."""
    from scripts.v10_1_chair_real_acceptance import evaluate_chair

    body = row['body']
    source = context['run']
    invocation = row['experiment_invocation_id']
    folder = out / 'invocations' / invocation
    config = _config(row['model'], row['input_reservation'], row['condition'])
    provider = ComponentProvider(config, body, row['logical_request_id'])
    provider.validate_configuration()
    if provider.url != ENDPOINT:
        raise IntegrityError('credential configuration no longer points to the frozen Provider endpoint')
    run = ComponentRun(config, folder, provider, input_bytes=archive.FIXTURE.read_bytes(),
                       clinical_as_of=source.clinical_as_of, knowledge_cutoff=source.knowledge_cutoff)
    run.specialists = deepcopy(source.specialists)
    run.evidence = deepcopy(source.evidence)
    run.retrieval.registry = SimpleNamespace(items=run.evidence)
    run.retrieval.records = deepcopy(source.retrieval.records)
    run.pharmacy_targets = deepcopy(source.pharmacy_targets)
    run.reconciliation_checks = deepcopy(source.reconciliation_checks)
    run.chair_readiness = assess_chair_readiness(run.specialists, *run.pharmacy_coverage())
    run.synthesis_mode = 'provisional'
    run.write('chair_readiness.json', run.chair_readiness)
    run.write('sources/patient.json', run.spans)
    run.write('sources/evidence.json', run.evidence)
    run.write('sources/retrieval.json', run.retrieval.records)
    run.write('invocation.json', {key: value for key, value in row.items() if key != 'body'})

    capture_raw = _raw_capture(folder, run, row)
    run.provider.synthetic_error_capture = run.provider.synthetic_response_capture = capture_raw
    draft = None
    integrity_failure = None
    try:
        draft = run.chair(context['prepared'])
    except ReceiptWriteError as exc:
        integrity_failure = str(exc)
    except (OSError, RuntimeError) as exc:
        integrity_failure = type(exc).__name__
    calls = run.budget.calls
    if len(calls) > 1:
        raise IntegrityError('single-submission component used extra logical requests')
    call = calls[0] if calls else None
    meta, envelope = _read_raw(folder, row)
    result = _transport_result(row, call, meta, envelope)
    result['run_dir'] = str(run.run_dir.relative_to(out))
    if integrity_failure or (call and call.transport_attempts and (
            call.logical_request_id != row['logical_request_id'] or call.request_fingerprint != row['body_sha256'])):
        return {**result, 'failure_kind': 'INTEGRITY', 'reason': integrity_failure or 'request identity mismatch'}

    # All work below uses this run's canonical draft and local snapshots; there is no Auditor model dispatch here.
    reply = run.provider.responses[-1] if run.provider.responses else None
    try:
        report = run.finalize(context['prepared'], draft, None).report
        evaluation = evaluate_chair(body=body, reply=reply, draft=draft, context=context, run=run, call=call,
                    observed_accepted=[candidate['status'] for candidate in run.llm.candidates] == ['accepted'],
                    readiness=run.chair_readiness, report=report)
        result['evaluation'] = evaluation
        result['component_pass'] = bool(evaluation.get('component_pass') and not result['failure_kind'])
        if run_callback is not None:
            run_callback(run, draft, context, call)
    except Exception as exc:
        result['evaluation_error'] = type(exc).__name__
        result['component_pass'] = False
    if result['failure_kind'] is None and not result['component_pass']:
        result['failure_kind'] = 'COMPONENT_ACCEPTANCE'
    return result


def _interrupted_result(row, folder):
    meta, envelope = _read_raw(folder, row)
    http_status = meta.get('http_status')
    outcome_unknown = not meta or http_status == 408 or 500 <= http_status < 600
    failure = _campaign_failure(http_status, envelope, outcome_unknown)
    return _empty_result(row, 'the previous process ended after the durable reservation') | _usage(envelope) | {
        'status': 'EXECUTED' if meta else 'OUTCOME UNKNOWN', 'http_status': http_status,
        'failure_kind': failure or 'INTERRUPTED_EVALUATION',
        'outcome_unknown': outcome_unknown, 'logical_requests': 1, 'physical_attempts': 1,
        'physical_posts_upper_bound': 1, 'raw_response': meta or None,
        'response_id': safe_id(envelope.get('id')) if meta and 200 <= http_status < 300 else None}


def _result_path(out, invocation):
    return out / 'invocations' / invocation / 'result.json'


def _acceptance_path(path, result):
    if 'evaluation' not in result or 'run_dir' not in result:
        return None
    stored = Path(result['run_dir'])
    if stored.parent != Path('invocations', path.parent.name) or stored.name == '..':
        raise IntegrityError('acceptance receipt does not belong to this invocation')
    return path.parent / stored.name / 'acceptance.json'


def _update_outputs(out, plan, ledger):
    results = [ledger.rows[key]['result'] for key in plan['execution_order']
               if key in ledger.rows and ledger.rows[key]['state'] != 'active']
    archive.write(out / 'results.json', results)
    totals = ledger.totals()
    archive.write(out / 'campaign_usage_settlement.json', totals)
    archive.write(out / 'execution_status.json', {'global_stop_reason': ledger.stop_reason, **totals,
        'planned_invocations': len(plan['execution_order']), 'recorded_results': len(results),
        'admission_order': [key for key, row in ledger.rows.items() if row['state'] != 'not_run'],
        'independent_unsubmitted_slots_with_capacity': [
            key for key in plan['execution_order'] if ledger.rows.get(key, {}).get('state') in {None, 'not_run'}
            and not plan['invocations'][key]['preflight_reasons']
            and not _model_block_reason(plan['invocations'][key], ledger)
            and not ledger.admission_failure([key])],
        'unexecuted_invocations': [row['experiment_invocation_id'] for row in results if row['status'] == 'NOT RUN'],
        'unsettled_active_invocations': [key for key, state in ledger.rows.items() if state['state'] == 'active'],
        'remaining_unrecorded_invocations': [key for key in plan['execution_order'] if key not in ledger.rows]})
    return results


def _check_result_artifacts(out, ledger):
    for invocation, state in ledger.rows.items():
        if state['state'] in ('active', 'not_run'):
            continue
        path = _result_path(out, invocation)
        if archive.read(path) != state['result']:
            raise IntegrityError(f'persisted result changed for {invocation}')
        acceptance_path = _acceptance_path(path, state['result'])
        if acceptance_path is not None and archive.read(acceptance_path) != state['result']['evaluation']:
            raise IntegrityError(f'persisted acceptance changed for {invocation}')
        _check_result_receipt(ledger.plan['invocations'][invocation], path, state['result'])


def _check_result_receipt(row, path, result):
    meta, envelope = _read_raw(path.parent, row)
    if meta != (result.get('raw_response') or {}):
        raise IntegrityError('persisted Provider body receipt changed')
    if not meta:
        return
    if (result['physical_posts_upper_bound'] != 1 or result['http_status'] != meta['http_status']
            or any(result[key] != actual for key, actual in _usage(envelope).items() if actual is not None)):
        raise IntegrityError('persisted result differs from observed HTTP status or Provider usage')
    if 200 <= meta['http_status'] < 300 and result.get('response_id') != safe_id(envelope.get('id')):
        raise IntegrityError('persisted completion ID differs from the original response')
    failure = _campaign_failure(meta['http_status'], envelope, result['outcome_unknown'])
    if failure and result['failure_kind'] not in {failure, 'INTEGRITY', 'DUPLICATE_RESPONSE_ID'}:
        raise IntegrityError('persisted result changed the Provider failure classification')


def _settle_result(ledger, invocation, path, result):
    _check_result_receipt(ledger.plan['invocations'][invocation], path, result)
    response_id = result.get('response_id')
    if (result.get('failure_kind') != 'INTEGRITY' and response_id
            and any(state.get('result', {}).get('response_id') == response_id for state in ledger.rows.values())):
        from scripts.v10_1_chair_real_acceptance import reject_completion_identity

        result.update(failure_kind='DUPLICATE_RESPONSE_ID', component_pass=False)
        if 'evaluation' in result:
            result['evaluation'] = reject_completion_identity(result['evaluation'])
    acceptance_path = _acceptance_path(path, result)
    # A restart can reconstruct this derived score from the result before settling the ledger.
    archive.write(path, result)
    if acceptance_path is not None:
        archive.write(acceptance_path, result['evaluation'])
    ledger.settle(invocation, result)


def run_campaign(plan, out, *, dispatch, verify=lambda: None, configuration_error=None):
    """Dispatch only independent admitted slots. Reconcile any interrupted slot without re-sending it."""
    with (out / '.campaign.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        ledger = CampaignLedger(out, plan)
        try:
            verify()
            _check_result_artifacts(out, ledger)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            ledger.stop_reason = f'frozen source or receipt integrity failure ({type(exc).__name__})'
        if configuration_error:
            ledger.stop_reason = ledger.stop_reason or configuration_error

        for invocation, state in list(ledger.rows.items()):
            if state['state'] != 'active':
                continue
            path = _result_path(out, invocation)
            try:
                result = archive.read(path) if path.exists() else _interrupted_result(plan['invocations'][invocation], path.parent)
                _settle_result(ledger, invocation, path, result)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                ledger.stop_reason = ledger.stop_reason or f'interrupted receipt could not be reconciled ({type(exc).__name__})'

        deferred = []
        for sequence in (plan['execution_order'], deferred):
            for invocation in sequence:
                if invocation in ledger.rows:
                    continue
                row = plan['invocations'][invocation]
                reason = (ledger.stop_reason or '; '.join(row['preflight_reasons']) or
                          _model_block_reason(row, ledger) or ledger.admission_failure([invocation]))
                if reason:
                    ledger.skip(invocation, reason)
                    continue
                if (sequence is not deferred and row['model_slot'] == 'comparator'
                        and ledger.admission_failure([invocation, *_remaining_flash(ledger)])):
                    deferred.append(invocation)
                    continue
                _dispatch_slot(ledger, out, invocation, dispatch, verify)
        ledger.save()
        return _update_outputs(out, plan, ledger)


def _dispatch_slot(ledger, out, invocation, dispatch, verify):
    row = ledger.plan['invocations'][invocation]
    try:
        verify()
    except (OSError, ValueError) as exc:
        ledger.stop_reason = f'dispatch blocked by frozen source integrity ({type(exc).__name__})'
        ledger.skip(invocation, ledger.stop_reason)
        return
    ledger.reserve(invocation)
    path = _result_path(out, invocation)
    try:
        result = dispatch(row)
    except (OSError, LLMCallError) as exc:
        try:
            result = _interrupted_result(row, path.parent)
        except (OSError, ValueError, KeyError, TypeError) as receipt_error:
            ledger.stop_reason = f'Provider receipt could not be reconciled ({type(receipt_error).__name__})'
            ledger.save()
            return
        result.update(failure_kind='INTEGRITY', reason=type(exc).__name__)
    try:
        verify()
    except (OSError, ValueError) as exc:
        result.update(failure_kind='INTEGRITY', component_pass=False, reason=type(exc).__name__)
    try:
        _settle_result(ledger, invocation, path, result)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        ledger.stop_reason = f'Provider receipt could not be settled ({type(exc).__name__})'
        ledger.save()
    _update_outputs(out, ledger.plan, ledger)


def _model_block_reason(row, ledger):
    for state in ledger.rows.values():
        previous = state.get('result') or {}
        if (previous.get('model') == row['model'] and previous.get('failure_kind') in
                {'MODEL_UNAVAILABLE', 'MODEL_CONFIGURATION_UNSUPPORTED'}):
            return f'{previous["experiment_invocation_id"]} showed a model-wide request incompatibility'
    return None


def _remaining_flash(ledger):
    return [key for key, row in ledger.plan['invocations'].items()
            if key not in ledger.rows and row['model_slot'] == 'flash'
            and not row['preflight_reasons'] and not _model_block_reason(row, ledger)]


def _global_stop(ledger, result):
    failure = result.get('failure_kind')
    if failure in {'AUTHENTICATION', 'INTEGRITY', 'PROVIDER_WIDE_OUTAGE'}:
        return f'{result["experiment_invocation_id"]} triggered a global stop ({failure})'
    if ledger.totals()['remaining_capacity'] <= 0:
        return 'remaining campaign token capacity exhausted'
    return None


def run_live(out, *, run_callback=None):
    frozen = archive.read(out / 'freeze_manifest.json')
    plan = archive.read(out / 'experiment_plan.json')
    verify = partial(verify_freeze, out, frozen)
    configuration_error = None
    contexts = None
    try:
        verify()
        provider = StageBoyue(_config(plan['models']['flash'], 1, 'B'))
        provider.validate_configuration()
        if provider.url != plan['provider_endpoint'] or provider.url != ENDPOINT:
            raise IntegrityError('configured Provider endpoint differs from the frozen campaign')
        if archive.read(out / 'provider_models.json').get('status') != 'VERIFIED':
            raise IntegrityError('unauthenticated or unavailable Provider discovery')
        contexts = capture_contexts(out / 'live_context_reconstruction')
        for row in plan['invocations'].values():
            context = contexts[row['condition']]
            if _body(context, _config(row['model'], row['input_reservation'], row['condition'])) != row['body']:
                raise IntegrityError('reconstructed request differs from the frozen body')
    except (LLMCallError, OSError, ValueError) as exc:
        # Configuration errors from the adapter and local integrity checks contain safe summaries.
        explanation = f' ({exc})' if isinstance(exc, (IntegrityError, LLMCallError)) else ''
        configuration_error = f'campaign preflight blocked by {type(exc).__name__}{explanation}'
    return run_campaign(plan, out, verify=verify, configuration_error=configuration_error,
                        dispatch=lambda row: execute_one(row, contexts[row['condition']], out, run_callback=run_callback))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--discovery', type=Path, help='Verified local Provider discovery receipt used to prepare the exact plan')
    parser.add_argument('--flash', default=FLASH)
    parser.add_argument('--comparator', default=COMPARATOR)
    parser.add_argument('--live', action='store_true', help='Execute independent slots from the already frozen plan')
    args = parser.parse_args(argv)
    os.umask(0o077)
    out = args.out.resolve()
    if args.live:
        if args.discovery or args.flash != FLASH or args.comparator != COMPARATOR:
            parser.error('live model IDs come exclusively from the frozen plan')
        results = run_live(out)
        print(json.dumps({'results': len(results), **archive.read(out / 'execution_status.json')}, ensure_ascii=False))
        return 2 if archive.read(out / 'execution_status.json')['global_stop_reason'] else 0
    if args.discovery is None:
        parser.error('prepare mode requires the local Provider discovery receipt')
    plan = prepare(out, archive.read(args.discovery), flash=args.flash, comparator=args.comparator)
    print(json.dumps(plan['preflight'], ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
