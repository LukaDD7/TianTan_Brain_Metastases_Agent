"""Model migration must preserve roles and transmit tool-compatible parameters."""
import json
from pathlib import Path

import pytest

from core.evidence_policy import build_fingerprint
from utils import llm_factory


@pytest.mark.parametrize("role,model", [("brain", "gpt-6-sol"), ("subagent", "gpt-6-luna")])
@pytest.mark.parametrize("azure", [True, False])
def test_gpt6_tool_compatibility_reaches_sdk(monkeypatch, role, model, azure):
    prefix = "BRAIN" if role == "brain" else "SUBAGENT"
    monkeypatch.setattr(llm_factory.config, prefix + "_MODEL_NAME", model)
    monkeypatch.setattr(llm_factory.config, prefix + "_API_KEY", "synthetic-secret")
    monkeypatch.setattr(llm_factory.config, prefix + "_BASE_URL",
                        "https://synthetic.cognitiveservices.azure.com/" if azure else "https://synthetic.example/v1")
    client = getattr(llm_factory, "get_" + role + "_client_langchain")()
    assert client._default_params["reasoning_effort"] == "none"


def test_legacy_models_do_not_receive_new_parameters():
    assert llm_factory.chat_model_compatibility("gpt-5.4") == {}
    assert llm_factory.chat_model_compatibility("gpt-5.4-nano") == {}
    assert llm_factory.chat_model_compatibility("gpt-4o-mini") == {}
    assert llm_factory.chat_model_compatibility("gpt-6-sol-2026-09-22") == {"reasoning_effort": "none"}


def test_route_snapshot_pins_roles_without_secrets(monkeypatch):
    monkeypatch.setattr(llm_factory.config, "BRAIN_MODEL_NAME", "gpt-6-sol")
    monkeypatch.setattr(llm_factory.config, "BRAIN_API_KEY", "synthetic-secret")
    snapshot = llm_factory.model_route_snapshot()
    assert snapshot["brain"]["model"] == "gpt-6-sol"
    assert snapshot["brain"]["compatibility"] == {"reasoning_effort": "none"}
    encoded = json.dumps(snapshot)
    assert "synthetic-secret" not in encoded
    assert llm_factory.config.BRAIN_BASE_URL not in encoded
    monkeypatch.setattr(llm_factory.config, "BRAIN_MODEL_NAME", "gpt-5.4")
    assert llm_factory.model_route_snapshot() != snapshot


def test_model_configuration_is_in_source_fingerprint():
    assert "config.py" in build_fingerprint(Path(__file__).resolve().parents[2])
