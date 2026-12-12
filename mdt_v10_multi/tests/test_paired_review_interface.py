import json

import httpx
import pytest
from argparse import Namespace
from hashlib import sha256

from mdt_v10 import http
from scripts.v10_1_paired_review import (
    PairReviewOutput,
    RecordingBoyueProvider,
    _execution_record,
    _provider_config,
    _calibrated_input_estimate,
    _provider_error_summary,
    _receipt_hash,
    prepare_review_input,
    run,
    review_prompt,
    validate_pair_review,
)


def paired_input():
    return {
        'patient_spans': [{'id': 'P0001', 'text': 'Synthetic patient record.'}],
        'arms': {
            'X': {
                'decision': {'current_status': [{'statement': 'X report.', 'p_refs': ['P0001'],
                                                 'e_refs': ['E0001']}]},
                'evidence_index': {'E0001': 'W001'},
                'revision_history': {'initial_draft_selected': True, 'initial_findings': [{
                    'description': 'Review cites E0001.', 'e_refs': ['E0001'],
                }]},
            },
            'Y': {
                'decision': {'current_status': [{'statement': 'Y report.', 'p_refs': ['P0001'],
                                                 'e_refs': ['E0001']}]},
                'evidence_index': {'E0001': 'W002'},
                'revision_history': {'initial_draft_selected': True, 'initial_findings': [{
                    'description': 'Review cites E0001.', 'e_refs': ['E0001'],
                }]},
            },
        },
        'evidence': {
            'W001': {'source_type': 'guideline', 'title': 'Evidence visible to X',
                     'locator': 'synthetic:x', 'excerpt': 'Shared source X.'},
            'W002': {'source_type': 'guideline', 'title': 'Evidence visible to Y',
                     'locator': 'synthetic:y', 'excerpt': 'Shared source Y.'},
        },
    }


def reverse_mapping_key_order(value):
    if isinstance(value, dict):
        return {key: reverse_mapping_key_order(value[key]) for key in reversed(value)}
    if isinstance(value, list):
        return [reverse_mapping_key_order(item) for item in value]
    return value


def test_pair_review_binds_both_arm_aliases_into_shared_evidence_namespace():
    original = paired_input()
    prepared, provenance = prepare_review_input(original)

    assert prepared['arms']['X']['decision']['current_status'][0]['e_refs'] == ['W001']
    assert prepared['arms']['Y']['decision']['current_status'][0]['e_refs'] == ['W002']
    assert original['arms']['X']['decision']['current_status'][0]['e_refs'] == ['E0001']
    assert {row['arm'] for row in provenance['evidence_bindings']} == {'X', 'Y'}
    assert prepared['arms']['X']['revision_history']['initial_findings'][0]['e_refs'] == ['W001']
    assert prepared['arms']['Y']['revision_history']['initial_findings'][0]['e_refs'] == ['W002']
    assert prepared['arms']['X']['revision_history']['initial_findings'][0]['description'] == 'Review cites W001.'
    assert prepared['arms']['Y']['revision_history']['initial_findings'][0]['description'] == 'Review cites W002.'
    assert provenance['evidence_origins']['W001']['origin_arms'] == ['X']
    assert provenance['evidence_origins']['W002']['origin_arms'] == ['Y']
    assert 'reviewer_visible' in review_prompt(prepared, provenance)


def test_pair_review_orders_shared_evidence_origins_deterministically():
    original = paired_input()
    reordered = reverse_mapping_key_order(original)
    prepared_original, provenance_original = prepare_review_input(original)
    prepared_reordered, provenance_reordered = prepare_review_input(reordered)

    assert list(provenance_original['evidence_origins']) == ['W001', 'W002']
    assert list(provenance_reordered['evidence_origins']) == ['W001', 'W002']
    assert provenance_reordered == provenance_original
    assert review_prompt(prepared_reordered, provenance_reordered) == review_prompt(
        prepared_original, provenance_original)
    for arm in ('X', 'Y'):
        original_row = prepared_original['arms'][arm]['decision']['current_status'][0]
        reordered_row = prepared_reordered['arms'][arm]['decision']['current_status'][0]
        assert reordered_row['p_refs'] == original_row['p_refs']
        assert reordered_row['e_refs'] == original_row['e_refs']


def test_pair_review_allows_visible_other_arm_evidence_and_records_its_origin():
    _, provenance = prepare_review_input(paired_input())
    output = PairReviewOutput.model_validate({
        'differences': [{
            'domain': 'evidence_applicability',
            'arm': 'X',
            'significance': 'material',
            'finding': 'The X path can be evaluated against a source that was visible in Y.',
            'patient_refs': ['P0001'],
            'evidence_keys': ['W002'],
        }],
        'important_paths_preserved': 'yes',
        'assessment': 'Synthetic paired comparison.',
    })

    binding, = validate_pair_review(output, provenance)

    assert binding['finding_arm'] == 'X'
    assert binding['evidence_key'] == 'W002'
    assert binding['arm_source_refs']['Y'] == ['E0001']
    assert binding['origin_arms'] == ['Y']
    assert binding['reviewer_visible'] is True


def test_pair_review_deduplicates_only_identical_report_sections_without_losing_sources():
    value = paired_input()
    timeline = [{
        'observation_date': '2026-01-02', 'statement': 'Synthetic imaging observation.' + ' detail' * 30,
        'p_refs': ['P0001'], 'e_refs': ['E0001'],
    }]
    value['arms']['X']['decision']['timeline'] = timeline
    value['arms']['Y']['decision']['timeline'] = timeline
    value['arms']['Y']['evidence_index'] = {'E0001': 'W001', 'E0002': 'W002'}

    prepared, provenance = prepare_review_input(value)

    assert prepared['shared_decision_sections']['timeline'] == [{
        'observation_date': '2026-01-02', 'statement': 'Synthetic imaging observation.' + ' detail' * 30,
        'p_refs': ['P0001'], 'e_refs': ['W001'],
    }]
    for arm in ('X', 'Y'):
        assert 'timeline' not in prepared['arms'][arm]['decision']
        assert prepared['arms'][arm]['shared_identical_decision_fields'] == ['timeline']
    assert '将共享分节同时视为两臂内容' in review_prompt(prepared, provenance)
    prepared_bytes = len(json.dumps(prepared, ensure_ascii=False, separators=(',', ':')).encode())
    unprojected_bytes = len(json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode())
    assert prepared_bytes < unprojected_bytes

    control, control_provenance = prepare_review_input(value, deduplicate_shared_sections=False)
    reconstructed = json.loads(json.dumps(prepared))
    for arm in ('X', 'Y'):
        for field in reconstructed['arms'][arm].get('shared_identical_decision_fields', []):
            reconstructed['arms'][arm]['decision'][field] = json.loads(
                json.dumps(reconstructed['shared_decision_sections'][field]))
        reconstructed['arms'][arm].pop('shared_identical_decision_fields', None)
    reconstructed['shared_decision_sections'] = {}

    assert reconstructed == control
    assert provenance == control_provenance


def test_pair_review_keeps_sections_when_source_bindings_make_them_different():
    value = paired_input()
    value['arms']['X']['decision']['timeline'] = [{'statement': 'X source.', 'e_refs': ['E0001']}]
    value['arms']['Y']['decision']['timeline'] = [{'statement': 'Y source.', 'e_refs': ['E0001']}]

    prepared, _ = prepare_review_input(value)

    assert prepared['shared_decision_sections'] == {}
    assert 'timeline' in prepared['arms']['X']['decision']
    assert 'timeline' in prepared['arms']['Y']['decision']


def test_pair_review_rejects_inline_source_ids_that_bypass_structured_binding():
    _, provenance = prepare_review_input(paired_input())
    output = PairReviewOutput.model_validate({
        'differences': [{
            'domain': 'evidence_applicability',
            'arm': 'X',
            'significance': 'material',
            'finding': 'The control cites E0001.',
            'patient_refs': ['P0001'],
            'evidence_keys': ['W002'],
        }],
        'important_paths_preserved': 'yes',
        'assessment': 'Synthetic paired comparison.',
    })

    with pytest.raises(ValueError, match='structured reference fields'):
        validate_pair_review(output, provenance)


@pytest.mark.parametrize('field,value', [
    ('patient_refs', ['P9999']),
    ('evidence_keys', ['W999']),
])
def test_pair_review_rejects_references_outside_the_shared_visible_sources(field, value):
    _, provenance = prepare_review_input(paired_input())
    finding = {
        'domain': 'major_path', 'arm': 'X', 'significance': 'major', 'finding': 'Synthetic finding.',
        'patient_refs': [], 'evidence_keys': [],
    }
    finding[field] = value
    output = PairReviewOutput.model_validate({
        'differences': [finding], 'important_paths_preserved': 'uncertain', 'assessment': 'Synthetic review.'
    })

    with pytest.raises(ValueError, match='outside the shared input'):
        validate_pair_review(output, provenance)


def test_pair_review_rejects_a_finding_without_any_visible_source():
    _, provenance = prepare_review_input(paired_input())
    output = PairReviewOutput.model_validate({
        'differences': [{
            'domain': 'major_path',
            'arm': 'X',
            'significance': 'major',
            'finding': 'The urgent path needs a prerequisite.',
            'patient_refs': [],
            'evidence_keys': [],
        }],
        'important_paths_preserved': 'partially',
        'assessment': 'Synthetic paired comparison.',
    })

    with pytest.raises(ValueError, match='at least one visible patient or evidence source'):
        validate_pair_review(output, provenance)


def test_pair_review_rejects_arm_report_references_not_present_in_the_shared_snapshot():
    value = paired_input()
    value['arms']['Y']['decision']['current_status'][0]['p_refs'] = ['P9999']

    with pytest.raises(ValueError, match='patient references absent'):
        prepare_review_input(value)


def test_pair_review_rejects_patient_refs_hidden_in_review_history_text():
    value = paired_input()
    value['arms']['X']['revision_history']['initial_findings'][0]['description'] = 'Review cites P9999.'

    with pytest.raises(ValueError, match='patient reference absent'):
        prepare_review_input(value)


def test_pair_review_rejects_stale_evidence_aliases_in_arm_reports():
    value = paired_input()
    value['arms']['Y']['decision']['current_status'][0]['e_refs'] = ['E0003']

    with pytest.raises(ValueError, match='absent from its evidence index'):
        prepare_review_input(value)


def test_pair_review_rejects_bindings_to_windows_missing_from_shared_evidence():
    value = paired_input()
    value['arms']['Y']['evidence_index']['E0002'] = 'W003'

    with pytest.raises(ValueError, match='invalid or unavailable evidence binding'):
        prepare_review_input(value)


def test_pair_review_rejects_evidence_windows_unavailable_to_both_original_arms():
    value = paired_input()
    value['evidence']['W003'] = {'source_type': 'guideline', 'title': 'Unbound',
                                'excerpt': 'Not supplied to either arm.'}

    with pytest.raises(ValueError, match='absent from both arm source indexes'):
        prepare_review_input(value)


def test_pair_review_config_uses_provider_and_prompt_budgets_within_runconfig_caps():
    config = _provider_config(Namespace(
        model='kimi-k3.1-pro',
        reasoning_effort='low',
        max_output_tokens=8000,
        context_window_tokens=131072,
        request_timeout_seconds=900,
        wall_time_seconds=1800,
    ))

    assert config.max_input_tokens == 120_000
    assert config.max_request_input_tokens == 120_000
    assert config.context_window_tokens == 131_072
    assert config.max_model_requests == 1
    assert config.max_prompt_chars == 250_000


def test_pair_review_usage_keeps_unknown_totals_unknown():
    record = _execution_record(
        'run-1', 'input-hash', '2026-12-12T00:00:00+00:00',
        [{'input_tokens': None, 'output_tokens': None}], 'failed', 1.0)

    assert record['observed_usage']['input_tokens'] is None
    assert record['observed_usage']['output_tokens'] is None
    assert record['observed_usage']['input_tokens_known_subtotal'] == 0
    assert record['observed_usage']['output_tokens_known_subtotal'] == 0
    assert record['observed_usage']['usage_unknown_requests'] == 1


def test_pair_review_usage_preserves_each_partially_reported_counter():
    record = _execution_record(
        'run-1', 'input-hash', '2026-12-12T00:00:00+00:00',
        [{'input_tokens': 123, 'output_tokens': None}], 'failed', 1.0)

    assert record['observed_usage']['input_tokens'] == 123
    assert record['observed_usage']['output_tokens'] is None
    assert record['observed_usage']['input_tokens_reported_requests'] == 1
    assert record['observed_usage']['output_tokens_reported_requests'] == 0
    assert record['observed_usage']['usage_unknown_requests'] == 1


def test_provider_error_receipt_records_safe_diagnostics_without_message_text():
    message = 'Request body is too large for this endpoint.'
    raw = json.dumps({'error': {'message': message, 'type': 'invalid_request_error',
                                'param': 'messages', 'code': 'request_too_large'}}).encode()

    summary = _provider_error_summary(400, raw, truncated=False)

    assert summary['provider_error_category'] == 'request_size_limit'
    assert summary['provider_type'] == 'invalid_request_error'
    assert summary['provider_param'] == 'messages'
    assert summary['response_body_sha256']
    assert 'provider_message_sha256' in summary
    assert message not in json.dumps(summary)


def test_provider_error_classifier_does_not_call_generic_parameter_error_a_schema_failure():
    message = 'A parameter specified in the request is not valid Request id: synthetic-id'
    raw = json.dumps({'error': {'message': message, 'type': 'bad_response_status_code',
                                'code': 'bad_response_status_code'}}).encode()

    summary = _provider_error_summary(400, raw, truncated=False)

    assert summary['provider_error_category'] == 'invalid_parameter'
    assert 'provider_message_sha256' in summary
    assert message not in json.dumps(summary)


def test_provider_error_receipt_extracts_only_a_safe_request_id():
    message = 'Invalid request. Request id: req_case29-42.part.'
    raw = json.dumps({'error': {'message': message, 'type': 'invalid_request_error'}}).encode()

    summary = _provider_error_summary(400, raw, truncated=False)

    assert summary['provider_request_id'] == 'req_case29-42.part'
    assert message not in json.dumps(summary)

    credential_raw = json.dumps({'error': {'request_id': 'synthetic-secret',
                                           'param': 'synthetic-secret'}}).encode()
    credential_summary = _provider_error_summary(
        400, credential_raw, truncated=False, credential='synthetic-secret')
    assert 'provider_request_id' not in credential_summary
    assert 'provider_param' not in credential_summary


def test_recording_provider_uses_body_request_id_when_gateway_header_is_absent(monkeypatch):
    from mdt_v10.models import RunConfig

    response_body = {'error': {'message': 'Invalid parameter. Request id: req_case29_body-42.',
                               'type': 'bad_response_status_code'}}

    def respond(_request):
        return httpx.Response(400, json=response_body)

    monkeypatch.setenv('BOYU_API_KEY', 'synthetic-key')
    monkeypatch.setenv('BOYU_API_BASE', 'https://api.example.test/v1')
    monkeypatch.setattr(httpx, 'AsyncHTTPTransport', lambda *, retries: httpx.MockTransport(respond))
    provider = RecordingBoyueProvider(
        RunConfig(model_name='kimi-k3.1-pro', max_output_tokens=1000), input_estimate=100)

    with pytest.raises(http.HTTPRequestError, match='HTTP 400'):
        provider.complete(stage='evidence_auditor', response_model=PairReviewOutput,
                          prompt='Synthetic paired review.', timeout_seconds=10)

    attempt, = provider.http_attempts
    assert attempt['provider_request_id'] == 'req_case29_body-42'
    assert attempt['request_sha256'] == _receipt_hash(provider.requests[0]['body'])
    assert 'Invalid parameter.' not in json.dumps(attempt)


@pytest.mark.parametrize(('status', 'outcome_unknown'), [
    (400, False), (408, True), (429, False), (500, True),
])
def test_recording_provider_binds_safe_http_error_receipt_to_request(monkeypatch, status, outcome_unknown):
    from mdt_v10.models import RunConfig

    error_message = 'Request body is too large and includes private patient text.'
    response_body = {'error': {'message': error_message, 'type': 'invalid_request_error',
                               'param': 'messages', 'code': 'request_too_large'}}

    def respond(_request):
        return httpx.Response(status, headers={'x-request-id': 'synthetic-request'}, json=response_body)

    monkeypatch.setenv('BOYU_API_KEY', 'synthetic-key')
    monkeypatch.setenv('BOYU_API_BASE', 'https://api.example.test/v1')
    monkeypatch.setattr(httpx, 'AsyncHTTPTransport', lambda *, retries: httpx.MockTransport(respond))
    config = RunConfig(model_name='kimi-k3.1-pro', max_output_tokens=1000)
    provider = RecordingBoyueProvider(config, input_estimate=100)

    with pytest.raises(http.HTTPRequestError, match=f'HTTP {status}'):
        provider.complete(stage='evidence_auditor', response_model=PairReviewOutput,
                          prompt='Synthetic paired review.', timeout_seconds=10)

    attempt, = provider.http_attempts
    assert attempt['http_status'] == status
    assert attempt['provider_request_id'] == 'synthetic-request'
    assert attempt['provider_error_category'] == 'request_size_limit'
    assert attempt['request_sha256'] == _receipt_hash(provider.requests[0]['body'])
    assert attempt['outcome_unknown'] is outcome_unknown
    assert attempt['response_received'] is True
    assert error_message not in json.dumps(attempt)


def test_recording_provider_marks_complete_success_response_as_known(monkeypatch):
    from mdt_v10.models import RunConfig

    arguments = json.dumps({'differences': [], 'important_paths_preserved': 'yes',
                            'assessment': 'Synthetic paired review.'})
    response_body = {
        'id': 'synthetic-completion',
        'choices': [{'finish_reason': 'tool_calls', 'message': {'tool_calls': [{
            'function': {'name': 'PairReviewOutput', 'arguments': arguments},
        }]}}],
        'usage': {'prompt_tokens': 123, 'completion_tokens': 45},
    }

    def respond(_request):
        return httpx.Response(200, headers={'x-request-id': 'synthetic-success'}, json=response_body)

    monkeypatch.setenv('BOYU_API_KEY', 'synthetic-key')
    monkeypatch.setenv('BOYU_API_BASE', 'https://api.example.test/v1')
    monkeypatch.setattr(httpx, 'AsyncHTTPTransport', lambda *, retries: httpx.MockTransport(respond))
    provider = RecordingBoyueProvider(RunConfig(model_name='kimi-k3.1-pro', max_output_tokens=1000), 100)

    result = provider.complete(stage='evidence_auditor', response_model=PairReviewOutput,
                               prompt='Synthetic paired review.', timeout_seconds=10)

    attempt, = provider.http_attempts
    assert result.usage.input_tokens == 123
    assert result.usage.output_tokens == 45
    assert attempt['http_status'] == 200
    assert attempt['status'] == 'COMPLETED'
    assert attempt['outcome_unknown'] is False
    assert attempt['response_received'] is True
    assert attempt['usage_received'] is True
    assert attempt['completion_id'] == 'synthetic-completion'
    assert attempt['finish_reason'] == 'tool_calls'
    assert attempt['elapsed_ms'] > 0
    assert attempt['request_sha256'] == _receipt_hash(provider.requests[0]['body'])


def test_recording_provider_keeps_truncated_http_response_known_but_incomplete(monkeypatch):
    from mdt_v10.models import RunConfig

    def respond(_request):
        return httpx.Response(400, headers={'x-request-id': 'synthetic-truncated'}, content=b'x' * 65537)

    monkeypatch.setenv('BOYU_API_KEY', 'synthetic-key')
    monkeypatch.setenv('BOYU_API_BASE', 'https://api.example.test/v1')
    monkeypatch.setattr(httpx, 'AsyncHTTPTransport', lambda *, retries: httpx.MockTransport(respond))
    provider = RecordingBoyueProvider(RunConfig(model_name='kimi-k3.1-pro', max_output_tokens=1000), 100)

    with pytest.raises(http.HTTPRequestError, match='HTTP 400'):
        provider.complete(stage='evidence_auditor', response_model=PairReviewOutput,
                          prompt='Synthetic paired review.', timeout_seconds=10)

    attempt, = provider.http_attempts
    assert attempt['response_body_bytes'] == 65536
    assert attempt['response_body_truncated'] is True
    assert attempt['response_received'] is False
    assert attempt['outcome_unknown'] is False
    assert attempt['request_sha256'] == _receipt_hash(provider.requests[0]['body'])
    assert 'x' * 100 not in json.dumps(attempt)


@pytest.mark.parametrize('mutate,match', [
    (lambda value: value.update(patient_spans=[]), 'non-empty patient source'),
    (lambda value: value['patient_spans'][0].update(text='  '), 'non-empty text'),
    (lambda value: value['evidence'].update(W001={}), 'source type, title, and readable excerpt'),
])
def test_pair_review_rejects_empty_or_unreadable_shared_source_payloads(mutate, match):
    value = paired_input()
    mutate(value)

    with pytest.raises(ValueError, match=match):
        prepare_review_input(value)


def test_pair_review_rejects_stale_patient_references_in_history_prose():
    value = paired_input()
    value['arms']['X']['revision_history']['initial_findings'][0]['description'] = 'Review cites P9999.'

    with pytest.raises(ValueError, match='patient reference absent'):
        prepare_review_input(value)


def test_pair_review_rejects_unbound_shared_W_labels_inside_arm_reports():
    value = paired_input()
    value['arms']['X']['decision']['current_status'][0]['statement'] = 'X report cites W002.'

    with pytest.raises(ValueError, match='unbound shared evidence key'):
        prepare_review_input(value)


def test_pair_review_input_failures_receive_an_execution_receipt(tmp_path):
    source = paired_input()
    source['arms']['X']['decision']['current_status'][0]['e_refs'] = ['E999']
    input_path = tmp_path / 'paired-input.json'
    input_path.write_text(__import__('json').dumps(source), encoding='utf-8')
    output = tmp_path / 'attempt'
    args = Namespace(inputs=input_path, out=output, prepare_only=True, calibration_run=None,
                     model='kimi-k3.1-pro', reasoning_effort='low', max_output_tokens=8000,
                     context_window_tokens=131072, request_timeout_seconds=900, wall_time_seconds=1800)

    assert run(args) == 1
    execution = __import__('json').loads((output / 'execution.json').read_text(encoding='utf-8'))
    assert execution['status'] == 'failed'
    assert execution['input_sha256'] is not None
    assert 'absent from its evidence index' in execution['error']


def test_calibrated_input_reservation_uses_completed_comparable_same_model_audit_usage(tmp_path):
    import hashlib
    import json

    from mdt_v10.boyue import BoyueProvider
    from mdt_v10.models import RunConfig

    config = RunConfig(model_name='kimi-k3.1-pro', context_window_tokens=131072,
                       max_output_tokens=8000, max_request_input_tokens=120000,
                       max_input_tokens=120000, max_prompt_chars=250000)
    input_value = {'case': 'paired snapshot'}
    old_prompt = ('older reviewer instructions\n\narchived different case\n'
                  + json.dumps(input_value, ensure_ascii=False))
    provider = BoyueProvider(config, api_key='offline-estimate-only')
    old_body = provider._body(PairReviewOutput, old_prompt)
    input_hash = hashlib.sha256(b'paired snapshot').hexdigest()
    envelope = {'id': 'completion-1', 'model': config.model_name,
                'usage': {'prompt_tokens': 1000, 'completion_tokens': 40}}
    attempt = {'attempt_id': 'attempt-1', 'status': 'COMPLETED', 'response_received': True,
               'outcome_unknown': False, 'completion_id': 'completion-1'}
    request_row = {'logical_request_id': 'logical-1', 'body': old_body,
                   'request_sha256': _receipt_hash(old_body)}
    output_row = {'logical_request_id': 'logical-1', 'physical_attempt_id': 'attempt-1',
                  'stage': 'evidence_auditor', 'provider_envelope': envelope,
                  'response': {'id': 'completion-1', 'model': config.model_name, 'usage': envelope['usage']}}
    execution_call = {'logical_request_id': 'logical-1', 'stage': 'evidence_auditor',
                      'model_name': config.model_name, 'input_tokens': 1000,
                      'transport_status': 'COMPLETED', 'transport_attempts': [attempt],
                      'completion_id': 'completion-1', 'request_fingerprint': request_row['request_sha256'],
                      'provider_envelope_sha256': _receipt_hash(envelope),
                      'provider_receipt_sha256': _receipt_hash(output_row)}
    (tmp_path / 'roles/evidence_auditor').mkdir(parents=True)
    (tmp_path / 'execution.json').write_text(json.dumps({
        'run_id': 'calibration', 'input_sha256': input_hash,
        'configuration': {'model_name': config.model_name},
        'model_calls': [execution_call],
    }), encoding='utf-8')
    (tmp_path / 'roles/evidence_auditor/provider_requests.json').write_text(json.dumps([{
        **request_row,
    }]), encoding='utf-8')
    (tmp_path / 'roles/evidence_auditor/provider_outputs.json').write_text(json.dumps([{
        **output_row,
    }]), encoding='utf-8')

    result = _calibrated_input_estimate(tmp_path, 'updated prompt', config)

    assert result['calibration_requests'] == 1
    assert result['estimated_current_input_tokens'] > 1000
    assert result['calibration_same_paired_snapshot'] is False

    request_path = tmp_path / 'roles/evidence_auditor/provider_requests.json'
    tampered_request = json.loads(json.dumps(request_row))
    tampered_request['body']['messages'][0]['content'] = 'tampered archived request'
    request_path.write_text(json.dumps([tampered_request]), encoding='utf-8')
    with pytest.raises(ValueError, match='no completed, comparable'):
        _calibrated_input_estimate(tmp_path, 'updated prompt', config)
    request_row['body'] = old_body
    request_path.write_text(json.dumps([request_row]), encoding='utf-8')

    output_path = tmp_path / 'roles/evidence_auditor/provider_outputs.json'
    tampered_output = json.loads(json.dumps(output_row))
    tampered_output['provider_envelope']['usage']['prompt_tokens'] = 999
    output_path.write_text(json.dumps([tampered_output]), encoding='utf-8')
    with pytest.raises(ValueError, match='no completed, comparable'):
        _calibrated_input_estimate(tmp_path, 'updated prompt', config)
    output_row['provider_envelope'] = envelope
    output_path.write_text(json.dumps([output_row]), encoding='utf-8')

    execution_path = tmp_path / 'execution.json'
    execution = json.loads(execution_path.read_text(encoding='utf-8'))
    other_model_envelope = {**envelope, 'model': 'different-model'}
    other_model_output = {
        **output_row,
        'provider_envelope': other_model_envelope,
        'response': {**output_row['response'], 'model': 'different-model'},
    }
    execution_call['provider_envelope_sha256'] = _receipt_hash(other_model_envelope)
    execution_call['provider_receipt_sha256'] = _receipt_hash(other_model_output)
    execution['model_calls'][0] = execution_call
    execution_path.write_text(json.dumps(execution), encoding='utf-8')
    output_path.write_text(json.dumps([other_model_output]), encoding='utf-8')
    with pytest.raises(ValueError, match='no completed, comparable'):
        _calibrated_input_estimate(tmp_path, 'updated prompt', config)

    execution['model_calls'][0] = {
        **execution_call,
        'provider_envelope_sha256': _receipt_hash(envelope),
        'provider_receipt_sha256': _receipt_hash(output_row),
    }
    execution_path.write_text(json.dumps(execution), encoding='utf-8')
    output_path.write_text(json.dumps([output_row]), encoding='utf-8')
    execution = json.loads(execution_path.read_text(encoding='utf-8'))
    execution['model_calls'][0]['transport_status'] = 'OUTCOME_UNKNOWN'
    execution_path.write_text(json.dumps(execution), encoding='utf-8')
    with pytest.raises(ValueError, match='no completed, comparable'):
        _calibrated_input_estimate(tmp_path, 'updated prompt', config)


def test_calibrated_input_reservation_accepts_verified_paired_review_receipt(tmp_path):
    import json

    from mdt_v10.boyue import BoyueProvider
    from mdt_v10.models import RunConfig

    config = RunConfig(model_name='kimi-k3.1-pro', context_window_tokens=131072,
                       max_output_tokens=8000, max_request_input_tokens=120000,
                       max_input_tokens=120000, max_prompt_chars=250000)
    provider = BoyueProvider(config, api_key='offline-estimate-only')
    archived_body = provider._body(PairReviewOutput, 'older paired review prompt')
    request_hash = _receipt_hash(archived_body)
    usage = {'prompt_tokens': 1000, 'completion_tokens': 40}
    response = {'model': config.model_name, 'usage': usage}
    response_bytes = json.dumps(response, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    execution = {
        'run_id': 'paired-calibration',
        'execution_kind': 'paired_research_review',
        'status': 'paired_research_review_complete',
        'model': config.model_name,
        'model_calls': [{
            'stage': 'evidence_auditor', 'status': 'completed', 'model_name': config.model_name,
            'input_tokens': usage['prompt_tokens'], 'output_tokens': usage['completion_tokens'],
        }],
        'http_attempts': [{
            'stage': 'evidence_auditor', 'status': 'COMPLETED', 'http_status': 200,
            'response_received': True, 'usage_received': True, 'outcome_unknown': False,
            'request_sha256': request_hash,
            'response_body_bytes': len(response_bytes), 'response_body_sha256': sha256(response_bytes).hexdigest(),
        }],
    }
    (tmp_path / 'execution.json').write_text(json.dumps(execution), encoding='utf-8')
    (tmp_path / 'provider_requests.json').write_text(json.dumps([{
        'stage': 'evidence_auditor', 'request_sha256': request_hash, 'body': archived_body,
    }]), encoding='utf-8')
    (tmp_path / 'provider_outputs.json').write_text(json.dumps([{
        'stage': 'evidence_auditor', 'response': response,
    }]), encoding='utf-8')

    estimate = _calibrated_input_estimate(tmp_path, 'updated paired review prompt', config)

    assert estimate['calibration_kind'] == 'paired_research_review'
    assert estimate['calibration_requests'] == 1
    assert estimate['calibration_run_id'] == 'paired-calibration'
    assert estimate['estimated_current_input_tokens'] > usage['prompt_tokens']

    request_path = tmp_path / 'provider_requests.json'
    request = json.loads(request_path.read_text(encoding='utf-8'))
    request[0]['request_sha256'] = 'tampered'
    request_path.write_text(json.dumps(request), encoding='utf-8')
    with pytest.raises(ValueError, match='no completed, comparable'):
        _calibrated_input_estimate(tmp_path, 'updated paired review prompt', config)
