import json
from hashlib import sha256
from types import SimpleNamespace

import pytest

from mdt_v10.llm import LLMCallError
from mdt_v10.models import ProviderResponse, TokenUsage
from mdt_v10_multi.budget import INITIAL_STAGES, MultiConfig, StageBoyue
from mdt_v10_multi.models import ClinicalRoles, Preparation
from mdt_v10_multi.pipeline import INPUT_SEPARATOR, digest, run_mdt

PATIENT = ('SYNTHETIC. 2026-01-03: one test marker grew and another shrank.\r\n'
           '2026-01-02: fixture regimen started. Subsequent use unknown.\r\n').encode()


class ScriptedProvider:
    test_only = True

    def __init__(self, overrides=None):
        self.requests = []
        self.overrides = overrides or {}

    def complete(self, *, stage, response_model, prompt, timeout_seconds):
        instruction, payload = prompt.split(INPUT_SEPARATOR, 1)
        context = json.JSONDecoder().raw_decode(payload)[0]
        self.requests.append((stage, instruction, context, response_model))
        overrides = self.overrides.get(stage, [])
        result = overrides.pop(0) if overrides else self.reply(stage, context)
        if callable(result):
            result = result(context)
        if isinstance(result, Exception):
            raise result
        if isinstance(result, ProviderResponse):
            return result
        if stage == 'orchestrator' and isinstance(result, dict) and 'current_status' in result:
            defaults = self.reply(stage, context)['specialist_dispositions']
            supplied = result.get('specialist_dispositions') or []
            targets = {row.get('target') for row in supplied if isinstance(row, dict)}
            result = {**result, 'specialist_dispositions': [
                *supplied, *(row for row in defaults if row['target'] not in targets)]}
        return ProviderResponse(value=result, model_name='synthetic', usage=TokenUsage(input_tokens=900, output_tokens=250))

    def reply(self, stage, context):
        if stage == 'prepare':
            return {'patient_findings': [self.fact()]}
        if stage in ClinicalRoles:
            return {'role': stage, 'execution_status': 'completed', 'specialty_details': {},
                    'assessment': [{'statement': stage + ' fixture opinion', 'p_refs': ['P0001']}]}
        if stage in {'orchestrator', 'revise'}:
            result = {'current_status': [{'statement': 'Fixture decision.', 'p_refs': ['P0001']}],
                      'timeline': [self.fact()], 'actions': [],
                      'no_action_reason': 'Fixture has no actionable path.'}
            if stage == 'orchestrator':
                detail_judgments = {
                    'neurosurgery': ('procedure_goals', 'urgency', 'operative_conditions_and_risks'),
                    'radiation': ('plans',),
                    'oncology_pharmacy': ('checks', 'interactions', 'perioperative_conditions', 'monitoring'),
                }
                judgments = []
                for upstream in context.get('upstream_opinions', []):
                    opinion = upstream.get('opinion')
                    if not opinion:
                        continue
                    for field in ('assessment', 'proposed_actions', 'decision_gaps'):
                        judgments.extend((upstream['role'], field, item) for item in opinion.get(field, []))
                    details = opinion.get('specialty_details', {})
                    for field in detail_judgments.get(upstream['role'], ()):
                        items = details.get(field) or []
                        if isinstance(items, dict):
                            items = [items]
                        judgments.extend((upstream['role'], f'specialty_details.{field}', item) for item in items)
                result['specialist_dispositions'] = [
                    {'target': item['source_id'], 'disposition': 'adopt',
                     'statement': f'Adopt the {role} synthetic {field} judgment.',
                     'p_refs': item.get('p_refs') or ['P0001']}
                    for role, field, item in judgments if item.get('source_id')]
            return result
        return {'findings': []}

    @staticmethod
    def fact():
        return {'statement': 'Mixed changes in fixture.', 'p_refs': ['P0001'],
                'observation_date': '2026-01-03', 'date_precision': 'day'}


def config(**kwargs):
    kwargs.setdefault('active_evidence', False)
    kwargs.setdefault('external_tools', [])
    kwargs.setdefault('guideline_manifest', '/nonexistent/synthetic-test-manifest.json')
    kwargs.setdefault('budget_mode', 'bounded')
    kwargs.setdefault('upstream_interface', 'legacy')
    kwargs.setdefault('chair_interface', 'legacy')
    return MultiConfig(provider='fake', model_name='synthetic', request_timeout_seconds=0.5, **kwargs)


def read(result, name):
    return json.loads((result.run_dir / name).read_text())


def assert_annotated_draft(view, saved):
    from copy import deepcopy
    from mdt_v10_multi.decision import DRAFT_SECTIONS
    original = deepcopy(view)
    labels = []
    for field in DRAFT_SECTIONS:
        for i, row in enumerate(original[field]):
            labels.append(row.pop('target_id'))
            if field == 'specialist_dispositions':
                assert row['target'].startswith('S')
                row['target'] = saved[field][i]['target']
            if not isinstance(saved[field][i], dict):
                original[field][i] = row['value']
    assert all(labels) and len(set(labels)) == len(labels)
    assert original == saved


def test_role_isolation_execution_and_complete_audit_input(tmp_path):
    provider = ScriptedProvider()
    result = run_mdt(PATIENT, config(), output_root=tmp_path, provider=provider)
    assert tuple(stage for stage, _, _, _ in provider.requests) == INITIAL_STAGES
    assert len({system for _, system, _, _ in provider.requests}) == 9
    assert len({schema for _, _, _, schema in provider.requests}) == 9
    contexts = {stage: payload for stage, _, payload, _ in provider.requests}
    for role, upstream in zip(ClinicalRoles, ((), (), (), ClinicalRoles[:3], ClinicalRoles[:3], ClinicalRoles[:5])):
        assert tuple(row['role'] for row in contexts[role]['upstream_opinions']) == upstream
        assert tuple(row['opinion']['role'] for row in contexts[role]['upstream_opinions']) == upstream
    for stage in ('orchestrator', 'evidence_auditor'):
        assert tuple(row['opinion']['role'] for row in contexts[stage]['upstream_opinions']) == ClinicalRoles
    draft = read(result, 'drafts/initial.json')
    review = read(result, 'drafts/initial_review.json')
    assert_annotated_draft(contexts['evidence_auditor']['draft'], draft)
    assert review['draft_sha256'] == digest(draft) == review['execution']['draft_sha256']
    assert 'draft_sha256' not in contexts['evidence_auditor']
    assert result.report.input_sha256 == sha256(PATIENT).hexdigest()
    assert result.report.patient_sources[1].start == PATIENT.index(b'2026-01-02')
    assert not result.report.clinical_approval
    assert result.run_dir.stat().st_mode & 0o777 == 0o700


def test_retry_and_role_failure_preserve_other_outputs(tmp_path):
    provider = ScriptedProvider({'imaging': [None, None], 'molecular_pathology': [{
        'role': 'molecular_pathology', 'execution_status': 'not_applicable', 'specialty_details': {},
        'limitations': ['Synthetic inapplicability.'],
    }]})
    result = run_mdt(PATIENT, config(), output_root=tmp_path, provider=provider)
    execution = read(result, 'execution.json')
    assert len(execution['model_calls']) == 10
    assert [call['status'] for call in execution['model_calls'] if call['stage'] == 'imaging'] == ['failed', 'failed']
    assert [record.record.execution_status for record in result.report.specialists] == [
        'failed', 'completed', 'not_applicable', 'completed', 'completed', 'completed']
    assert result.report.specialists[0].opinion is None
    assert result.report.status == 'incomplete'
    local = next(row[2] for row in provider.requests if row[0] == 'neurosurgery')
    assert local['upstream_opinions'][0]['opinion'] is None


def test_reservations_under_aggregate_request_cap(tmp_path):
    provider = ScriptedProvider({'imaging': [{}]})
    result = run_mdt(PATIENT, config(max_model_requests=9), output_root=tmp_path, provider=provider)
    assert result.model_requests == 9
    assert result.report.specialists[0].record.execution_status == 'failed'
    assert result.stages[-1].stage == 'evidence_auditor'
    assert result.stages[-1].execution_status == 'completed'


def test_missing_usage_and_post_dispatch_failure_are_counted(tmp_path):
    provider = ScriptedProvider({'imaging': [LLMCallError('fixture transport failure')]})
    result = run_mdt(PATIENT, config(), output_root=tmp_path, provider=provider)
    execution = read(result, 'execution.json')
    attempt = execution['model_calls'][1]
    assert attempt['input_tokens'] is attempt['output_tokens'] is None
    assert attempt['status'] == 'failed'
    expected_inputs = sum(row['estimated_input_tokens'] if row['input_tokens'] is None else row['input_tokens']
                          for row in execution['model_calls'])
    assert execution['regular_budget_used'] == [9, expected_inputs, 8 * 250 + 5000]


def test_provider_overrun_is_charged_and_stops_dispatch(tmp_path):
    provider = ScriptedProvider({'prepare': [ProviderResponse(value={}, usage=TokenUsage(input_tokens=100_000, output_tokens=1))]})
    result = run_mdt(PATIENT, config(), output_root=tmp_path, provider=provider)
    assert result.model_requests == 1
    assert read(result, 'execution.json')['model_calls'][0]['input_tokens'] == 100_000
    assert result.stages[0].execution_status == 'failed'
    assert all(row.execution_status == 'not_attempted' for row in result.stages[1:])


def test_boyue_adapter_separates_role_instruction_and_stage_limits():
    provider = StageBoyue(MultiConfig(model_name='deepseek-v4-pro', api_base='https://example.invalid/v1',
                                     budget_mode='bounded'), api_key='fixture')
    provider.stage = 'radiation'
    from mdt_v10_multi.models import RadiationAssessment
    body = provider._body(RadiationAssessment, 'role rules' + INPUT_SEPARATOR + '{"fixture":true}')
    assert body['messages'] == [{'role': 'system', 'content': 'role rules'},
                                {'role': 'user', 'content': '{"fixture":true}'}]
    assert body['max_tokens'] == 5000
    assert body['tool_choice']['function']['name'] == 'RadiationAssessment'


@pytest.mark.parametrize(('args', 'expected', 'temperature', 'archived_model'), [
    ([], 'kimi-k3.1-pro', 1, None), (['--model', 'deepseek-v4-pro'], 'deepseek-v4-pro', 0.7, None),
    (['--model', 'qwen3.8-max'], 'qwen3.8-max', 0.7, None), (['--model', 'fixture-override'], 'fixture-override', 0.7, None),
    ([], 'deepseek-v4-pro', 0.7, 'deepseek-v4-pro'), (['--model', 'kimi-k3.1-pro'], 'kimi-k3.1-pro', 1, 'deepseek-v4-pro'),
])
def test_cli_passes_the_boyue_default_and_exact_model_override(tmp_path, monkeypatch, args, expected, temperature,
                                                             archived_model):
    from mdt_v10_multi import __main__ as cli

    def capture(input_bytes, settings, *, output_root, **_):
        assert input_bytes == PATIENT and settings.provider == 'azure'
        provider = StageBoyue(settings.model_copy(update={'api_base': 'https://example.invalid/openai/v1/responses'}), api_key='fixture')
        body = provider._body(Preparation, 'role rules' + INPUT_SEPARATOR + '{}')
        assert body['model'] == expected and body['temperature'] == temperature
        assert body['tool_choice'] == ('auto' if expected == 'kimi-k3.1-pro' else
                                       {'type': 'function', 'function': {'name': 'Preparation'}})
        return SimpleNamespace(report=SimpleNamespace(status='complete'), model_requests=0, tool_calls=0,
                               run_dir=output_root, exit_code=0)

    input_path = tmp_path / 'fixture.txt'
    input_path.write_bytes(PATIENT)
    monkeypatch.setattr(cli, 'run_mdt', capture)
    if archived_model:
        archived = SimpleNamespace(execution={'configuration': {'model_name': archived_model}})
        monkeypatch.setattr(cli, 'RunArchive', lambda _: archived)
        monkeypatch.setattr(cli, 'run_target', lambda data, settings, *, out, **_: (out, capture(
            data, settings, output_root=out)))
        args = ['--from-stage', 'orchestrator', '--reuse', str(tmp_path), *args]
    assert cli.main(['-f', str(input_path), '--out', str(tmp_path), *args]) == 0


def test_observe_continues_past_aggregate_and_stage_thresholds(tmp_path):
    provider = ScriptedProvider({'prepare': [ProviderResponse(
        value={'patient_findings': [ScriptedProvider.fact()]},
        usage=TokenUsage(input_tokens=100_000, output_tokens=25_000, reasoning_tokens=12_000, text_tokens=13_000),
    )]})
    settings = config(budget_mode='observe', max_model_requests=1, max_request_input_tokens=1,
                      max_input_tokens=1, max_total_output_tokens=1, max_tool_calls=0, max_http_calls=0,
                      wall_time_seconds=0.001)
    result = run_mdt(PATIENT, settings, output_root=tmp_path, provider=provider)
    ledger = read(result, 'execution.json')
    assert settings.output_limit('prepare') is None and settings.output_limit('orchestrator') is None
    assert tuple(row[0] for row in provider.requests) == INITIAL_STAGES
    assert ledger['stop_reason'] is None
    assert ledger['observed_usage']['reasoning_tokens'] == 12_000
    assert ledger['observed_usage']['text_tokens'] == 13_000
    assert ledger['observed_usage']['reasoning_tokens_reported_requests'] == 1
    assert {'model_requests', 'input_tokens', 'output_tokens', 'tool_calls'} <= {
        row['metric'] for row in ledger['resource_warnings']
    }


def test_cancelled_request_has_stage_and_usage_receipts(tmp_path):
    class InterruptedProvider(ScriptedProvider):
        def complete(self, **kwargs):
            if kwargs['stage'] == 'imaging':
                raise KeyboardInterrupt
            return super().complete(**kwargs)

    with pytest.raises(KeyboardInterrupt):
        run_mdt(PATIENT, config(budget_mode='observe'), output_root=tmp_path, provider=InterruptedProvider())
    run_dir, = tmp_path.iterdir()
    ledger = json.loads((run_dir / 'execution.json').read_text())
    assert ledger['status'] == 'cancelled'
    assert ledger['model_calls'][-1]['error'] == 'operator cancelled'
    assert ledger['stages'][-1]['stage'] == 'imaging'
    assert (run_dir / 'roles/prepare/output.json').is_file()


def test_requires_explicit_fixture_mode(tmp_path):
    with pytest.raises(ValueError, match='test provider'):
        run_mdt(PATIENT, MultiConfig(), output_root=tmp_path, provider=ScriptedProvider())


@pytest.mark.parametrize('invalid', ['usage_shape', 'tool_shape', 'truncated', 'wrong_execution', 'nonce_only', 'blocked'])
def test_gateway_bad_response_keeps_role_progress_and_wire_receipt(tmp_path, monkeypatch, invalid):
    import httpx
    from mdt_v10 import http

    decode_context = json.JSONDecoder().raw_decode
    encode_reply = json.dumps
    sent = []
    replies = ScriptedProvider()

    def request(method, url, *, timeout_seconds, headers, json):
        sent.append(json)
        tool = json['tools'][0]['function']['name']
        stage = adapter.stage
        context = json['messages'][1]['content']
        body = decode_context(context)[0]
        arguments = encode_reply(replies.reply(stage, body))
        if invalid == 'wrong_execution' and len(sent) == 1:
            tool = 'DifferentRequest'
        reply = {'id': f'fixture-{len(sent)}', 'model': 'synthetic',
                 'usage': {'prompt_tokens': 80, 'completion_tokens': 6},
                 'choices': [{'finish_reason': 'tool_calls',
                              'message': {'tool_calls': [{'function': {'name': tool, 'arguments': arguments}}]}}]}
        if len(sent) == 1:
            if invalid == 'usage_shape':
                reply['usage'] = ['invalid']
                reply['choices'] = []
            elif invalid == 'tool_shape':
                reply['choices'][0]['message']['tool_calls'][0]['function'] = None
            elif invalid == 'nonce_only':
                reply['choices'][0]['message']['tool_calls'][0]['function']['arguments'] = encode_reply({})
            elif invalid == 'truncated':
                reply['choices'][0]['finish_reason'] = 'length'
                reply['choices'][0]['message']['tool_calls'][0]['function']['arguments'] = '{"partial":'
            elif invalid == 'blocked':
                reply['choices'][0]['finish_reason'] = 'content_filter'
        return httpx.Response(200, json=reply)

    # Exercise response validation without a subsecond wall-clock race in the HTTP fixture.
    settings = config(api_base='https://example.invalid/v1').model_copy(update={'request_timeout_seconds': 10})
    adapter = StageBoyue(settings, api_key='fixture')
    monkeypatch.setattr(http, 'request', request)
    result = run_mdt(PATIENT, settings, output_root=tmp_path, provider=adapter)
    calls = read(result, 'execution.json')['model_calls']
    assert len(calls) == len(sent) == 10
    first = calls[0]
    assert first['status'] == 'failed'
    assert first['input_tokens'] == (None if invalid == 'usage_shape' else 80)
    wire_schema = sent[0]['tools'][0]['function']['parameters']
    from mdt_v10_multi.contract import RequestContract
    from mdt_v10_multi.interface import LocalReferences
    from mdt_v10_multi.models import Preparation
    payload = decode_context(sent[0]['messages'][1]['content'])[0]
    expected = RequestContract('prepare', Preparation, LocalReferences(), payload).schema
    from mdt_v10_multi.budget import _compact_schema
    expected_schema = expected.model_json_schema()
    _compact_schema(expected_schema)
    assert wire_schema == expected_schema  # Including each tool branch and its required fields.
    assert 'title' not in wire_schema
    assert first['schema_sha256'] == sha256(json.dumps(wire_schema, sort_keys=True).encode()).hexdigest()
    assert calls[-1]['draft_sha256'] == read(result, 'drafts/initial_review.json')['draft_sha256']
    assert all('execution_id' not in req['tools'][0]['function']['parameters']['properties'] for req in sent)
    sent_ids = [req['tool_choice']['function']['name'] for req in sent]
    assert sent_ids[0] == sent_ids[1] == 'Preparation'
    assert len({call['logical_request_id'] for call in calls}) == len(calls)
    assert calls[1]['retry_reason'] == calls[0]['error']
    if invalid == 'truncated':
        assert read(result, 'roles/prepare/provider_outputs.json')[0]['wire_arguments'] == '{"partial":'


@pytest.mark.parametrize('failure', ['io', 'deadline'])
def test_unsent_reservation_is_removed(monkeypatch, failure):
    from types import SimpleNamespace

    from mdt_v10.llm import BudgetExhausted
    from mdt_v10_multi import budget as budgets

    now = [0]
    from mdt_v10 import llm

    clock = SimpleNamespace(monotonic=lambda: now[0])
    monkeypatch.setattr(budgets, 'time', clock)
    monkeypatch.setattr(llm, 'time', clock)
    checkpoints = []

    def checkpoint():
        if ledger.pending:
            now[0] = 5
            if failure == 'io':
                raise OSError('fixture writer unavailable')
        checkpoints.append(len(ledger.calls))

    ledger = budgets.GlobalBudget(config(wall_time_seconds=4, finalize_reserve_seconds=1), checkpoint)
    ledger.start_stage('evidence_auditor', {}, ())
    with pytest.raises(OSError if failure == 'io' else BudgetExhausted):
        ledger.before_request('fixture', 100)
    assert not ledger.calls and ledger.pending is None


def test_prepare_preserves_all_patient_spans_with_a_large_catalog(tmp_path, monkeypatch):
    import httpx
    from mdt_v10 import http
    from mdt_v10_multi.evidence import PublicSource

    text = ''.join(f'{index:03d} 合成病历段落，明确记录既往处置、比较信息及未知项。\n' for index in range(42)).encode()
    catalog = [{'corpus_id': f'fixture-{index}-' + 'x' * 50, 'title': '合成指南名称' * 14} for index in range(30)]
    monkeypatch.setattr(PublicSource, 'catalog', lambda self, timeout_seconds: catalog)
    monkeypatch.setattr(PublicSource, '_public_get', lambda *args, **kwargs: None)
    seen = {}
    prepare_attempts = []
    provider = ScriptedProvider()
    decoder = json.JSONDecoder()

    def request(method, url, *, timeout_seconds, headers, json):
        body = decoder.raw_decode(json['messages'][1]['content'])[0]
        stage = adapter.stage
        seen[stage] = body
        if stage == 'prepare':
            prepare_attempts.append(body)
            if len(prepare_attempts) == 1:
                return httpx.Response(200, json={'usage': {'prompt_tokens': 900, 'completion_tokens': 3000},
                                                 'choices': [{'finish_reason': 'length'}]})
        reply = provider.reply(stage, body)
        tool_name = json['tool_choice']['function']['name']
        return httpx.Response(200, json={'usage': {'prompt_tokens': 900, 'completion_tokens': 250},
            'choices': [{'finish_reason': 'tool_calls', 'message': {'tool_calls': [{'function': {
                'name': tool_name, 'arguments': reply,
            }}]}}]})

    monkeypatch.setattr(http, 'request', request)
    settings = config(api_base='https://example.invalid/v1', context_window_tokens=22_000)
    adapter = StageBoyue(settings, api_key='fixture')
    result = run_mdt(text, settings, output_root=tmp_path, provider=adapter)
    prep = seen['prepare']
    assert len(prepare_attempts) == 2
    assert all([row['text'] for row in attempt['patient_spans']] == text.decode().splitlines()
               for attempt in prepare_attempts)
    assert 0 < len(prep['available_guidelines']) < len(catalog)
    prepare_calls = [row for row in read(result, 'execution.json')['model_calls'] if row['stage'] == 'prepare']
    initial, retry = prepare_calls
    assert initial['max_output_tokens'] == 3000
    assert 3000 < retry['max_output_tokens'] <= 6000
    assert retry['estimated_input_tokens'] <= settings.input_limit('prepare', output_tokens=retry['max_output_tokens'])


@pytest.mark.parametrize(('mode', 'options', 'expected_caps', 'truncated_tokens'), [
    ('bounded', {}, [5000, 10000], 5000),
    ('observe', {}, [None, None], 32_768),
    ('observe', {'max_output_tokens': 6000}, [6000, 6000], 6000),
])
def test_actual_wire_retry_after_truncation(tmp_path, monkeypatch, mode, options, expected_caps, truncated_tokens):
    import httpx
    from mdt_v10 import http

    seen = []
    decoder = json.JSONDecoder()
    provider = ScriptedProvider()

    def request(method, url, *, timeout_seconds, headers, json):
        body = decoder.raw_decode(json['messages'][1]['content'])[0]
        stage = adapter.stage
        seen.append((stage, json.get('max_tokens')))
        assert 'max_tokens' not in json or json['max_tokens'] is not None
        truncated = stage == 'imaging' and sum(row[0] == 'imaging' for row in seen) == 1
        value = '{"truncated":' if truncated else provider.reply(stage, body)
        return httpx.Response(200, json={'usage': {'prompt_tokens': 900, 'completion_tokens': truncated_tokens if truncated else 250},
            'choices': [{'finish_reason': 'length' if truncated else 'tool_calls', 'message': {'tool_calls': [{'function': {
                'name': json['tool_choice']['function']['name'], 'arguments': value,
            }}]}}]})

    settings = config(api_base='https://example.invalid/v1', budget_mode=mode, **options)
    adapter = StageBoyue(settings, api_key='fixture')
    monkeypatch.setattr(http, 'request', request)
    result = run_mdt(PATIENT, settings, output_root=tmp_path, provider=adapter)
    execution = read(result, 'execution.json')
    imaging = [row for row in execution['model_calls'] if row['stage'] == 'imaging']
    assert [row['max_output_tokens'] for row in imaging] == expected_caps
    assert [cap for role, cap in seen if role == 'imaging'] == expected_caps
    assert [row['status'] for row in imaging] == ['failed', 'completed']
    assert execution['global_budget_used'] == [10, 9000, truncated_tokens + 2250]
