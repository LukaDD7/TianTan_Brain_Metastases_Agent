"""Bounded DeepAgents compaction and clinical completion boundaries.

DeepAgents owns the only summarizer in the stack. Configure its model profile
rather than adding a second summarization middleware or trusting large default
thresholds for a custom provider deployment.
"""
import os

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import SystemMessage


DEFAULT_CLINICAL_CONTEXT_TOKENS = 128000


def clinical_context_token_limit():
    """Explicit runtime bound; it is not a claim about the provider's hard limit."""
    raw = os.environ.get("TIANTAN_CONTEXT_INPUT_TOKENS")
    if raw is None:
        return DEFAULT_CLINICAL_CONTEXT_TOKENS
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError("TIANTAN_CONTEXT_INPUT_TOKENS must be a positive integer") from exc
    if value < 16000:
        raise ValueError("TIANTAN_CONTEXT_INPUT_TOKENS must be at least 16000")
    return value


def configure_clinical_model_profile(model):
    """Give DeepAgents a bounded context profile before its factory runs."""
    limit = clinical_context_token_limit()
    if model is None:
        return model
    profile = dict(getattr(model, "profile", None) or {})
    if not isinstance(profile.get("max_input_tokens"), int):
        profile["max_input_tokens"] = limit
    try:
        model.profile = profile
    except (AttributeError, TypeError, ValueError):
        # Provider adapters that expose a read-only computed profile cannot be
        # configured locally. The graph preserves its separate execution bounds;
        # do not turn a model with structured output into an unintended direct
        # LLM fallback merely because its optional profile is immutable.
        return model
    return model


class ClinicalOutputBoundaryMiddleware(AgentMiddleware):
    """Keep history compaction from becoming an unbounded file-recovery task."""

    def wrap_model_call(self, request, handler):
        instruction = (
            "Clinical SA completion boundary: the summary and current tool results are sufficient "
            "working memory. Do not read /conversation_history/, restart retrieval, or delegate a "
            "subagent merely to reconstruct the transcript. If required evidence is absent, disclose "
            "that limitation in the structured Output and submit it now. Do not claim unexecuted tools."
        )
        # Other deepagent middleware converts system content to content blocks.
        # Concatenating a string with that list raises before the model call.
        original = request.system_message
        content = [*original.content_blocks] if original is not None else []
        content.append({"type": "text", "text": instruction})
        return handler(request.override(system_message=SystemMessage(content_blocks=content)))


def clinical_middleware_stack(model, backend, extra):
    """Retain DeepAgents' sole default summarizer and add the clinical boundary.

    ``model`` and ``backend`` remain explicit to make this factory replaceable
    when deepagents exposes a summarizer override. Current versions have no such
    override; constructing another summarizer here is not a valid substitute.
    """
    del model, backend
    return [ClinicalOutputBoundaryMiddleware(), *(extra or [])]
