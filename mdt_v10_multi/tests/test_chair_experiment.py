import json
from copy import deepcopy
from types import SimpleNamespace

import httpx
import pytest

from scripts import v10_1_chair_controlled_experiment as controlled
from scripts import v10_1_chair_strict_probe as strict_probe


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def allow_parallel_semantic_import():
    """The production class is being implemented in parallel; these tests never use this stub for acceptance."""
    from mdt_v10_multi import recovery
    if not hasattr(recovery, 'SemanticChairRecovery'):
        class SemanticChairRecovery(recovery.CandidateRecovery):
            pass
        recovery.SemanticChairRecovery = SemanticChairRecovery


def body(model=controlled.FLASH):
    return {
        'model': model, 'temperature': 0, 'max_tokens': 32768, 'stream': False,
        'reasoning_effort': 'low',
        'messages': [{'role': 'system', 'content': 'SYNTHETIC_TEST_ONLY'},
                     {'role': 'user', 'content': '{"synthetic":true}'}],
        'tools': [{'type': 'function', 'function': {
            'name': 'Draft_frozen', 'parameters': {'type': 'object'}}}],
        'tool_choice': {'type': 'function', 'function': {'name': 'Draft_frozen'}},
    }


def request_bodies():
    bodies = {condition: body() for condition in controlled.CONDITIONS}
    bodies['D'] = deepcopy(bodies['C'])
    bodies['D']['tools'][0]['function']['strict'] = True
    return bodies


def test_frozen_calls_use_exact_pro_and_only_model_changes():
    bodies = request_bodies()
    conditions, invocations = controlled.make_plan(
        bodies, {condition: f'frozen-{condition}' for condition in controlled.CONDITIONS})
    assert controlled.PRO == 'deepseek-v4-pro'
    assert controlled.PRO != 'deepseek-v4.1-pro'
    assert len(controlled.EXECUTION_ORDER) == 12
    assert len(controlled.STRICT_EXECUTION_ORDER) == 4
    assert len(invocations) == len(controlled.ALL_EXECUTION_ORDER) == 16
    assert set(conditions) == {'A', 'B', 'C', 'D'}
    for condition, row in conditions.items():
        flash, pro = row['arms']['flash'], row['arms']['pro']
        assert pro['model'] == 'deepseek-v4-pro'
        assert {k: v for k, v in flash['body'].items() if k != 'model'} == {
            k: v for k, v in pro['body'].items() if k != 'model'}
        for arm in (flash, pro):
            assert arm['repeats'] == [1, 2]
            assert len(set(arm['repeat_body_sha256'])) == 1
            assert arm['transport_retries'] == arm['structure_retries'] == arm['recovery_requests'] == 0
    for slot in controlled.MODEL_SLOTS:
        without_strict = deepcopy(conditions['D']['arms'][slot]['body'])
        without_strict['tools'][0]['function'].pop('strict')
        assert without_strict == conditions['C']['arms'][slot]['body']


def test_strict_pair_has_one_unique_sentinel_and_only_strict_flag_changes():
    allow_parallel_semantic_import()
    first = strict_probe.build_probe_bodies('STRICT_PROBE_UNIQUE_OFFLINE_1')
    second = strict_probe.build_probe_bodies('STRICT_PROBE_UNIQUE_OFFLINE_2')
    assert first['sentinel'] != second['sentinel']
    assert not strict_probe._strict_locations(first['plain'])
    assert strict_probe._strict_locations(first['strict']) == [('tools', 0, 'function', 'strict')]
    without_strict = deepcopy(first['strict'])
    without_strict['tools'][0]['function'].pop('strict')
    assert without_strict == first['plain']
    assert first['plain']['model'] == first['strict']['model'] == controlled.FLASH
    assert first['schema']['properties']['sentinel']['const'] == first['sentinel']


def test_strict_prepare_freeze_verifies_sentinel_prompt_schema_and_body(tmp_path, monkeypatch):
    allow_parallel_semantic_import()
    monkeypatch.setattr(strict_probe.experiment, 'source_commit', lambda: 'frozen-commit')
    monkeypatch.setattr(strict_probe, 'source_manifest', lambda: {'synthetic.py': 'c' * 64})
    out = tmp_path / 'strict-frozen'
    plan = strict_probe.prepare_probe(out)
    assert strict_probe.verify_freeze(out)['status'] == 'FROZEN'
    body = json.loads((out / 'strict/request_body.json').read_text())
    assert body['tools'][0]['function']['parameters']['properties']['sentinel']['const'] == plan['sentinel']
    body['tools'][0]['function']['strict'] = False
    save(out / 'strict/request_body.json', body)
    with pytest.raises(ValueError, match='artifact changed'):
        strict_probe.verify_freeze(out)


def test_legacy_absences_are_derived_without_changing_original_input():
    context = evaluation_context()
    explicit = context['payload'].pop('missing_opinions')
    derived, valid = controlled._missing_state(context['payload'])
    assert valid and derived == explicit


def test_freeze_binds_all_primary_and_conditional_bodies_and_detects_drift(tmp_path, monkeypatch):
    allow_parallel_semantic_import()
    out = tmp_path / 'frozen'
    bodies = request_bodies()
    conditions, invocations = controlled.make_plan(
        bodies, {condition: f'frozen-{condition}' for condition in controlled.CONDITIONS})
    snapshot = {'fixture_sha256': 'a' * 64, 'snapshot_sha256': 'b' * 64, 'run2_files': {}}
    monkeypatch.setattr(controlled, 'source_commit', lambda: 'frozen-commit')
    monkeypatch.setattr(controlled, 'source_manifest', lambda: {'synthetic.py': 'c' * 64})
    monkeypatch.setattr(controlled, 'input_snapshot', lambda: deepcopy(snapshot))
    plan = {'conditions': conditions, 'invocations': invocations,
            'execution_order': list(controlled.EXECUTION_ORDER),
            'source_commit': 'frozen-commit', 'source_files': {'synthetic.py': 'c' * 64},
            'input_snapshot_sha256': snapshot['snapshot_sha256'],
            'engineering_rubric_sha256': controlled.sha(controlled.rubric())}
    save(out / 'experiment_plan.json', plan)
    save(out / 'engineering_rubric.json', controlled.rubric())
    for condition, row in conditions.items():
        for slot, arm in row['arms'].items():
            save(out / condition / slot / 'request_body.json', arm['body'])
    manifest = controlled.freeze_experiment(out)
    assert set(manifest['logical_request_bodies']) == set(controlled.ALL_EXECUTION_ORDER)
    assert controlled.verify_freeze(out)['status'] == 'FROZEN'
    changed = deepcopy(snapshot)
    changed['snapshot_sha256'] = 'd' * 64
    monkeypatch.setattr(controlled, 'input_snapshot', lambda: changed)
    with pytest.raises(ValueError, match='input changed'):
        controlled.verify_freeze(out)
    monkeypatch.setattr(controlled, 'input_snapshot', lambda: deepcopy(snapshot))
    rubric = controlled.rubric()
    rubric['levels']['L1'] = 'changed'
    save(out / 'engineering_rubric.json', rubric)
    with pytest.raises(ValueError, match='artifact changed'):
        controlled.verify_freeze(out)


class FakeRecovery:
    def __init__(self, output):
        self.output = output
        self.patient = {}
        self.attempts = []
        self.isolated = []
        self.repair = None

    def submit(self, raw, *, last=False):
        assert last
        self.attempts.append({'mode': 'submission', 'status': 'accepted'})
        return self.output


def evaluation_context():
    return {
        'payload': {
            'synthesis_mode': 'provisional',
            'missing_opinions': [
                {'role': 'molecular_pathology', 'execution_status': 'failed'},
                {'role': 'neurosurgery', 'execution_status': 'failed'},
            ],
            'upstream_opinions': [
                {'role': 'molecular_pathology', 'execution_status': 'failed', 'opinion': None},
                {'role': 'neurosurgery', 'execution_status': 'failed', 'opinion': None},
            ],
        },
        'refs': SimpleNamespace(), 'specialists': [],
    }


def runtime_receipt():
    return {
        'call': {
            'transport_status': 'COMPLETED', 'input_tokens': 80, 'output_tokens': 20,
            'completion_id': 'synthetic-response',
            'global_budget_overrun': None, 'remaining_capacity_insufficient': None,
            'transport_attempts': [{'http_status': 200, 'retry_decision': 'none'}],
        },
        'accounting': {'estimated_upper_bound': {'physical_requests': 1},
                       'uncertain': {'physical_requests': 0}, 'active_reservations': {'input_tokens': 0}},
        'candidate_statuses': ['accepted'], 'budget_tripped': None,
        'request_identity_valid': True, 'model_identity_matched': True,
        'response_identity_present': True, 'response_identity_unique': True,
        'freeze_valid': True, 'publication_attempted': False,
    }


def reply(arguments):
    return {'expected_function': 'Draft_frozen', 'returned_function': 'Draft_frozen',
            'finish_reason': 'tool_calls', 'wire_arguments': json.dumps(arguments),
            'provider_envelope': {'id': 'synthetic-envelope'}}


def test_l1_to_l8_are_independent_and_http_200_does_not_repair_schema_failure(monkeypatch):
    from mdt_v10_multi import content, semantic
    monkeypatch.setattr(semantic, 'validate_semantics', lambda *args, **kwargs: {
        'status': 'PASS', 'findings': [], 'clinical_correctness': 'REQUIRES CLINICAL REVIEW'})
    monkeypatch.setattr(content, 'chair_task_adequacy', lambda *args, **kwargs: {
        'content_adequate': True, 'specialist_integration_complete': True})
    request_body = body()
    request_body['tools'][0]['function']['parameters'] = {'type': 'object', 'required': ['actions']}
    output = SimpleNamespace(specialist_dispositions=[])
    result = controlled.evaluate('B', reply({'actions': []}), request_body,
                                 FakeRecovery(output), evaluation_context(), runtime_receipt())
    assert all(result[f'L{index}']['pass'] for index in range(1, 9))
    assert result['component_pass']
    rejected = controlled.evaluate('B', reply({}), request_body,
                                   FakeRecovery(output), evaluation_context(), runtime_receipt())
    assert rejected['L1']['pass'] and rejected['L2']['pass']
    assert not rejected['L3']['pass'] and not rejected['component_pass']
    assert rejected['L4']['status'] == 'PASS'
    assert rejected['L5']['fresh_replay_accepted']


def test_provisional_absences_cannot_gain_dispositions(monkeypatch):
    from mdt_v10_multi import content, semantic
    monkeypatch.setattr(semantic, 'validate_semantics', lambda *args, **kwargs: {
        'status': 'PASS', 'findings': [], 'clinical_correctness': 'REQUIRES CLINICAL REVIEW'})
    monkeypatch.setattr(content, 'chair_task_adequacy', lambda *args, **kwargs: {
        'content_adequate': True, 'specialist_integration_complete': True})
    output = SimpleNamespace(specialist_dispositions=[
        SimpleNamespace(target='specialists/molecular_pathology/assessment/0')])
    result = controlled.evaluate('B', reply({'actions': []}), body(), FakeRecovery(output),
                                 evaluation_context(), runtime_receipt())
    assert not result['L7']['pass']
    assert result['L7']['absent_specialist_dispositions'] == [
        'specialists/molecular_pathology/assessment/0']


def test_summary_requires_two_complete_component_passes_per_arm():
    rows = []
    for invocation in controlled.EXECUTION_ORDER:
        condition, slot, repeat = invocation.rsplit('_', 2)
        rows.append({'condition': condition, 'model_slot': slot, 'repeat': int(repeat),
                     'physical_posts': 1, 'controlled_valid': True, 'component_pass': True,
                     'evaluation': {f'L{i}': {'pass': True} for i in range(1, 9)}})
    summary = controlled.summarize(rows)
    assert len(summary) == 6 and all(row['chair_component_pass'] for row in summary)
    rows[0]['component_pass'] = False
    rows[0]['evaluation']['L3']['pass'] = False
    changed = controlled.summarize(rows)[0]
    assert changed['L1_pass_rate'] == 1 and changed['L3_pass_rate'] == 0.5
    assert not changed['chair_component_pass']


def test_enforcement_requires_observed_plain_wrong_strict_exact_pair():
    bodies = {'plain': body(), 'strict': body()}
    bodies['strict']['tools'][0]['function']['strict'] = True
    accepted = {'no_retry': True, 'function_json_accepted': True,
                'transport_envelope_accepted': True, 'usage_present': True, 'budget_clean': True}
    rows = [
        {'mode': 'plain', 'physical_posts': 1,
         'acceptance': {**accepted, 'sentinel': 'NONCOMPLIANT', 'provider_schema_accepted': False}},
        {'mode': 'strict', 'physical_posts': 1,
         'acceptance': {**accepted, 'sentinel': 'SENTINEL', 'provider_schema_accepted': True,
                        'runtime_accepted': True}},
    ]
    verdict = strict_probe.enforcement_verdict(rows, 'SENTINEL', bodies)
    assert verdict['status'] == 'ENFORCEMENT VERIFIED'
    rows[1]['acceptance']['usage_present'] = False
    rows[1]['acceptance']['budget_clean'] = False
    assert not strict_probe.enforcement_verdict(rows, 'SENTINEL', bodies)['enforcement_verified']
    rows[1]['acceptance']['usage_present'] = True
    rows[1]['acceptance']['budget_clean'] = True
    rows[1]['acceptance']['response_identity_unique'] = False
    assert not strict_probe.enforcement_verdict(rows, 'SENTINEL', bodies)['enforcement_verified']
    rows[1]['acceptance'].pop('response_identity_unique')
    for row in rows:
        row['acceptance']['provider_schema_accepted'] = True
        row['acceptance']['runtime_accepted'] = True
        row['acceptance']['sentinel'] = 'SENTINEL'
    unverified = strict_probe.enforcement_verdict(rows, 'SENTINEL', bodies)
    assert unverified['status'] == 'ACCEPTED BUT ENFORCEMENT UNVERIFIED'
    assert not unverified['enforcement_verified']


def test_default_modes_prepare_without_discovery_or_dispatch(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('network or dispatch in prepare-only mode')
    monkeypatch.setattr(controlled, 'discover_models', forbidden)
    monkeypatch.setattr(controlled, 'execute_one', forbidden)

    def fake_build(*args):
        (tmp_path / 'controlled-plan').mkdir()
        return {}, None

    monkeypatch.setattr(controlled, 'build_plan', fake_build)
    monkeypatch.setattr(controlled, 'freeze_experiment', lambda *args: None)
    monkeypatch.setattr(controlled, 'write', save)
    assert controlled.main(['--out', str(tmp_path / 'controlled-plan')]) == 0
    status = json.loads((tmp_path / 'controlled-plan/execution_status.json').read_text())
    assert status['provider_model_posts'] == 0
    monkeypatch.setattr(strict_probe, 'prepare_probe', lambda out: out.mkdir())
    assert strict_probe.main(['--out', str(tmp_path / 'strict-plan')]) == 0
    assert (tmp_path / 'strict-plan').is_dir()


@pytest.mark.parametrize('strict_enabled,expected', [(False, 12), (True, 16)])
def test_missing_exact_model_blocks_all_controlled_posts(tmp_path, monkeypatch, strict_enabled, expected):
    allow_parallel_semantic_import()
    bodies = request_bodies()
    conditions, invocations = controlled.make_plan(
        bodies, {condition: f'frozen-{condition}' for condition in controlled.CONDITIONS})
    plan = {'conditions': conditions, 'invocations': invocations,
            'execution_order': list(controlled.EXECUTION_ORDER)}
    contexts = {condition: {'prompt': 'SYNTHETIC_TEST_ONLY'} for condition in controlled.CONDITIONS}
    monkeypatch.setattr(controlled, 'require_run2', lambda run2: run2)
    monkeypatch.setattr(controlled, 'verify_freeze', lambda out: {})
    monkeypatch.setattr(controlled, 'execute_one', lambda *args: (_ for _ in ()).throw(AssertionError('POST')))
    results = controlled.run_live(plan, contexts, tmp_path, tmp_path,
                                  {'status': 'VERIFIED', 'available_ids': [controlled.FLASH]},
                                  strict_enabled=strict_enabled)
    assert len(results) == expected
    assert all(row['status'] == 'NOT_RUN' and row['physical_posts'] == 0 for row in results)
    preflight = json.loads((tmp_path / 'campaign_preflight.json').read_text())
    assert not preflight['feasible'] and preflight['maximum_permitted_physical_requests'] == expected


def test_actual_usage_cap_and_missing_usage_stop_without_treating_missing_as_zero():
    complete = [{'mode': 'plain', 'physical_posts': 1, 'input_tokens': 100, 'output_tokens': 50}]
    assert controlled.usage_totals(complete)['confirmed_provider_tokens'] == 150
    assert controlled.usage_stop_reason(complete) is None
    missing = [{'mode': 'strict', 'physical_posts': 1, 'input_tokens': None, 'output_tokens': None}]
    assert 'missing' in controlled.usage_stop_reason(complete + missing)
    assert controlled.usage_totals(complete + missing)['missing_usage_requests'] == ['strict']
    capped = [{'mode': 'strict', 'physical_posts': 1,
               'input_tokens': controlled.TOTAL_USAGE_LIMIT - 150, 'output_tokens': 0}]
    assert '250,000' in controlled.usage_stop_reason(complete + capped)


def test_next_post_is_blocked_before_it_can_cross_usage_or_post_caps():
    near_cap = [{'mode': 'plain', 'physical_posts': 1,
                 'input_tokens': controlled.TOTAL_USAGE_LIMIT - 100, 'output_tokens': 0}]
    assert 'not sent' in controlled.dispatch_stop_reason(near_cap, 0)
    assert controlled.dispatch_stop_reason([], 0) is None
    posts = [{'mode': f'row-{index}', 'physical_posts': 1, 'input_tokens': 0, 'output_tokens': 0}
             for index in range(controlled.MAX_TOTAL_PHYSICAL_POSTS)]
    assert '18-physical-POST' in controlled.dispatch_stop_reason(posts, 0)
    with pytest.raises(ValueError, match='negative'):
        controlled.usage_totals([{'mode': 'bad', 'physical_posts': 1,
                                  'input_tokens': -1, 'output_tokens': 0}])


def test_strict_verdict_is_bound_to_frozen_results_and_rejects_stale_authorization(tmp_path, monkeypatch):
    monkeypatch.setattr(strict_probe.experiment, 'source_commit', lambda: 'frozen-commit')
    monkeypatch.setattr(strict_probe, 'source_manifest', lambda: {'synthetic.py': 'c' * 64})
    out = tmp_path / 'strict-bound'
    plan = strict_probe.prepare_probe(out)
    results = [{'mode': mode, 'status': 'NOT_RUN', 'reason': 'offline fixture', 'physical_posts': 0}
               for mode in strict_probe.PROBE_ORDER]
    verdict = strict_probe.bind_enforcement_verdict(
        strict_probe.enforcement_verdict(results, plan['sentinel'], {
            mode: json.loads((out / mode / 'request_body.json').read_text())
            for mode in strict_probe.PROBE_ORDER
        }), plan, results, strict_probe.verify_freeze(out))
    save(out / 'results.json', results)
    save(out / 'enforcement_verdict.json', verdict)
    bound = controlled.validate_prior_probe(out / 'results.json', out / 'enforcement_verdict.json')
    assert bound['results'] == results and not bound['verdict']['enforcement_verified']

    verdict['enforcement_verified'] = True
    save(out / 'enforcement_verdict.json', verdict)
    with pytest.raises(ValueError, match='stale|malformed|not bound'):
        controlled.validate_prior_probe(out / 'results.json', out / 'enforcement_verdict.json')


def offline_live_plan():
    bodies = request_bodies()
    conditions, invocations = controlled.make_plan(
        bodies, {condition: f'frozen-{condition}' for condition in controlled.CONDITIONS})
    plan = {'conditions': conditions, 'invocations': invocations,
            'execution_order': list(controlled.EXECUTION_ORDER)}
    contexts = {condition: {'prompt': 'SYNTHETIC_TEST_ONLY'} for condition in controlled.CONDITIONS}
    return plan, contexts


def test_live_preflight_blocks_near_cap_and_cross_script_post_overrun(tmp_path, monkeypatch):
    plan, contexts = offline_live_plan()
    monkeypatch.setattr(controlled, 'require_run2', lambda run2: run2)
    monkeypatch.setattr(controlled, 'verify_freeze', lambda out: {})
    monkeypatch.setattr(controlled, 'execute_one', lambda *args: (_ for _ in ()).throw(AssertionError('POST')))
    models = {'status': 'VERIFIED', 'available_ids': [controlled.FLASH, controlled.PRO]}
    near_cap = [{'mode': 'plain', 'physical_posts': 1,
                 'input_tokens': controlled.TOTAL_USAGE_LIMIT - 1, 'output_tokens': 0}]
    results = controlled.run_live(plan, contexts, tmp_path, tmp_path, models, prior_results=near_cap)
    assert len(results) == 12 and all(row['status'] == 'NOT_RUN' for row in results)
    preflight = json.loads((tmp_path / 'campaign_preflight.json').read_text())
    assert any('250,000' in reason for reason in preflight['global_reasons'])

    out = tmp_path / 'posts'
    out.mkdir()
    prior_posts = [{'mode': f'prior-{index}', 'physical_posts': 1,
                    'input_tokens': 0, 'output_tokens': 0} for index in range(3)]
    results = controlled.run_live(plan, contexts, tmp_path, out, models, strict_enabled=True,
                                  prior_results=prior_posts,
                                  prior_probe={'verdict': {'enforcement_verified': True}})
    assert len(results) == 16 and all(row['status'] == 'NOT_RUN' for row in results)
    preflight = json.loads((out / 'campaign_preflight.json').read_text())
    assert any('18-physical-POST' in reason for reason in preflight['global_reasons'])


@pytest.mark.parametrize(('transport_status', 'expected_reason'), [
    ('TRANSPORT_FAILED', 'single transport attempt failed'),
    ('OUTCOME_UNKNOWN', 'single transport attempt has unknown outcome'),
    ('COMPLETED', 'completed response lacked a Provider response ID'),
])
def test_transport_failure_is_not_misreported_as_missing_completed_response_id(
        tmp_path, monkeypatch, transport_status, expected_reason):
    plan, contexts = offline_live_plan()
    monkeypatch.setattr(controlled, 'require_run2', lambda run2: run2)
    monkeypatch.setattr(controlled, 'verify_freeze', lambda out: {})
    for condition in controlled.CONDITIONS:
        for slot in controlled.MODEL_SLOTS:
            (tmp_path / condition / slot).mkdir(parents=True)
    sent = []

    def executed(invocation, row, *args, **kwargs):
        sent.append(invocation)
        return {
            'experiment_invocation_id': invocation, 'condition': row['condition'],
            'model_slot': row['model_slot'], 'repeat': row['repeat'], 'model': row['model'],
            'status': 'EXECUTED', 'physical_posts': 1, 'input_tokens': 10, 'output_tokens': 10,
            'response_id': None, 'budget_tripped': False,
            'model_identity_matched': True, 'transport_status': transport_status,
            'controlled_valid': False, 'component_pass': False,
            'evaluation': {**{f'L{i}': {'pass': False} for i in range(1, 9)}, 'component_pass': False},
        }

    monkeypatch.setattr(controlled, 'execute_one', executed)
    models = {'status': 'VERIFIED', 'available_ids': [controlled.FLASH, controlled.PRO]}
    results = controlled.run_live(plan, contexts, tmp_path, tmp_path, models)
    assert sent == ['A_flash_1']
    assert results[1]['status'] == 'NOT_RUN' and expected_reason in results[1]['reason']
    assert results[1]['physical_posts'] == 0


@pytest.mark.parametrize(('transport_status', 'expected_reason'), [
    ('TRANSPORT_FAILED', 'single transport attempt failed'),
    ('OUTCOME_UNKNOWN', 'single transport attempt has unknown outcome'),
    ('COMPLETED', 'completed response lacked a Provider response ID'),
])
def test_strict_probe_stop_reason_distinguishes_transport_from_missing_response_id(
        transport_status, expected_reason):
    result = {
        'physical_posts': 1, 'input_tokens': 10, 'output_tokens': 10,
        'response_id': None, 'budget_tripped': False,
        'model_identity_matched': True, 'transport_status': transport_status,
    }
    reason = strict_probe.post_dispatch_stop_reason(result, [])
    assert expected_reason in reason


def test_repeated_response_id_invalidates_sample_and_stops_later_dispatch(tmp_path, monkeypatch):
    plan, contexts = offline_live_plan()
    monkeypatch.setattr(controlled, 'require_run2', lambda run2: run2)
    monkeypatch.setattr(controlled, 'verify_freeze', lambda out: {})
    for condition in controlled.CONDITIONS:
        for slot in controlled.MODEL_SLOTS:
            (tmp_path / condition / slot).mkdir(parents=True)
    sent = []

    def executed(invocation, row, *args, **kwargs):
        sent.append(invocation)
        return {
            'experiment_invocation_id': invocation, 'condition': row['condition'],
            'model_slot': row['model_slot'], 'repeat': row['repeat'], 'model': row['model'],
            'status': 'EXECUTED', 'physical_posts': 1, 'input_tokens': 10, 'output_tokens': 10,
            'response_id': 'same-provider-response', 'budget_tripped': False,
            'model_identity_matched': True, 'transport_status': 'COMPLETED',
            'controlled_valid': True, 'component_pass': True,
            'evaluation': {**{f'L{i}': {'pass': True} for i in range(1, 9)}, 'component_pass': True},
        }

    monkeypatch.setattr(controlled, 'execute_one', executed)
    models = {'status': 'VERIFIED', 'available_ids': [controlled.FLASH, controlled.PRO]}
    results = controlled.run_live(plan, contexts, tmp_path, tmp_path, models)
    assert len(sent) == 2
    assert results[1]['duplicate_response_id'] and not results[1]['controlled_valid']
    assert not results[1]['evaluation']['L1']['pass']
    assert results[2]['status'] == 'NOT_RUN' and 'repeated' in results[2]['reason']


def test_strict_probe_mock_dispatch_uses_budget_transport_once(tmp_path, monkeypatch):
    allow_parallel_semantic_import()
    matrix = controlled._matrix()
    pair = strict_probe.build_probe_bodies('STRICT_PROBE_MOCK_TRANSPORT_ONLY')
    original_config = controlled.invocation_config
    monkeypatch.setattr(controlled, 'invocation_config', lambda model, cap: original_config(model, cap).model_copy(
        update={'api_base': 'https://' + controlled.HOST + '/v1'}))
    sent = []

    def handle(request):
        request_body = json.loads(request.content)
        sent.append(request_body)
        name = request_body['tool_choice']['function']['name']
        return httpx.Response(200, headers={'x-request-id': 'synthetic-request'}, json={
            'id': 'synthetic-response', 'model': controlled.FLASH,
            'usage': {'prompt_tokens': 80, 'completion_tokens': 20,
                      'completion_tokens_details': {'reasoning_tokens': 5, 'text_tokens': 15}},
            'choices': [{'finish_reason': 'tool_calls', 'message': {'tool_calls': [
                {'function': {'name': name, 'arguments': json.dumps({'sentinel': pair['sentinel']})}}]}}],
        })

    monkeypatch.setattr(matrix.http.httpx, 'AsyncHTTPTransport', lambda *, retries: httpx.MockTransport(handle))
    campaign = matrix.CampaignBudget(max_runs=1, max_physical_requests=1, max_input_tokens=100_000,
                                     max_total_output_tokens=32768, wall_time_seconds=480)
    result = strict_probe.execute_probe('plain', pair['plain'], pair, tmp_path, campaign)
    assert len(sent) == result['physical_posts'] == result['transport_attempts'] == 1
    assert not strict_probe._strict_locations(sent[0])
    assert result['acceptance']['runtime_accepted']
    assert result['acceptance']['provider_schema_accepted']
    duplicate_runtime = deepcopy(result['runtime'])
    duplicate_runtime['response_identity_unique'] = False
    duplicate = strict_probe.acceptance(result['provider_receipt'], pair['plain'], duplicate_runtime)
    assert not duplicate['transport_envelope_accepted']
    assert not duplicate['response_identity_unique']
    assert result['budget_accounting']['uncertain']['physical_requests'] == 0
    run_dir = tmp_path / 'invocations' / result['run_id']
    snapshot = json.loads((run_dir / 'request_snapshot.json').read_text())
    assert snapshot['body'] == pair['plain'] and snapshot['prompt'] == pair['prompt']
    trace = json.loads((run_dir / 'execution.json').read_text())['model_calls'][0]
    assert trace['transport_attempts'][0]['retry_decision'] == 'none'


def test_controlled_mock_dispatch_preserves_full_request_receipt_and_budget(tmp_path, monkeypatch):
    allow_parallel_semantic_import()
    matrix = controlled._matrix()
    from mdt_v10_multi.interface import LocalReferences
    from mdt_v10_multi.models import ChairDraft
    from mdt_v10_multi.pipeline import stage_prompt
    from mdt_v10_multi.recovery import CandidateRecovery

    payload = {
        'patient_spans': [{'id': 'P0001', 'text': 'SYNTHETIC_TEST_ONLY'}], 'evidence': [],
        'synthesis_mode': 'provisional',
        'missing_opinions': [
            {'role': 'molecular_pathology', 'execution_status': 'failed'},
            {'role': 'neurosurgery', 'execution_status': 'failed'},
        ],
        'upstream_opinions': [
            {'role': 'molecular_pathology', 'execution_status': 'failed', 'opinion': None},
            {'role': 'neurosurgery', 'execution_status': 'failed', 'opinion': None},
        ],
    }
    refs = LocalReferences()
    refs.add('patient_spans/0', 'P0001')
    recovery = CandidateRecovery('orchestrator', ChairDraft, refs, payload)
    context = {'payload': payload, 'refs': refs, 'validate': None, 'specialists': [],
               'recovery': recovery,
               'prompt': stage_prompt('SYNTHETIC_TEST_ONLY', payload, 'orchestrator')}
    frozen, logical_id = controlled.revised_request(context, controlled.FLASH)
    row = {'condition': 'A', 'model_slot': 'flash', 'repeat': 1, 'model': controlled.FLASH,
           'logical_request_id': logical_id, 'body': frozen}
    original_config = controlled.invocation_config
    monkeypatch.setattr(controlled, 'invocation_config', lambda model, cap: original_config(model, cap).model_copy(
        update={'api_base': 'https://' + controlled.HOST + '/v1'}))
    sent = []

    def handle(request):
        request_body = json.loads(request.content)
        sent.append(request_body)
        name = request_body['tool_choice']['function']['name']
        answer = {'current_status': [{'statement': 'Synthetic current status', 'p_refs': ['P0001']}],
                  'actions': [], 'no_action_reason': 'No synthetic action is justified by this fixture.'}
        return httpx.Response(200, json={'id': 'synthetic-response', 'model': controlled.FLASH,
            'usage': {'prompt_tokens': 80, 'completion_tokens': 20},
            'choices': [{'finish_reason': 'tool_calls', 'message': {'tool_calls': [
                {'function': {'name': name, 'arguments': json.dumps(answer)}}]}}]})

    monkeypatch.setattr(matrix.http.httpx, 'AsyncHTTPTransport', lambda *, retries: httpx.MockTransport(handle))
    campaign = matrix.CampaignBudget(max_runs=1, max_physical_requests=1, max_input_tokens=100_000,
                                     max_total_output_tokens=32768, wall_time_seconds=480)
    result = controlled.execute_one('A_flash_1', row, {'A': context},
                                    b'SYNTHETIC_MDT_CASE_001\n', tmp_path, campaign)
    assert len(sent) == result['physical_posts'] == result['transport_attempts'] == 1
    assert result['evaluation']['L5']['observed_runtime_accepted']
    assert result['evaluation']['L5']['fresh_replay_accepted']
    assert result['request_snapshot']['body'] == frozen
    assert result['provider_envelope']['id'] == 'synthetic-response'
    assert result['arguments'] and result['usage']['prompt_tokens'] == 80
    assert result['budget_trace'] and result['runtime']['repair_requests'] == 0
    run_dir = tmp_path / 'invocations' / result['run_id']
    assert json.loads((run_dir / 'runtime.json').read_text())['allow_structure_retry'] is False
