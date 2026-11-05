"""Clinical SA completion boundary, independent of external model credentials.

The installed deepagents factory always adds its own summarizer. Do not append a
second ``SummarizationMiddleware``: LangGraph rejects duplicate middleware names,
and stacked event-based summarizers also risk applying the same cutoff twice.
"""
from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import SystemMessage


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
    """Retain deepagents' sole default summarizer and add the clinical boundary.

    ``model`` and ``backend`` remain explicit to make this factory replaceable
    when deepagents exposes a summarizer override. Current versions have no such
    override; constructing another summarizer here is not a valid substitute.
    """
    del model, backend
    return [ClinicalOutputBoundaryMiddleware(), *(extra or [])]
