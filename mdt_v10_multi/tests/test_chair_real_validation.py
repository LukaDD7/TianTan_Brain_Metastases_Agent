"""Offline request, budget and restart checks for the frozen Chair component campaign."""

import hashlib
import json

import httpx
import pytest

from scripts import v10_1_chair_real_validation as campaign


def plan_for(*, reservation=40_000, comparator=True):
    invocations = {}
    for slot, condition, repeat in campaign.EXECUTION_ORDER:
        invocation = f'{slot}-{condition.lower()}{repeat}'
        invocations[invocation] = {
            'experiment_invocation_id': invocation, 'logical_request_id': f'synthetic-{invocation}',
            'body_sha256': campaign.archive.sha([slot, condition]),
            'model_slot': slot, 'model': campaign.FLASH if slot == 'flash' else campaign.COMPARATOR,
            'condition': condition, 'repeat': repeat,
            'input_reservation': reservation - campaign.OUTPUT_LIMIT, 'output_reservation': campaign.OUTPUT_LIMIT,
            'preflight_reasons': [] if comparator or slot == 'flash' else ['model missing from discovery'],
        }
    plan = {'invocations': invocations, 'execution_order': list(invocations)}
    plan['preflight'] = campaign._preflight(plan)
    return plan


def received(row, *, input_tokens=2_000, output_tokens=1_000, failure=None, status=200):
    return campaign._empty_result(row, None) | {
        'status': 'OUTCOME UNKNOWN' if failure == 'OUTCOME_UNKNOWN' else 'EXECUTED',
        'failure_kind': failure, 'http_status': status, 'outcome_unknown': failure == 'OUTCOME_UNKNOWN',
        'input_tokens': input_tokens, 'output_tokens': output_tokens,
        'logical_requests': 1, 'physical_attempts': 1, 'physical_posts_upper_bound': 1,
    }


def test_missing_usage_and_comparator_400_do_not_block_flash(tmp_path):
    plan = plan_for()
    sent = []

    def dispatch(row):
        invocation = row['experiment_invocation_id']
        sent.append(invocation)
        if invocation == 'flash-b1':
            return received(row, input_tokens=None, failure='MISSING_USAGE')
        if invocation == 'comparator-c1':
            return received(row, input_tokens=None, output_tokens=None, failure='MODEL_UNAVAILABLE', status=400)
        return received(row)

    results = campaign.run_campaign(plan, tmp_path, dispatch=dispatch)
    assert sent == ['flash-b1', 'comparator-c1', 'flash-c1', 'flash-c2', 'flash-b2']
    assert [row['failure_kind'] for row in results[:2]] == ['MISSING_USAGE', 'MODEL_UNAVAILABLE']
    assert {row['status'] for row in results if row['model'] == campaign.FLASH} == {'EXECUTED'}
    assert sum(row['status'] == 'NOT RUN' for row in results) == 3
    ledger = campaign.CampaignLedger(tmp_path, plan)
    assert ledger.totals() == {'confirmed_usage': 10_000, 'reserved_unknown_usage': 71_808,
                               'active_reservations': 0, 'remaining_capacity': 168_192,
                               'logical_requests': 5, 'physical_attempts': 5, 'physical_posts_upper_bound': 5}
    assert ledger.stop_reason is None


def test_plan_preserves_all_flash_and_revisits_deferred_comparator(tmp_path):
    plan = plan_for(reservation=50_000)
    sent = []

    def dispatch(row):
        invocation = row['experiment_invocation_id']
        sent.append(invocation)
        used = 30_000 if len(sent) <= 4 else {'flash-b2': 10_000}.get(invocation, 35_000)
        return received(row, input_tokens=used - 5_000, output_tokens=5_000)

    results = campaign.run_campaign(plan, tmp_path, dispatch=dispatch)
    assert sent == ['flash-b1', 'comparator-c1', 'flash-c1', 'comparator-b1', 'flash-c2',
                    'flash-b2', 'comparator-b2', 'comparator-c2']
    assert all(row['status'] == 'EXECUTED' for row in results)
    assert campaign.CampaignLedger(tmp_path, plan).totals()['remaining_capacity'] == 15_000


def test_unknown_prior_reservation_consumes_capacity_and_cannot_be_replayed(tmp_path):
    plan = plan_for(comparator=False)
    ledger = campaign.CampaignLedger(tmp_path, plan)
    active = 'flash-b1'
    ledger.reserve(active)
    assert ledger.totals()['active_reservations'] == 40_000
    sent = []

    def dispatch(row):
        sent.append(row['experiment_invocation_id'])
        return received(row)

    results = campaign.run_campaign(plan, tmp_path, dispatch=dispatch)
    assert sent == ['flash-c1', 'flash-c2', 'flash-b2']
    assert results[0]['outcome_unknown']
    assert results[0]['status'] == 'OUTCOME UNKNOWN'
    reopened = campaign.CampaignLedger(tmp_path, plan)
    assert reopened.totals()['active_reservations'] == 0
    assert reopened.totals()['reserved_unknown_usage'] == 40_000
    assert reopened.totals()['remaining_capacity'] == 201_000
    with pytest.raises(campaign.IntegrityError, match='cannot be recreated'):
        reopened.reserve(active)
    with pytest.raises(campaign.IntegrityError, match='cannot be settled again'):
        reopened.settle(active, results[0])
    assert campaign.run_campaign(plan, tmp_path, dispatch=dispatch) == results
    assert len(sent) == 3
    assert campaign.CampaignLedger(tmp_path, plan).totals() == reopened.totals()


def test_exact_cap_is_admitted_and_exhaustion_stops_remaining_invocations(tmp_path):
    plan = plan_for(reservation=62_500)
    sent = []

    def dispatch(row):
        sent.append(row['experiment_invocation_id'])
        return received(row, input_tokens=None, output_tokens=None, failure='OUTCOME_UNKNOWN', status=None)

    results = campaign.run_campaign(plan, tmp_path, dispatch=dispatch)
    assert sent == ['flash-b1', 'flash-c1', 'flash-c2', 'flash-b2']
    assert sum(row['status'] == 'NOT RUN' for row in results) == 4
    ledger = campaign.CampaignLedger(tmp_path, plan)
    assert ledger.totals()['remaining_capacity'] == 0
    assert ledger.totals()['reserved_unknown_usage'] == campaign.TOKEN_CAP
    assert ledger.stop_reason == 'remaining campaign token capacity exhausted'


def test_restart_persists_global_authentication_stop_and_usage_once(tmp_path):
    plan = plan_for()
    ledger = campaign.CampaignLedger(tmp_path, plan)
    first = 'flash-b1'
    ledger.reserve(first)
    row = plan['invocations'][first]
    path = campaign._result_path(tmp_path, first)
    campaign.archive.write(path, received(row, input_tokens=None, output_tokens=None,
                                         status=401, failure='AUTHENTICATION'))

    def unexpected_dispatch(row):
        pytest.fail(f'restart sent {row["experiment_invocation_id"]} after auth failure')

    results = campaign.run_campaign(plan, tmp_path, dispatch=unexpected_dispatch)
    reopened = campaign.CampaignLedger(tmp_path, plan)
    assert reopened.stop_reason == f'{first} triggered a global stop (AUTHENTICATION)'
    assert reopened.totals()['reserved_unknown_usage'] == 40_000
    assert campaign.run_campaign(plan, tmp_path, dispatch=unexpected_dispatch) == results


def test_restart_recovers_completion_id_and_flags_a_later_duplicate(tmp_path):
    plan = plan_for(comparator=False)
    ledger = campaign.CampaignLedger(tmp_path, plan)
    first = 'flash-b1'
    row = plan['invocations'][first]
    ledger.reserve(first)
    path = campaign._result_path(tmp_path, first)
    path.parent.mkdir(parents=True)
    raw = b'{"id":"completion-shared","usage":{"prompt_tokens":800,"completion_tokens":200}}'
    (path.parent / 'provider_response.body').write_bytes(raw)
    campaign.archive.write(path.parent / 'provider_response.json', {
        'http_status': 200, 'body_sha256': hashlib.sha256(raw).hexdigest(), 'bytes': len(raw),
        'experiment_invocation_id': first, 'logical_request_id': row['logical_request_id'],
        'request_sha256': row['body_sha256'], 'attempt_id': 'synthetic-interrupted-attempt', 'truncated': False,
    })
    sent = []

    def dispatch(row):
        invocation = row['experiment_invocation_id']
        sent.append(invocation)
        if invocation == 'flash-c1':
            evaluation = {f'L{i}': {'status': 'PASS', 'pass': True} for i in range(1, 11)}
            return received(row) | {'response_id': 'completion-shared', 'evaluation': evaluation,
                                    'component_pass': True, 'run_dir': f'invocations/{invocation}/synthetic-run'}
        return received(row)

    results = campaign.run_campaign(plan, tmp_path, dispatch=dispatch)
    assert sent == ['flash-c1', 'flash-c2', 'flash-b2']
    first_result, duplicate = results[0], results[2]
    assert first_result['response_id'] == 'completion-shared'
    assert first_result['failure_kind'] == 'INTERRUPTED_EVALUATION'
    assert duplicate['failure_kind'] == 'DUPLICATE_RESPONSE_ID'
    assert not duplicate['component_pass'] and not duplicate['evaluation']['L1']['pass']
    acceptance = tmp_path / duplicate['run_dir'] / 'acceptance.json'
    assert campaign.archive.read(acceptance) == duplicate['evaluation']
    reopened = campaign.CampaignLedger(tmp_path, plan)
    assert reopened.totals()['confirmed_usage'] == 10_000
    assert reopened.stop_reason is None


@pytest.fixture(scope='module')
def chair_contexts(tmp_path_factory):
    return campaign.capture_contexts(tmp_path_factory.mktemp('synthetic-contexts'))


def test_exact_frozen_bc_settings_and_unique_logical_ids(chair_contexts):
    discovery = {'status': 'VERIFIED', 'available_ids': [campaign.FLASH, campaign.COMPARATOR]}
    plan = campaign.make_plan(chair_contexts, discovery)
    assert plan['execution_order'] == ['flash-b1', 'comparator-c1', 'flash-c1', 'comparator-b1',
                                      'comparator-b2', 'flash-c2', 'comparator-c2', 'flash-b2']
    assert len({row['logical_request_id'] for row in plan['invocations'].values()}) == 8
    assert len({row['schema_sha256'] for row in plan['invocations'].values()}) == 1
    assert len({row['system_prompt_sha256'] for row in plan['invocations'].values()}) == 1
    assert len({row['input_sha256'] for row in plan['invocations'].values()}) == 2
    for slot in ('flash', 'comparator'):
        bodies = {condition: plan['invocations'][f'{slot}-{condition}1']['body'] for condition in ('b', 'c')}
        for condition, body in bodies.items():
            assert body == plan['invocations'][f'{slot}-{condition}2']['body']
        assert campaign._comparison_body(bodies['b']) == campaign._comparison_body(bodies['c'])
        assert bodies['b']['messages'][1]['content'] != bodies['c']['messages'][1]['content']
    assert plan['preflight']['full_plan_worst_case'] == sum(
        row['input_reservation'] + row['output_reservation'] for row in plan['invocations'].values())


@pytest.mark.parametrize('scenario', ['no_usage', 'schema_error', 'model_error', 'response_loss', 'credential_echo'])
def test_production_chair_request_preserves_raw_receipt_without_retry(monkeypatch, tmp_path, chair_contexts, scenario):
    key = 'offline-synthetic-credential'
    monkeypatch.setenv('BOYU_API_KEY', key)
    monkeypatch.setenv('BOYU_API_BASE', campaign.ENDPOINT.removesuffix('/chat/completions'))
    discovery = {'status': 'VERIFIED', 'available_ids': [campaign.FLASH, campaign.COMPARATOR]}
    row = campaign.make_plan(chair_contexts, discovery)['invocations']['flash-b1']
    sent = []

    def handle(request):
        sent.append(json.loads(request.content))
        if scenario == 'response_loss':
            raise httpx.RemoteProtocolError('synthetic disconnect')
        if scenario == 'model_error':
            return httpx.Response(400, json={'error': {'code': 'model_not_found'}})
        envelope = {'id': 'synthetic-completion', 'model': row['model'], 'choices': [{
            'finish_reason': 'tool_calls', 'message': {'tool_calls': [{'type': 'function', 'function': {
                'name': row['body']['tool_choice']['function']['name'], 'arguments': '{}'}}]}}]}
        if scenario != 'no_usage':
            envelope['usage'] = {'prompt_tokens': 900, 'completion_tokens': 200}
        if scenario == 'credential_echo':
            envelope['credential'] = key
        return httpx.Response(200, json=envelope)

    monkeypatch.setattr(httpx, 'AsyncHTTPTransport', lambda *, retries: httpx.MockTransport(handle))
    result = campaign.execute_one(row, chair_contexts['B'], tmp_path)
    assert sent == [row['body']]
    assert result['transport']['logical_request_id'] == row['logical_request_id']
    assert result['transport']['request_fingerprint'] == row['body_sha256']
    assert result['physical_attempts'] == result['physical_posts_upper_bound'] == 1
    assert result['failure_kind'] == {'no_usage': 'MISSING_USAGE', 'schema_error': 'COMPONENT_ACCEPTANCE',
        'model_error': 'MODEL_UNAVAILABLE', 'response_loss': 'OUTCOME_UNKNOWN', 'credential_echo': 'INTEGRITY'}[scenario]
    assert result['input_tokens'] == (900 if scenario == 'schema_error' else None)
    folder = tmp_path / 'invocations' / 'flash-b1'
    raw = folder / 'provider_response.body'
    if scenario in {'credential_echo', 'response_loss'}:
        assert not raw.exists()
    else:
        assert raw.exists()
        assert result['raw_response']['logical_request_id'] == row['logical_request_id']
        attempt, = result['transport']['transport_attempts']
        assert result['raw_response']['attempt_id'] == attempt['attempt_id']
    if scenario == 'schema_error':
        assert result['evaluation']['L2']['status'] == 'FAIL'
        assert result['evaluation']['L10']['status'] == 'PASS'
    assert all(key.encode() not in path.read_bytes() for path in folder.rglob('*') if path.is_file())
