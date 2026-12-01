import json
from hashlib import sha256

import pytest

from mdt_v10.llm import LLMCallError
from mdt_v10.models import ProviderResponse, TokenUsage
from mdt_v10_multi.budget import INITIAL_STAGES, MultiConfig, StageBoyue
from mdt_v10_multi.models import ClinicalRoles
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
        if isinstance(result, Exception):
            raise result
        if isinstance(result, ProviderResponse):
            return result
        return ProviderResponse(value=result, model_name='synthetic', usage=TokenUsage(input_tokens=900, output_tokens=250))

    def reply(self, stage, context):
        if stage == 'prepare':
            return {'patient_findings': [self.fact()]}
        if stage in ClinicalRoles:
            return {'role': stage, 'execution_status': 'completed', 'specialty_details': {},
                    'assessment': [{'statement': stage + ' fixture opinion', 'p_refs': ['P0001']}]}
        if stage in {'orchestrator', 'revise'}:
            return {'current_status': [{'statement': 'Fixture decision.', 'p_refs': ['P0001']}],
                    'timeline': [self.fact()]}
        return {'findings': []}

    @staticmethod
    def fact():
        return {'statement': 'Mixed changes in fixture.', 'p_refs': ['P0001'],
                'observation_date': '2026-01-03', 'date_precision': 'day'}


def config(**kwargs):
    kwargs.setdefault('guideline_manifest', '/nonexistent/synthetic-test-manifest.json')
    return MultiConfig(provider='fake', model_name='synthetic', request_timeout_seconds=0.5, **kwargs)


def read(result, name):
    return json.loads((result.run_dir / name).read_text())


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
    assert contexts['evidence_auditor']['draft'] == draft
    assert review['draft_sha256'] == digest(draft) == contexts['evidence_auditor']['draft_sha256']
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
    provider = StageBoyue(MultiConfig(api_base='https://example.invalid/v1'), api_key='fixture')
    provider.stage = 'radiation'
    from mdt_v10_multi.models import RadiationAssessment
    body = provider._body(RadiationAssessment, 'role rules' + INPUT_SEPARATOR + '{"fixture":true}')
    assert body['messages'] == [{'role': 'system', 'content': 'role rules'},
                                {'role': 'user', 'content': '{"fixture":true}'}]
    assert body['max_tokens'] == 5000
    assert body['tool_choice']['function']['name'] == 'RadiationAssessment'


def test_requires_explicit_fixture_mode(tmp_path):
    with pytest.raises(ValueError, match='test provider'):
        run_mdt(PATIENT, MultiConfig(), output_root=tmp_path, provider=ScriptedProvider())


@pytest.mark.parametrize('invalid', ['usage_shape', 'tool_shape', 'truncated', 'wrong_execution'])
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
        arguments = encode_reply({**replies.reply(stage, body),
                                  'execution_id': 'different-run' if invalid == 'wrong_execution' and len(sent) == 1
                                  else body['execution_id']})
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
            else:
                reply['choices'][0]['finish_reason'] = 'length'
                reply['choices'][0]['message']['tool_calls'][0]['function']['arguments'] = '{"partial":'
        return httpx.Response(200, json=reply)

    settings = config(api_base='https://example.invalid/v1')
    adapter = StageBoyue(settings, api_key='fixture')
    monkeypatch.setattr(http, 'request', request)
    result = run_mdt(PATIENT, settings, output_root=tmp_path, provider=adapter)
    calls = read(result, 'execution.json')['model_calls']
    assert len(calls) == len(sent) == 10
    first = calls[0]
    assert first['status'] == 'failed'
    assert first['input_tokens'] == (None if invalid == 'usage_shape' else 80)
    assert first['schema_sha256'] == sha256(json.dumps(sent[0]['tools'][0]['function']['parameters'], sort_keys=True).encode()).hexdigest()
    assert calls[-1]['draft_sha256'] == read(result, 'drafts/initial_review.json')['draft_sha256']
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
