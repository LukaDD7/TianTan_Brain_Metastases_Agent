import json

import httpx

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
    requests = matrix.make_plan(body(), body(), {'original': 'frozen', 'revised': 'frozen'})
    for original, revised in (('A', 'C'), ('B', 'D')):
        left = requests[original]['body']
        right = requests[revised]['body']
        assert {k: v for k, v in left.items() if k != 'model'} == {
            k: v for k, v in right.items() if k != 'model'}
        assert left['model'] == matrix.FLASH and right['model'] == matrix.PRO
    for row in requests.values():
        assert len(set(row['repeat_body_sha256'])) == 1
        assert row['transport_retries'] == row['structure_retries'] == row['recovery_requests'] == 0
        assert row['model'] in {matrix.FLASH, matrix.PRO}


def test_prepare_only_cannot_call_discovery_or_dispatch(tmp_path, monkeypatch):
    def prepare(*args):
        return {'conditions': {}}, None
    monkeypatch.setattr(matrix, 'build_plan', prepare)
    monkeypatch.setattr(matrix, 'discover_models', lambda *args: (_ for _ in ()).throw(AssertionError('network')))
    monkeypatch.setattr(matrix, 'execute_one', lambda *args: (_ for _ in ()).throw(AssertionError('dispatch')))
    assert matrix.main(['--prepare-only', '--out', str(tmp_path)]) == 0
    status = json.loads((tmp_path / 'execution_status.json').read_text())
    assert status['provider_model_posts'] == 0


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
        update={'api_base': 'https://matrix.invalid/v1'}))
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
    assert call['transport_attempts'][0]['retry_decision'] == 'none'
    assert 'offline-preparation-only' not in json.dumps(sent)


def test_summary_counts_only_actual_posts_and_marks_unexecuted_arms_not_run():
    rows = [
        {'condition': 'A', 'repeat': 1, 'physical_posts': 1, 'controlled_valid': True,
         'output_tokens': 10, 'evaluation': {'provider_schema_compliant': True}},
        {'condition': 'A', 'repeat': 2, 'physical_posts': 0, 'status': 'NOT_RUN'},
        {'condition': 'C', 'repeat': 1, 'physical_posts': 0, 'status': 'NOT_RUN'},
        {'condition': 'C', 'repeat': 2, 'physical_posts': 0, 'status': 'NOT_RUN'},
    ]
    summary = {row['condition']: row for row in matrix.summarize(rows)}
    assert summary['A']['executed_calls'] == 1
    assert summary['A']['not_run_calls'] == 1
    assert summary['A']['completion_tokens'] == [10]
    assert summary['C']['executed_calls'] == 0
    assert summary['C']['controlled_valid_calls'] == 0
    assert summary['C']['completion_tokens'] == []
    assert summary['C']['schema_pass_rate'] is None
    assert summary['C']['status'] == 'NOT_RUN'


def test_single_character_action_content_is_an_engineering_warning_not_clinical_rejection():
    parsed = {'actions': [{'action': '调', 'rationale': '左'}], 'no_action_reason': None}
    warnings = matrix.semantic_content_warnings(parsed)
    assert {(row['path'][0], row['path'][-1]) for row in warnings} == {
        ('actions', 'action'), ('actions', 'rationale')}
    assert all(row['code'] == 'degenerate_short_content' for row in warnings)


def passing_component_row():
    return {'condition': 'B', 'repeat': 1, 'physical_posts': 1, 'controlled_valid': True,
            'finish_reason': 'tool_calls', 'evaluation': {
                'function_call_completed': True, 'provider_schema_compliant': True,
                'runtime_accepted_without_isolation': True, 'repetition_loop_detected': False,
                'semantic_content_warnings': []}}


def test_component_pass_cannot_ignore_semantic_warnings():
    row = passing_component_row()
    row['evaluation']['semantic_content_warnings'] = [{'code': 'degenerate_short_content'}]
    summary = matrix.summarize([row, {**row, 'repeat': 2}])[1]
    assert summary['executed_calls'] == 2
    assert summary['semantic_warning_count'] == 2
    assert not summary['chair_component_pass']


def test_component_pass_cannot_ignore_budget_failure_or_execution_error():
    for field, value in (('budget_tripped', 'input estimate exceeded'), ('error', 'synthetic failure')):
        row = passing_component_row()
        row[field] = value
        summary = matrix.summarize([row, {**row, 'repeat': 2}])[1]
        assert not summary['chair_component_pass']
        assert summary['status'] != 'VERIFIED'


def test_component_pass_requires_two_independently_clean_executions():
    row = passing_component_row()
    summary = matrix.summarize([row, {**row, 'repeat': 2}])[1]
    assert summary['chair_component_pass']
    assert summary['status'] == 'VERIFIED'
    single = matrix.summarize([row, {'condition': 'B', 'repeat': 2, 'physical_posts': 0,
                                    'status': 'NOT_RUN'}])[1]
    assert not single['chair_component_pass']


def test_component_pass_rejects_duplicate_repeats_and_extra_failed_executions():
    first = passing_component_row()
    second = {**first, 'repeat': 2}
    duplicate = matrix.summarize([first, dict(first)])[1]
    assert not duplicate['chair_component_pass']
    failed = {**first, 'repeat': 3, 'controlled_valid': False, 'error': 'synthetic failure'}
    extra = matrix.summarize([first, second, failed])[1]
    assert extra['executed_calls'] == 3
    assert extra['not_run_calls'] == 0
    assert not extra['chair_component_pass']


def test_component_pass_requires_function_and_provider_schema_success():
    row = {'condition': 'B', 'repeat': 1, 'physical_posts': 1, 'controlled_valid': True,
           'finish_reason': 'tool_calls', 'evaluation': {
               'function_call_completed': False, 'provider_schema_compliant': False,
               'runtime_accepted_without_isolation': True, 'repetition_loop_detected': False,
               'semantic_content_warnings': []}}
    summary = matrix.summarize([row, {**row, 'repeat': 2}])[1]
    assert summary['runtime_acceptance_rate'] == 1.0
    assert summary['schema_pass_rate'] == 0.0
    assert not summary['chair_component_pass']
    assert summary['status'] != 'VERIFIED'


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


def test_original_wire_action_references_use_the_frozen_action_key_vocabulary():
    ctx = context()
    ctx['refs'].add('patient_spans/0', 'P0001')
    answer = {'current_status': [{'statement': 'Synthetic', 'p_refs': ['P0001']}],
              'actions': [{'action_key': 'review', 'action': 'Synthetic review', 'rationale': 'Synthetic',
                           'kind': 'testing', 'intent': 'consider', 'p_refs': ['P0001']}],
              'sequence': [{'statement': 'Later', 'p_refs': ['P0001'], 'action_refs': ['missing']}]}
    reply = {'wire_arguments': json.dumps(answer), 'expected_function': 'Draft_frozen',
             'returned_function': 'Draft_frozen', 'finish_reason': 'tool_calls', 'request_body': body()}
    evaluation = matrix.evaluate('A', reply, ctx, ctx['payload'])
    assert evaluation['invalid_action_references'] == ['missing']
    assert evaluation['invalid_reference_count'] == 1


def test_usage_above_calibration_is_recorded_and_stops_clean_completion(tmp_path, monkeypatch):
    ctx = context()
    ctx['refs'].add('patient_spans/0', 'P0001')
    frozen, logical = matrix.revised_request(ctx, matrix.FLASH)
    row = {'body': frozen, 'logical_request_id': logical, 'interface': 'revised', 'model': matrix.FLASH}
    original_config = matrix.invocation_config
    monkeypatch.setattr(matrix, 'invocation_config', lambda model, cap: original_config(model, cap).model_copy(
        update={'api_base': 'https://matrix.invalid/v1'}))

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
    assert result['error'].startswith('BudgetExhausted:')
    assert result['budget_tripped'] == 'provider usage exceeded the calibrated context estimate'
    assert result['budget_accounting']['uncertain']['physical_requests'] == 0
