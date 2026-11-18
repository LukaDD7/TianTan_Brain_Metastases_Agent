"""DeepAgents compaction uses a bounded custom-provider model profile."""
from types import SimpleNamespace

import pytest

from core.clinical_sa_middleware import (
    clinical_context_token_limit,
    configure_clinical_model_profile,
)


def test_custom_provider_gets_bounded_profile_for_deepagents():
    from deepagents.middleware.summarization import compute_summarization_defaults
    model = SimpleNamespace(profile=None)
    assert configure_clinical_model_profile(model) is model
    assert model.profile["max_input_tokens"] == 128000
    defaults = compute_summarization_defaults(model)
    assert defaults["trigger"] == ("fraction", 0.85)
    assert defaults["keep"] == ("fraction", 0.10)
    assert defaults["truncate_args_settings"]["trigger"] == ("fraction", 0.85)


def test_missing_optional_model_profile_does_not_disable_structured_execution():
    class StructuredOnlyModel:
        def with_structured_output(self, schema):
            return self

    model = StructuredOnlyModel()
    assert configure_clinical_model_profile(model) is model
    assert model.profile["max_input_tokens"] == 128000


def test_existing_provider_profile_is_not_overwritten():
    model = SimpleNamespace(profile={"max_input_tokens": 64000})
    configure_clinical_model_profile(model)
    assert model.profile["max_input_tokens"] == 64000


def test_context_bound_must_be_explicit_positive_integer(monkeypatch):
    monkeypatch.setenv("TIANTAN_CONTEXT_INPUT_TOKENS", "1000")
    with pytest.raises(ValueError, match="at least 16000"):
        clinical_context_token_limit()
    monkeypatch.setenv("TIANTAN_CONTEXT_INPUT_TOKENS", "not-a-number")
    with pytest.raises(ValueError, match="positive integer"):
        clinical_context_token_limit()
