"""Boyue routing must be explicit, OpenAI-compatible and credential-safe."""
import importlib
import sys
from unittest.mock import patch

import pytest
from openai.types.chat import ChatCompletion
from pydantic import BaseModel

import config
from utils import llm_factory


@pytest.fixture(autouse=True)
def explicit_boyue_route(monkeypatch):
    # Legacy environment values must not silently undo the provider switch.
    monkeypatch.setenv("BRAIN_MODEL_NAME", "azure/gpt-6-sol")
    monkeypatch.setenv("SUBAGENT_MODEL_NAME", "azure/gpt-6-luna")
    monkeypatch.delenv("VLM_MODEL_NAME", raising=False)
    monkeypatch.setenv("BOYU_API_KEY", "synthetic-boyue-secret")
    monkeypatch.setenv("BOYU_API_BASE", "https://synthetic-boyue.example/v1/")


@pytest.mark.parametrize(('args', 'brain', 'specialist'), [
    ([], 'deepseek-v4-pro-0813', 'deepseek-v4-pro-0813'),
    (['--brain-model', 'boyue/qwen3.8-max', '--sa-model', 'boyue/qwen3.8-max'],
     'qwen3.8-max', 'qwen3.8-max'),
    (['--brain-model', 'boyue/fixture-brain', '--sa-model', 'boyue/fixture-specialist'],
     'fixture-brain', 'fixture-specialist'),
])
def test_boyue_brain_and_specialist_default_and_override(monkeypatch, args, brain, specialist):
    import dotenv
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *args, **kwargs: False)
    monkeypatch.setattr(sys, 'argv', ['mdt', *args])
    old_config = sys.modules.pop("config")
    try:
        fresh = importlib.import_module("config")
        assert fresh.BRAIN_MODEL_NAME == brain
        assert fresh.SUBAGENT_MODEL_NAME == specialist
        assert fresh.BRAIN_BASE_URL == "https://synthetic-boyue.example/v1"
        assert fresh.VLM_MODEL_NAME == "gpt-4o-mini"
    finally:
        sys.modules["config"] = old_config


def test_boyue_provider_uses_dedicated_environment_without_printing_key(monkeypatch):
    monkeypatch.setattr(config, "BRAIN_MODEL_NAME", "deepseek-v4.1-flash")
    monkeypatch.setattr(config, "BRAIN_API_KEY", "synthetic-boyue-secret")
    monkeypatch.setattr(config, "BRAIN_BASE_URL", "https://synthetic-boyue.example/v1")
    client = llm_factory.get_brain_client_langchain()
    assert client.model_name == "deepseek-v4.1-flash"
    assert str(client.openai_api_base) == "https://synthetic-boyue.example/v1"
    assert "reasoning_effort" not in client.model_kwargs


class RawResponse:
    def __init__(self, completion):
        self._completion = completion

    def parse(self):
        return self._completion


@pytest.mark.parametrize('model', ['deepseek-v4-pro-0813', 'qwen3.8-max'])
def test_boyue_structured_output_uses_function_tools_not_json_schema(model):
    class Output(BaseModel):
        ok: bool

    client = llm_factory.BoyueChatOpenAI(
        model=model, api_key="synthetic-key",
        base_url="https://synthetic-boyue.example/v1")
    captured = {}

    def capture(*args, **kwargs):
        captured.update(kwargs)
        captured.pop("extra_headers", None)
        return RawResponse(ChatCompletion(
            id="chat-1", created=1, model=model, object="chat.completion",
            choices=[{"index": 0, "finish_reason": "tool_calls", "message": {
                "role": "assistant", "content": None,
                "tool_calls": [{"id": "call-1", "type": "function", "function": {
                    "name": "Output", "arguments": '{"ok": true}',
                }}],
            }}],
        ))

    with patch.object(client.root_client.chat.completions, "create", side_effect=capture):
        result = client.with_structured_output(Output).invoke("Return Output")
    assert result.ok is True
    assert captured["model"] == model
    assert "response_format" not in captured
    assert captured["tools"][0]["function"]["name"] == "Output"


def test_boyue_rejects_unsupported_structured_output_method():
    with pytest.raises(ValueError, match="function_calling only"):
        llm_factory.BoyueChatOpenAI.with_structured_output(None, method="json_schema")


def test_boyue_missing_credentials_fail_before_transport(monkeypatch):
    monkeypatch.delenv("BOYU_API_KEY", raising=False)
    name, key, url, version = config.parse_model_string("boyue/deepseek-v4.1-flash")
    assert name == "deepseek-v4.1-flash"
    assert key is None
    assert url == "https://synthetic-boyue.example/v1"
    assert version is None
