"""Offline unit tests for 3-channel provider routing (Azure Responses, Boyu, Keystar)."""
from __future__ import annotations

import json

import httpx
import pytest

from mdt_v10 import http
from mdt_v10.boyue import BoyueProvider, DEFAULT_LIVE_PROVIDER, load_local_env
from mdt_v10.llm import LLMCallError
from mdt_v10_multi import __main__ as cli
from mdt_v10_multi.budget import GlobalBudget, KIMI_PRO, MultiConfig, StageBoyue
from mdt_v10_multi.fields import WireModel
from mdt_v10_multi.transport import body_tool_spec, structured_reply


class DummyWire(WireModel):
    ok: bool


def test_azure_streaming_chat_completions_provider_and_sse_reassembly(monkeypatch):
    monkeypatch.setenv('AZURE_RESPONSES_API_BASE', 'https://azure-test.invalid/openai/v1/responses')
    monkeypatch.setenv('AZURE_RESPONSES_API_KEY', 'az-secret-key')
    cfg = MultiConfig(provider='azure', model_name=KIMI_PRO, reasoning_effort='low', max_output_tokens=512)
    adapter = StageBoyue(cfg)
    assert adapter.api_protocol == 'chat_completions'
    assert adapter.stream_responses is True
    assert adapter.url == 'https://azure-test.invalid/openai/v1/chat/completions'
    assert adapter.auth_headers() == {'api-key': 'az-secret-key'}

    ledger = GlobalBudget(cfg, lambda: None)
    bound = adapter.for_run(ledger)
    bound.stage = 'prepare'
    prompt = bound.prepare_request_prompt('SYSTEM INSTR\n\n输入：\n{"case":1}')
    body = bound._body(DummyWire, prompt)
    assert body['model'] == KIMI_PRO
    assert body['messages'][0]['content'].endswith('SYSTEM INSTR')
    assert body['messages'][1]['content'] == '{"case":1}'
    assert body['max_tokens'] == 512
    assert 'max_output_tokens' not in body
    assert body['stream'] is True
    assert body['stream_options'] == {'include_usage': True}
    assert body['tool_choice'] == 'auto'
    assert body['reasoning_effort'] == 'low'
    tool_name, params = body_tool_spec(body)
    assert tool_name == 'DummyWire'
    assert 'properties' in params

    captured = {}

    def fake_request(method, url, *, timeout_seconds, **kwargs):
        captured['url'] = url
        captured['headers'] = kwargs['headers']
        captured['json'] = kwargs['json']
        sse = (
            'data: ' + json.dumps({
                'id': 'chatcmpl_az_123', 'model': 'Kimi-K3.1-Pro',
                'choices': [{'index': 0, 'delta': {'role': 'assistant', 'reasoning_content': 'thinking '}, 'finish_reason': None}],
            }) + '\n\n'
            'data: ' + json.dumps({
                'id': 'chatcmpl_az_123', 'model': 'Kimi-K3.1-Pro',
                'choices': [{'index': 0, 'delta': {'tool_calls': [{'index': 0, 'id': 'call_1', 'type': 'function', 'function': {'name': tool_name, 'arguments': '{"ok":'}}]}, 'finish_reason': None}],
            }) + '\n\n'
            'data: ' + json.dumps({
                'id': 'chatcmpl_az_123', 'model': 'Kimi-K3.1-Pro',
                'choices': [{'index': 0, 'delta': {'tool_calls': [{'index': 0, 'function': {'arguments': ' true}'}}]}, 'finish_reason': 'tool_calls'}],
            }) + '\n\n'
            'data: ' + json.dumps({
                'id': 'chatcmpl_az_123', 'model': 'Kimi-K3.1-Pro',
                'choices': [],
                'usage': {'prompt_tokens': 120, 'completion_tokens': 45, 'completion_tokens_details': {'reasoning_tokens': 30, 'text_tokens': 15}},
            }) + '\n\n'
            'data: [DONE]\n\n'
        )
        return httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=sse.encode('utf-8'))

    monkeypatch.setattr(http, 'request', fake_request)
    ledger.start_stage('prepare', params, ())
    ledger.before_request(prompt, 200)
    resp = bound.complete(stage='prepare', response_model=DummyWire, prompt=prompt, timeout_seconds=10.0)
    assert captured['url'] == 'https://azure-test.invalid/openai/v1/chat/completions'
    assert captured['headers'] == {'api-key': 'az-secret-key', 'Accept': 'text/event-stream'}
    assert resp.value == {'ok': True}
    assert resp.finish_reason == 'tool_calls'
    assert resp.usage.input_tokens == 120
    assert resp.usage.output_tokens == 45
    assert resp.usage.reasoning_tokens == 30
    assert ledger.pending.provider == 'azure'


def test_keystar_auto_selects_minimax_vs_general_key_without_silent_fallback(monkeypatch):
    monkeypatch.setenv('KEYSTAR_API_BASE', 'https://keystar.invalid/v1')
    monkeypatch.setenv('KEYSTAR_MINIMAX_API_KEY', 'sk-minimax-only')
    monkeypatch.setenv('KEYSTAR_GENERAL_API_KEY', 'sk-general-only')

    mm_provider = StageBoyue(MultiConfig(provider='keystar', model_name='MiniMax-M4'))
    assert mm_provider.api_key == 'sk-minimax-only'
    assert mm_provider.url == 'https://keystar.invalid/v1/chat/completions'
    assert mm_provider.auth_headers() == {'Authorization': 'Bearer sk-minimax-only'}

    ds_provider = StageBoyue(MultiConfig(provider='keystar', model_name='deepseek-pro'))
    assert ds_provider.api_key == 'sk-general-only'
    assert ds_provider.auth_headers() == {'Authorization': 'Bearer sk-general-only'}

    # Removing general key must fail loudly for non-MiniMax models (no fallback to MiniMax key)
    monkeypatch.delenv('KEYSTAR_GENERAL_API_KEY', raising=False)
    broken = StageBoyue(MultiConfig(provider='keystar', model_name='deepseek-pro'))
    with pytest.raises(LLMCallError, match='KEYSTAR_GENERAL_API_KEY'):
        broken.validate_configuration()


def test_boyu_and_boyue_aliases_share_boyu_env_vars(monkeypatch):
    monkeypatch.setenv('BOYU_API_BASE', 'https://boyu.invalid/v1')
    monkeypatch.setenv('BOYU_API_KEY', 'sk-boyu-new')
    for alias in ('boyu', 'boyue'):
        adapter = StageBoyue(MultiConfig(provider=alias, model_name='deepseek-v4-pro'))
        assert adapter.api_protocol == 'chat_completions'
        assert adapter.api_key == 'sk-boyu-new'
        assert adapter.url == 'https://boyu.invalid/v1/chat/completions'


def test_responses_structured_reply_handles_incomplete_and_refusal():
    incomplete = {
        'id': 'resp_inc',
        'status': 'incomplete',
        'incomplete_details': {'reason': 'max_output_tokens'},
        'output': [{'type': 'function_call', 'name': 'Fn_1', 'arguments': '{"ok":'}],
    }
    parsed = structured_reply(incomplete, 'Fn_1')
    assert parsed.finish == 'length'
    assert parsed.error == 'truncated_json'

    refused = {
        'id': 'resp_ref',
        'status': 'completed',
        'output': [{'type': 'message', 'content': [{'type': 'refusal', 'refusal': 'policy'}]}],
    }
    parsed_ref = structured_reply(refused, 'Fn_1')
    assert parsed_ref.error == 'refused'


def test_load_local_env_overrides_stale_shell_by_default(tmp_path, monkeypatch):
    env_file = tmp_path / '.env'
    env_file.write_text('TEST_LOCAL_KEY="from-file"\nTEST_EXISTING="from-file"\n', encoding='utf-8')
    monkeypatch.delenv('TEST_LOCAL_KEY', raising=False)
    monkeypatch.setenv('TEST_EXISTING', 'from-shell')
    load_local_env(env_file, override=False)
    import os
    assert os.environ['TEST_LOCAL_KEY'] == 'from-file'
    assert os.environ['TEST_EXISTING'] == 'from-shell'
    load_local_env(env_file)
    assert cli.ROOT.is_dir()
    assert os.environ['TEST_EXISTING'] == 'from-file'


def test_cli_defaults_to_azure_and_allows_provider_override(tmp_path, monkeypatch):
    case = tmp_path / 'case.txt'
    case.write_text('Synthetic case\n', encoding='utf-8')
    captured = {}

    class DummyResult:
        class Report:
            status = 'complete'
        report = Report()
        model_requests = 0
        tool_calls = 0
        run_dir = tmp_path
        exit_code = 0

    def fake_run_mdt(input_bytes, config, **kwargs):
        captured['config'] = config
        return DummyResult()

    monkeypatch.setattr(cli, 'load_local_env', lambda *a, **kw: None)
    monkeypatch.setattr(cli, 'run_mdt', fake_run_mdt)

    assert cli.main(['-f', str(case), '--out', str(tmp_path / 'out1')]) == 0
    assert captured['config'].provider == DEFAULT_LIVE_PROVIDER == 'azure'
    assert captured['config'].model_name == KIMI_PRO

    assert cli.main(['-f', str(case), '--out', str(tmp_path / 'out2'),
                     '--provider', 'keystar', '--model', 'deepseek-pro']) == 0
    assert captured['config'].provider == 'keystar'
    assert captured['config'].model_name == 'deepseek-pro'

    assert cli.main(['-f', str(case), '--out', str(tmp_path / 'out3'),
                     '--provider', 'boyu']) == 0
    assert captured['config'].provider == 'boyu'
