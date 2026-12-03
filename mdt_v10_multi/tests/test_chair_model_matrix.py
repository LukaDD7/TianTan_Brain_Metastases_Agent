import json
from types import SimpleNamespace

import httpx
import pytest

from mdt_v10_multi.budget import CampaignBudget
from mdt_v10_multi.interface import LocalReferences
from mdt_v10_multi.models import ChairDraft
from mdt_v10_multi.pipeline import stage_prompt
from mdt_v10_multi.recovery import CandidateRecovery
from scripts import v10_1_chair_interface_model_matrix as matrix


def body(model=matrix.FLASH):
    return {
        'model': model, 'temperature': 0.0, 'max_tokens': 32768, 'stream': False,
        'reasoning_effort': 'low', 'messages': [{'role': 'user', 'content': 'SYNTHETIC_TEST_ONLY'}],
        'tools': [{'type': 'function', 'function': {'name': 'Draft_frozen', 'parameters': {'type': 'object'}}}],
        'tool_choice': {'type': 'function', 'function': {'name': 'Draft_frozen'}},
    }


def context():
    payload = {'patient_spans': [{'id': 'P0001', 'text': 'SYNTHETIC_TEST_ONLY'}], 'evidence': []}
    recovery = CandidateRecovery('orchestrator', ChairDraft, LocalReferences(), payload)
    return {'payload': payload, 'refs': recovery.refs, 'recovery': recovery,
            'prompt': stage_prompt('SYNTHETIC_TEST_ONLY', payload, 'orchestrator')}


def test_model_arms_differ_only_by_model_and_repeats_are_frozen():
    comparator = 'deepseek-v4-pro'
    requests = matrix.make_plan(body(), body(), {'original': 'frozen', 'revised': 'frozen'}, comparator)
    assert set(requests) == {'B', 'D'}
    left, right = requests['B']['body'], requests['D']['body']
    assert {k: v for k, v in left.items() if k != 'model'} == {
        k: v for k, v in right.items() if k != 'model'}
    assert left['model'] == matrix.FLASH and right['model'] == comparator
    for row in requests.values():
        assert len(set(row['repeat_body_sha256'])) == 1
        assert row['transport_retries'] == row['structure_retries'] == row['recovery_requests'] == 0
        assert row['model'] in {matrix.FLASH, comparator}


def test_prepare_only_cannot_call_discovery_or_dispatch(tmp_path, monkeypatch):
    out = tmp_path / 'plan'
    discovery = tmp_path / 'provider_models.json'
    matrix.write(discovery, {'status': 'VERIFIED', 'available_ids': [matrix.FLASH, 'deepseek-v4-pro'],
                             'model_records': {matrix.FLASH: {'id': matrix.FLASH},
                                               'deepseek-v4-pro': {'id': 'deepseek-v4-pro'}}})
    def prepare(*args):
        out.mkdir()
        return {'conditions': {}}, None
    monkeypatch.setattr(matrix, 'build_plan', prepare)
    monkeypatch.setattr(matrix, 'discover_models', lambda *args: (_ for _ in ()).throw(AssertionError('network')))
    monkeypatch.setattr(matrix, 'execute_one', lambda *args: (_ for _ in ()).throw(AssertionError('dispatch')))
    monkeypatch.setattr(matrix, 'freeze_experiment', lambda out: {'status': 'FROZEN'})
    assert matrix.main(['--prepare-only', '--out', str(out), '--discovery', str(discovery),
                        '--comparator', 'deepseek-v4-pro']) == 0
    status = json.loads((out / 'execution_status.json').read_text())
    assert status['provider_model_posts'] == 0
    assert json.loads((out / 'model_selection.json').read_text())['comparator_model_id'] == 'deepseek-v4-pro'


def test_external_freeze_manifest_binds_all_four_calls_and_detects_drift(tmp_path, monkeypatch):
    out = tmp_path / 'frozen'
    requests = matrix.make_plan(body(), body(), {'original': 'old', 'revised': 'new'}, 'deepseek-v4-pro')
    plan = {'conditions': requests, 'source_commit': matrix.source_commit(),
            'source_files': matrix.source_manifest(),
            'input_snapshot_sha256': matrix.input_snapshot()['snapshot_sha256'],
            'engineering_rubric_sha256': matrix.sha(matrix.rubric())}
    matrix.write(out / 'experiment_plan.json', plan)
    matrix.write(out / 'model_selection.json', {'comparator_model_id': 'deepseek-v4-pro'})
    matrix.write(out / 'revised_context.json', {'synthetic': True})
    matrix.write(out / 'revised_schema.json', {'type': 'object'})
    matrix.write(out / 'engineering_rubric.json', matrix.rubric())
    for condition in matrix.CONDITIONS:
        matrix.write(out / condition / 'request_body.json', requests[condition]['body'])
    matrix.freeze_experiment(out)
    assert matrix.freeze_manifest_path(out).parent == tmp_path
    assert set(matrix.verify_freeze(out)['logical_request_bodies']) == {'B1', 'B2', 'D1', 'D2'}
    original_input_snapshot = matrix.input_snapshot
    changed_snapshot = original_input_snapshot()
    changed_snapshot['run2_files'][next(iter(changed_snapshot['run2_files']))] = '0' * 64
    monkeypatch.setattr(matrix, 'input_snapshot', lambda: changed_snapshot)
    with pytest.raises(ValueError, match='Run 2 or fixture content changed'):
        matrix.verify_freeze(out)
    monkeypatch.setattr(matrix, 'input_snapshot', original_input_snapshot)
    original = (out / 'B/request_body.json').read_text()
    (out / 'B/request_body.json').write_text(original + '\n')
    with pytest.raises(ValueError, match='frozen experiment artifact changed'):
        matrix.verify_freeze(out)


def test_reanalysis_preserves_live_summary_and_original_not_run_reason(tmp_path, monkeypatch):
    out = tmp_path / 'live'
    matrix.write(out / 'results.json', [{'condition': 'D', 'repeat': 1, 'physical_posts': 0,
                                        'status': 'NOT_RUN', 'reason': 'specific provider discovery failure'}])
    matrix.write(out / 'summary.json', [{'condition': 'D', 'status': 'NOT_RUN'}])
    before = (out / 'summary.json').read_bytes()
    monkeypatch.setattr(matrix, 'verify_freeze', lambda out: {'input_snapshot': {'snapshot_sha256': 'frozen'}})
    monkeypatch.setattr(matrix, 'restore', lambda *args: (SimpleNamespace(specialists=[]), object()))
    monkeypatch.setattr(matrix, 'capture', lambda *args: context())
    monkeypatch.setattr(matrix, 'original_request', lambda run2: ({}, {}, 'historical'))
    rows = matrix.reanalyze(matrix.RUN2, b'SYNTHETIC_MDT_CASE_001\n', out)
    assert (out / 'summary.json').read_bytes() == before
    assert rows[0]['precise_not_run_reason'] == 'specific provider discovery failure'
    metadata = json.loads((out / 'reanalysis/metadata.json').read_text())
    assert not metadata['original_top_level_summary_modified'] and metadata['provider_model_posts'] == 0


def test_model_selection_never_falls_back_when_exact_comparator_is_absent():
    discovery = {'status': 'VERIFIED', 'available_ids': [matrix.FLASH],
                 'model_records': {matrix.FLASH: {'id': matrix.FLASH}}}
    for comparator in (matrix.PRO, matrix.FLASH, 'unlisted-model'):
        with pytest.raises(ValueError, match='both exact frozen model IDs'):
            matrix.model_selection(discovery, comparator)


def test_discovery_records_the_actual_comparator_separately_from_legacy_pro(tmp_path, monkeypatch):
    provider = SimpleNamespace(url='https://' + matrix.HOST + '/v1/chat/completions', api_key='synthetic',
                               validate_configuration=lambda: None)
    rows = [{'id': matrix.FLASH}, {'id': 'deepseek-v4-pro'}]
    monkeypatch.setattr(matrix.http, 'request', lambda *args, **kwargs: httpx.Response(200, json={'data': rows}))
    result = matrix.discover_models(provider, tmp_path, comparator='deepseek-v4-pro')
    assert result['pro_available'] is False
    assert result['comparator_available'] is True
    assert {row['id'] for row in result['selected_models']} == {matrix.FLASH, 'deepseek-v4-pro'}


def test_four_call_preflight_blocks_all_posts_if_either_model_is_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(matrix, 'require_run2', lambda run2: run2)
    monkeypatch.setattr(matrix, 'verify_freeze', lambda out: {})
    monkeypatch.setattr(matrix, 'original_request', lambda run2: ({}, {}, 'historical'))
    monkeypatch.setattr(matrix, 'execute_one', lambda *args: (_ for _ in ()).throw(AssertionError('dispatch')))
    requests = matrix.make_plan(body(), body(), {'original': 'frozen', 'revised': 'frozen'}, 'deepseek-v4-pro')
    plan = {'conditions': requests, 'models': {'flash': matrix.FLASH, 'comparator': 'deepseek-v4-pro'}}
    rows = matrix.run_live(plan, context(), tmp_path, tmp_path, {'available_ids': [matrix.FLASH]})
    assert len(rows) == 4 and all(row['status'] == 'NOT_RUN' for row in rows)
    preflight = json.loads((tmp_path / 'campaign_preflight.json').read_text())
    assert not preflight['feasible'] and preflight['expected_request_count'] == 4


def test_infeasible_component_preflight_has_no_provider_post(tmp_path, monkeypatch):
    ctx = context()
    frozen, logical = matrix.revised_request(ctx, matrix.FLASH)
    row = {'body': frozen, 'logical_request_id': logical, 'interface': 'revised', 'model': matrix.FLASH}
    original_config = matrix.invocation_config
    monkeypatch.setattr(matrix, 'invocation_config', lambda model, cap: original_config(model, cap).model_copy(
        update={'api_base': 'https://matrix.invalid/v1', 'max_request_input_tokens': 1}))
    monkeypatch.setattr(matrix.http, 'request', lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('POST')))
    campaign = CampaignBudget(max_runs=1, max_physical_requests=1, max_input_tokens=100_000,
                              max_total_output_tokens=32768, wall_time_seconds=480)
    result = matrix.execute_one('B', 1, row, ctx, {}, b'SYNTHETIC_MDT_CASE_001\n', tmp_path, campaign)
    assert result['status'] == 'NOT_RUN' and result['physical_posts'] == 0


def test_single_mock_dispatch_settles_budget_without_retry_or_fallback(tmp_path, monkeypatch):
    ctx = context()
    frozen, logical = matrix.revised_request(ctx, matrix.FLASH)
    row = {'body': frozen, 'logical_request_id': logical, 'interface': 'revised', 'model': matrix.FLASH}
    original_config = matrix.invocation_config
    monkeypatch.setattr(matrix, 'invocation_config', lambda model, cap: original_config(model, cap).model_copy(
        update={'api_base': 'https://' + matrix.HOST + '/v1'}))
    sent = []
    def handle(request):
        sent.append(json.loads(request.content))
        name = sent[-1]['tool_choice']['function']['name']
        answer = {'current_status': [{'statement': 'Synthetic status', 'p_refs': ['P0001']}],
                  'actions': [], 'no_action_reason': 'Synthetic no-action reason'}
        return httpx.Response(200, json={'id': 'synthetic-response', 'model': matrix.FLASH,
            'usage': {'prompt_tokens': 80, 'completion_tokens': 20,
                      'completion_tokens_details': {'reasoning_tokens': 5, 'text_tokens': 15}},
            'choices': [{'finish_reason': 'tool_calls', 'message': {'tool_calls': [
                {'function': {'name': name, 'arguments': json.dumps(answer)}}]}}]})
    monkeypatch.setattr(matrix.http.httpx, 'AsyncHTTPTransport', lambda *, retries: httpx.MockTransport(handle))
    campaign = CampaignBudget(max_runs=1, max_physical_requests=1, max_input_tokens=100_000,
                              max_total_output_tokens=32768, wall_time_seconds=480)
    result = matrix.execute_one('B', 1, row, ctx, {}, b'SYNTHETIC_MDT_CASE_001\n', tmp_path, campaign)
    assert len(sent) == result['physical_posts'] == 1
    assert result['controlled_valid'] and result['model_identity_matched']
    assert result['evaluation']['runtime_accepted_without_isolation']
    assert result['input_tokens'] == 80 and result['output_tokens'] == 20
    assert result['reasoning_tokens'] == 5 and result['text_tokens'] == 15
    assert result['budget_accounting']['uncertain']['physical_requests'] == 0
    run_dir = tmp_path / 'invocations' / result['run_id']
    call = json.loads((run_dir / 'execution.json').read_text())['model_calls'][0]
    assert call['requested_model'] == call['model_name'] == matrix.FLASH
    assert call['estimated_input_tokens'] == matrix.input_reservation(frozen)
    trace = json.loads((run_dir / 'budget_trace.json').read_text())
    reserved = next(row for row in trace if row['event'] == 'reserved')
    assert reserved['requested_reservation']['input_tokens'] == matrix.input_reservation(frozen)
    assert call['transport_attempts'][0]['retry_decision'] == 'none'
    assert 'offline-preparation-only' not in json.dumps(sent)


def test_summary_counts_only_actual_posts_and_marks_unexecuted_arms_not_run():
    rows = [
        {'condition': 'B', 'repeat': 1, 'physical_posts': 1, 'controlled_valid': True,
         'output_tokens': 10, 'evaluation': {'provider_schema_compliant': True}},
        {'condition': 'B', 'repeat': 2, 'physical_posts': 0, 'status': 'NOT_RUN'},
        {'condition': 'D', 'repeat': 1, 'physical_posts': 0, 'status': 'NOT_RUN',
         'model': 'deepseek-v4-pro'},
        {'condition': 'D', 'repeat': 2, 'physical_posts': 0, 'status': 'NOT_RUN',
         'model': 'deepseek-v4-pro'},
    ]
    summary = {row['condition']: row for row in matrix.summarize(rows)}
    assert summary['B']['executed_calls'] == 1
    assert summary['B']['not_run_calls'] == 1
    assert summary['B']['completion_tokens'] == [10]
    assert summary['D']['executed_calls'] == 0
    assert summary['D']['controlled_valid_calls'] == 0
    assert summary['D']['completion_tokens'] == []
    assert summary['D']['schema_pass_rate'] is None
    assert summary['D']['status'] == 'NOT_RUN'
    assert summary['D']['model'] == 'deepseek-v4-pro'


def test_single_character_action_content_is_an_engineering_warning_not_clinical_rejection():
    parsed = {'actions': [{'action': '调', 'rationale': '左'}], 'no_action_reason': None}
    warnings = matrix.semantic_content_warnings(parsed)
    assert {(row['path'][0], row['path'][-1]) for row in warnings} == {
        ('actions', 'action'), ('actions', 'rationale')}
    assert all(row['code'] == 'content_degenerate' for row in warnings)


def passing_component_row():
    return {'condition': 'B', 'repeat': 1, 'physical_posts': 1, 'controlled_valid': True,
            'observed_runtime_accepted': True, 'budget_fully_accounted': True,
            'finish_reason': 'tool_calls', 'evaluation': {
                'function_call_completed': True, 'provider_schema_compliant': True,
                'runtime_accepted_without_isolation': True, 'repetition_loop_detected': False,
                'decision_complete_shape': True, 'content_adequate': True,
                'specialist_integration_complete': True, 'semantic_content_warnings': []}}


def test_component_pass_cannot_ignore_semantic_warnings():
    row = passing_component_row()
    row['evaluation']['semantic_content_warnings'] = [{'code': 'degenerate_short_content'}]
    summary = matrix.summarize([row, {**row, 'repeat': 2}])[0]
    assert summary['executed_calls'] == 2
    assert summary['semantic_warning_count'] == 2
    assert not summary['chair_component_pass']


def test_component_pass_requires_content_and_completed_specialist_integration():
    for field in ('content_adequate', 'specialist_integration_complete', 'decision_complete_shape'):
        row = passing_component_row()
        row['evaluation'][field] = False
        summary = matrix.summarize([row, {**row, 'repeat': 2}])[0]
        assert not summary['chair_component_pass']
        assert summary['status'] != 'VERIFIED'


def test_component_pass_cannot_ignore_budget_failure_or_execution_error():
    for field, value in (('budget_tripped', 'input estimate exceeded'), ('error', 'synthetic failure')):
        row = passing_component_row()
        row[field] = value
        summary = matrix.summarize([row, {**row, 'repeat': 2}])[0]
        assert not summary['chair_component_pass']
        assert summary['status'] != 'VERIFIED'


def test_component_pass_rejects_missing_or_uncertain_usage():
    row = passing_component_row()
    row['budget_fully_accounted'] = False
    row['budget_accounting'] = {'uncertain': {'input_tokens': 100}}
    summary = matrix.summarize([row, {**row, 'repeat': 2}])[0]
    assert not summary['chair_component_pass'] and summary['status'] != 'VERIFIED'


def test_component_pass_requires_two_independently_clean_executions():
    row = passing_component_row()
    summary = matrix.summarize([row, {**row, 'repeat': 2}])[0]
    assert summary['chair_component_pass']
    assert summary['status'] == 'VERIFIED'
    single = matrix.summarize([row, {'condition': 'B', 'repeat': 2, 'physical_posts': 0,
                                    'status': 'NOT_RUN'}])[0]
    assert not single['chair_component_pass']


def test_component_pass_rejects_duplicate_repeats_and_extra_failed_executions():
    first = passing_component_row()
    second = {**first, 'repeat': 2}
    duplicate = matrix.summarize([first, dict(first)])[0]
    assert not duplicate['chair_component_pass']
    failed = {**first, 'repeat': 3, 'controlled_valid': False, 'error': 'synthetic failure'}
    extra = matrix.summarize([first, second, failed])[0]
    assert extra['executed_calls'] == 3
    assert extra['not_run_calls'] == 0
    assert not extra['chair_component_pass']


def test_component_pass_requires_function_and_provider_schema_success():
    row = {'condition': 'B', 'repeat': 1, 'physical_posts': 1, 'controlled_valid': True,
           'finish_reason': 'tool_calls', 'evaluation': {
               'function_call_completed': False, 'provider_schema_compliant': False,
               'runtime_accepted_without_isolation': True, 'repetition_loop_detected': False,
               'semantic_content_warnings': []}}
    summary = matrix.summarize([row, {**row, 'repeat': 2}])[0]
    assert summary['runtime_acceptance_rate'] == 1.0
    assert summary['schema_pass_rate'] == 0.0
    assert not summary['chair_component_pass']
    assert summary['status'] != 'VERIFIED'


@pytest.mark.parametrize('timing', ['pre', 'post'])
@pytest.mark.parametrize('target', [('B', 2), ('D', 2)])
def test_freeze_drift_invalidates_entire_campaign_and_persisted_summary(target, timing, tmp_path, monkeypatch):
    monkeypatch.setattr(matrix, 'require_run2', lambda run2: run2)
    monkeypatch.setattr(matrix, 'original_request', lambda run2: ({}, {}, 'historical'))
    monkeypatch.setattr(matrix, 'invocation_config', lambda model, cap: matrix.MultiConfig(
        provider='boyue', model_name=model, api_base='https://' + matrix.HOST + '/v1',
        budget_mode='governed', max_model_requests=1, max_physical_requests=1,
        max_recovery_requests=0, max_transport_retries=0, max_output_tokens=32768,
        max_input_tokens=cap, max_total_output_tokens=32768, max_total_tokens=cap + 32768,
        request_timeout_seconds=480, wall_time_seconds=480, finalize_reserve_seconds=0,
        external_tools=[], max_tool_calls=0, max_http_calls=0))
    plan = {'conditions': matrix.make_plan(body(), body(), {'original': 'frozen', 'revised': 'frozen'},
                                          'deepseek-v4-pro'),
            'models': {'flash': matrix.FLASH, 'comparator': 'deepseek-v4-pro'}}
    verify_calls = []

    def dispatch(condition, repeat, row, *args):
        result = passing_component_row()
        result.update(condition=condition, repeat=repeat, model=row['model'], budget_tripped=None,
                      model_identity_matched=True, transport_status='COMPLETED')
        return result

    def verify(out):
        verify_calls.append(True)
        target_index = matrix.EXECUTION_ORDER.index(target)
        expected_call = 2 * target_index + (2 if timing == 'pre' else 3)
        if len(verify_calls) == expected_call:
            raise ValueError(f'synthetic {timing}-dispatch drift')

    monkeypatch.setattr(matrix, 'execute_one', dispatch)
    monkeypatch.setattr(matrix, 'verify_freeze', verify)
    rows = matrix.run_live(plan, context(), matrix.RUN2, tmp_path,
                           {'available_ids': [matrix.FLASH, 'deepseek-v4-pro']})
    assert len(rows) == 4
    persisted = json.loads((tmp_path / 'summary.json').read_text())
    assert all(row['status'] == 'FREEZE_VIOLATION' and not row['freeze_valid']
               and not row['chair_component_pass'] for row in persisted)
    error_field = f'{timing}_dispatch_freeze_error'
    assert any(row.get(error_field) for row in rows
               if (row['condition'], row['repeat']) == target)


def test_evaluation_records_null_collections_as_rejections_without_crashing():
    ctx = context()
    ctx['refs'].add('patient_spans/0', 'P0001')
    answers = [
        {'current_status': [{'statement': 'Synthetic', 'p_refs': ['P0001']}],
         'actions': None, 'no_action_reason': 'No action'},
        {'current_status': [{'statement': 'Synthetic', 'p_refs': ['P0001']}],
         'actions': [], 'no_action_reason': 'No action',
         'sequence': [{'statement': 'bad', 'p_refs': ['P0001'], 'action_refs': None}]},
    ]
    for answer in answers:
        reply = {'wire_arguments': json.dumps(answer), 'expected_function': 'Draft_frozen',
                 'returned_function': 'Draft_frozen', 'finish_reason': 'tool_calls', 'request_body': body()}
        evaluation = matrix.evaluate('B', reply, ctx, {})
        assert evaluation['json_object']
        assert not evaluation['runtime_accepted_without_isolation']


def test_non_string_action_keys_and_refs_are_metrics_not_evaluator_crashes():
    ctx = context()
    ctx['refs'].add('patient_spans/0', 'P0001')
    answer = {'current_status': [{'statement': 'Synthetic', 'p_refs': ['P0001']}],
              'actions': [{'action_key': []}], 'no_action_reason': None,
              'sequence': [{'statement': 'Later', 'p_refs': ['P0001'], 'action_refs': [['invalid']]}]}
    reply = {'wire_arguments': json.dumps(answer), 'expected_function': 'Draft_frozen',
             'returned_function': 'Draft_frozen', 'finish_reason': 'tool_calls', 'request_body': body()}
    evaluation = matrix.evaluate('B', reply, ctx, {})
    assert evaluation['json_object']
    assert not evaluation['runtime_accepted_without_isolation']
    assert evaluation['invalid_reference_count'] == 1


def test_non_string_specialist_target_is_a_metric_not_an_evaluator_crash():
    ctx = context()
    ctx['refs'].add('patient_spans/0', 'P0001')
    answer = {'current_status': [{'statement': 'Synthetic', 'p_refs': ['P0001']}],
              'actions': [], 'no_action_reason': 'No action',
              'specialist_dispositions': [{'target': [], 'adoption': 'accept'}]}
    reply = {'wire_arguments': json.dumps(answer), 'expected_function': 'Draft_frozen',
             'returned_function': 'Draft_frozen', 'finish_reason': 'tool_calls', 'request_body': body()}
    evaluation = matrix.evaluate('B', reply, ctx, {})
    assert evaluation['json_object']
    assert not evaluation['runtime_accepted_without_isolation']
    assert evaluation['invalid_specialist_targets'] == [[]]
    assert evaluation['invalid_reference_count'] == 1
    assert evaluation['specialist_integration_count'] == 0


def test_repetition_detection_does_not_require_length_finish_reason():
    ctx = context()
    ctx['refs'].add('patient_spans/0', 'P0001')
    answer = {'current_status': [{'statement': '合成重复内容结束完毕终止以上' * 20, 'p_refs': ['P0001']}],
              'actions': [], 'no_action_reason': 'No action'}
    reply = {'wire_arguments': json.dumps(answer), 'expected_function': 'Draft_frozen',
             'returned_function': 'Draft_frozen', 'finish_reason': 'tool_calls', 'request_body': body()}
    evaluation = matrix.evaluate('B', reply, ctx, {})
    assert evaluation['repeated_char_24gram_ratio'] >= 0.2
    assert evaluation['repetition_loop_detected']
    assert evaluation['acceptance_basis'] == 'current-code replay of the saved wire arguments'


def test_repetition_metrics_exclude_structural_enums_keys_and_references():
    answer = {
        'current_status': [{'statement': 'Synthetic current status', 'p_refs': ['P0001']}],
        'actions': [
            {'action_key': f'action_{index}', 'action': f'Review synthetic item {index}',
             'rationale': f'Synthetic rationale for item {index}', 'kind': 'testing',
             'intent': 'conditional', 'priority': 'preferred', 'p_refs': ['P0001']}
            for index in range(7)
        ],
        'no_action_reason': None,
        'sequence': [{'statement': 'Complete all synthetic reviews', 'action_refs': [f'action_{i}' for i in range(7)]}],
        'specialist_differences': [
            {'statement': statement, 'roles': ['imaging', 'radiation']}
            for statement in ('First distinct synthetic statement', 'Second separate synthetic statement',
                              'Third independent synthetic statement')
        ],
    }
    metrics = matrix.text_metrics(answer, None)
    assert metrics['maximum_sentence_repetitions'] == 1
    assert metrics['repeated_char_24gram_ratio'] < 0.2


def test_original_wire_action_references_use_the_frozen_action_key_vocabulary():
    ctx = context()
    ctx['refs'].add('patient_spans/0', 'P0001')
    answer = {'current_status': [{'statement': 'Synthetic', 'p_refs': ['P0001']}],
              'actions': [{'action_key': 'review', 'action': 'Synthetic review', 'rationale': 'Synthetic clinical rationale',
                           'kind': 'testing', 'intent': 'consider', 'p_refs': ['P0001']}],
              'sequence': [{'statement': 'Later', 'p_refs': ['P0001'], 'action_refs': ['missing']}]}
    reply = {'wire_arguments': json.dumps(answer), 'expected_function': 'Draft_frozen',
             'returned_function': 'Draft_frozen', 'finish_reason': 'tool_calls', 'request_body': body()}
    evaluation = matrix.evaluate('A', reply, ctx, ctx['payload'])
    assert evaluation['invalid_action_references'] == ['missing']
    assert evaluation['invalid_reference_count'] == 1


def test_known_unsent_connect_failure_is_an_attempt_not_a_physical_post(tmp_path, monkeypatch):
    ctx = context()
    frozen, logical = matrix.revised_request(ctx, matrix.FLASH)
    row = {'body': frozen, 'logical_request_id': logical, 'interface': 'revised', 'model': matrix.FLASH}
    original_config = matrix.invocation_config
    monkeypatch.setattr(matrix, 'invocation_config', lambda model, cap: original_config(model, cap).model_copy(
        update={'api_base': 'https://' + matrix.HOST + '/v1'}))

    def handle(request):
        raise httpx.ConnectError('synthetic write-before-send failure')

    monkeypatch.setattr(matrix.http.httpx, 'AsyncHTTPTransport', lambda *, retries: httpx.MockTransport(handle))
    campaign = CampaignBudget(max_runs=1, max_physical_requests=1, max_input_tokens=100_000,
                              max_total_output_tokens=32768, wall_time_seconds=480)
    result = matrix.execute_one('B', 1, row, ctx, {}, b'SYNTHETIC_MDT_CASE_001\n', tmp_path, campaign)
    assert result['physical_posts'] == 0 and result['transport_attempts'] == 1
    assert not result['controlled_valid']
    assert result['budget_accounting']['estimated_upper_bound']['physical_requests'] == 0
    trace = json.loads((tmp_path / 'invocations' / result['run_id'] / 'budget_trace.json').read_text())
    assert any(row['event'] == 'released_unsent' for row in trace)


def test_global_overrun_preserves_valid_candidate_and_stops_clean_completion(tmp_path, monkeypatch):
    ctx = context()
    ctx['refs'].add('patient_spans/0', 'P0001')
    frozen, logical = matrix.revised_request(ctx, matrix.FLASH)
    row = {'body': frozen, 'logical_request_id': logical, 'interface': 'revised', 'model': matrix.FLASH}
    original_config = matrix.invocation_config
    monkeypatch.setattr(matrix, 'invocation_config', lambda model, cap: original_config(model, cap).model_copy(
        update={'api_base': 'https://' + matrix.HOST + '/v1'}))

    def handle(request):
        name = json.loads(request.content)['tool_choice']['function']['name']
        answer = {'current_status': [{'statement': 'Synthetic status', 'p_refs': ['P0001']}],
                  'actions': [], 'no_action_reason': 'Synthetic no-action reason'}
        return httpx.Response(200, json={'id': 'synthetic-response', 'model': matrix.FLASH,
            'usage': {'prompt_tokens': matrix.input_reservation(frozen) + 1, 'completion_tokens': 20},
            'choices': [{'finish_reason': 'tool_calls', 'message': {'tool_calls': [
                {'function': {'name': name, 'arguments': json.dumps(answer)}}]}}]})

    monkeypatch.setattr(matrix.http.httpx, 'AsyncHTTPTransport', lambda *, retries: httpx.MockTransport(handle))
    campaign = CampaignBudget(max_runs=1, max_physical_requests=1, max_input_tokens=100_000,
                              max_total_output_tokens=32768, wall_time_seconds=480)
    result = matrix.execute_one('B', 1, row, ctx, {}, b'SYNTHETIC_MDT_CASE_001\n', tmp_path, campaign)
    assert result['physical_posts'] == 1
    assert result['evaluation']['runtime_accepted_without_isolation']
    assert result['candidate_statuses'] == ['accepted']
    assert result['error'] is None
    assert result['budget_tripped'].startswith('global_budget_overrun:')
    assert result['budget_accounting']['uncertain']['physical_requests'] == 0
    call = json.loads((tmp_path / 'invocations' / result['run_id'] / 'execution.json').read_text())['model_calls'][0]
    assert call['status'] == 'completed' and call['error'] is None
    assert call['reservation_overrun'] == {'input_tokens': 1}
    assert call['global_budget_overrun']['input_tokens'] > 0
