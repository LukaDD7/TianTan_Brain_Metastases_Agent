"""Transport configuration is checked on real SDK clients without API calls."""
import pytest
from core.evidence_policy import build_fingerprint
from utils import llm_factory


@pytest.fixture
def azure(monkeypatch):
    monkeypatch.delenv("BRAIN_REQUEST_TIMEOUT_SECONDS", raising=False)
    monkeypatch.delenv("BRAIN_MAX_RETRIES", raising=False)
    monkeypatch.delenv("MAX_RETRIES", raising=False)
    monkeypatch.delenv("SUBAGENT_REQUEST_TIMEOUT_SECONDS", raising=False)
    monkeypatch.delenv("SUBAGENT_MAX_RETRIES", raising=False)
    for name, value in {
        "BRAIN_API_KEY": "synthetic-unit-key",
        "BRAIN_BASE_URL": "https://synthetic.cognitiveservices.azure.com/",
        "BRAIN_MODEL_NAME": "synthetic",
        "BRAIN_API_VERSION": "2025-01-01-preview",
        "SUBAGENT_API_KEY": "synthetic-unit-key",
        "SUBAGENT_BASE_URL": "https://synthetic.cognitiveservices.azure.com/",
        "SUBAGENT_MODEL_NAME": "synthetic",
        "SUBAGENT_API_VERSION": "2025-01-01-preview",
    }.items():
        monkeypatch.setattr(llm_factory.config, name, value)
    return monkeypatch


def test_azure_brain_default_is_long_enough_for_observed_report(azure):
    client = llm_factory.get_brain_client_langchain()
    assert client.request_timeout == client.root_client.timeout == 600
    assert client.root_client.max_retries == 3


def test_explicit_transport_reaches_real_sdk_without_affecting_sa(azure):
    azure.setenv("BRAIN_REQUEST_TIMEOUT_SECONDS", "900.5")
    azure.setenv("BRAIN_MAX_RETRIES", "0")
    client = llm_factory.get_brain_client_langchain()
    assert client.request_timeout == client.root_client.timeout == 900.5
    assert client.root_client.max_retries == 0
    sa = llm_factory.get_subagent_client_langchain()
    assert sa.request_timeout == sa.root_client.timeout == 300
    assert sa.root_client.max_retries == 2
    assert sa.root_client._client.timeout.read == 300


def test_specialist_http_read_timeout_cannot_override_explicit_sdk_bound(azure):
    azure.setenv("SUBAGENT_REQUEST_TIMEOUT_SECONDS", "240.5")
    azure.setenv("SUBAGENT_MAX_RETRIES", "0")
    sa = llm_factory.get_subagent_client_langchain()
    assert sa.request_timeout == sa.root_client.timeout == 240.5
    assert sa.root_client.max_retries == 0
    assert sa.root_client._client.timeout.read == 240.5
    assert sa.root_client._client.timeout.connect == 30
    assert llm_factory._shared_client.timeout.read == 1800


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "bad"])
def test_invalid_specialist_timeout_fails_clearly(azure, value):
    azure.setenv("SUBAGENT_REQUEST_TIMEOUT_SECONDS", value)
    with pytest.raises(ValueError, match="SUBAGENT_REQUEST_TIMEOUT_SECONDS"):
        llm_factory.get_subagent_client_langchain()


@pytest.mark.parametrize("value", ["-1", "1.5", "bad"])
def test_invalid_specialist_retries_fails_clearly(azure, value):
    azure.setenv("SUBAGENT_MAX_RETRIES", value)
    with pytest.raises(ValueError, match="SUBAGENT_MAX_RETRIES"):
        llm_factory.get_subagent_client_langchain()


def test_non_azure_specialist_uses_sdk_names_not_model_kwargs(azure):
    azure.setattr(llm_factory.config, "SUBAGENT_BASE_URL", "https://synthetic.example/v1")
    azure.setenv("SUBAGENT_REQUEST_TIMEOUT_SECONDS", "240.5")
    azure.setenv("SUBAGENT_MAX_RETRIES", "0")
    sa = llm_factory.get_subagent_client_langchain()
    assert sa.request_timeout == sa.root_client.timeout == 240.5
    assert sa.root_client.max_retries == 0
    assert sa.root_client._client.timeout.read == 240.5
    assert "request_timeout_seconds" not in sa.model_kwargs
    assert "sdk_max_retries" not in sa.model_kwargs


def test_other_provider_keeps_original_default(azure):
    azure.setattr(llm_factory.config, "BRAIN_BASE_URL", "https://synthetic.example/v1")
    assert llm_factory.brain_transport_settings() == {"request_timeout_seconds": 1800.0, "sdk_max_retries": 3}
    assert llm_factory.get_brain_client_langchain().root_client.timeout == 1800


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "bad"])
def test_invalid_timeout_fails_clearly(azure, value):
    azure.setenv("BRAIN_REQUEST_TIMEOUT_SECONDS", value)
    with pytest.raises(ValueError, match="BRAIN_REQUEST_TIMEOUT_SECONDS"):
        llm_factory.get_brain_client_langchain()


@pytest.mark.parametrize("value", ["-1", "1.5", "bad"])
def test_invalid_retries_fails_clearly(azure, value):
    azure.setenv("BRAIN_MAX_RETRIES", value)
    with pytest.raises(ValueError, match="BRAIN_MAX_RETRIES"):
        llm_factory.get_brain_client_langchain()


def test_transport_factory_is_pinned_in_source_context():
    from pathlib import Path
    assert "utils/llm_factory.py" in build_fingerprint(Path(__file__).resolve().parents[2])
