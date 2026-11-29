"""DeepAgents compaction and scoped clinical request projection tests."""
import json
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


def test_specialist_visibility_removes_irrelevant_harness_tools():
    from types import SimpleNamespace
    from core.clinical_sa_middleware import SpecialistToolVisibilityMiddleware

    tools = [
        {"name": name} for name in (
            "write_todos", "task", "execute", "write_file", "edit_file", "glob",
            "grep", "ls", "read_file", "search_evidence", "FakeOutput",
        )
    ]

    class Request:
        def __init__(self, values):
            self.tools = values

        def override(self, **updates):
            return SimpleNamespace(**{**self.__dict__, **updates})

    primary = SpecialistToolVisibilityMiddleware("primary-oncology-specialist")
    visible = primary.wrap_model_call(Request(tools), lambda request: request.tools)
    assert {tool["name"] for tool in visible} == {"read_file", "search_evidence", "FakeOutput"}

    imaging = SpecialistToolVisibilityMiddleware("imaging-specialist")
    visible = imaging.wrap_model_call(Request(tools), lambda request: request.tools)
    assert {tool["name"] for tool in visible} == {
        "read_file", "glob", "grep", "ls", "search_evidence", "FakeOutput",
    }


def test_stable_pharmacy_revision_blocks_history_reads_in_sync_and_async_paths():
    import asyncio
    from langchain_core.messages import ToolMessage
    from core.clinical_sa_middleware import SpecialistToolVisibilityMiddleware

    class Request:
        def __init__(self):
            self.tools = [{"name": "read_file"}, {"name": "fetch_evidence_receipt"}]
            self.tool_call = {
                "name": "read_file", "id": "history-read", "args": {
                    "file_path": "/conversation_history/old.jsonl", "offset": 9000,
                },
            }

        def override(self, **updates):
            return SimpleNamespace(**{**self.__dict__, **updates})

    middleware = SpecialistToolVisibilityMiddleware(
        "oncology-pharmacy-specialist", exclude_tools={"read_file"})
    visible = middleware.wrap_model_call(Request(), lambda request: request.tools)
    assert [tool["name"] for tool in visible] == ["fetch_evidence_receipt"]

    def forbidden_handler(request):
        raise AssertionError("A hidden history read must not reach the filesystem")

    blocked = middleware.wrap_tool_call(Request(), forbidden_handler)
    assert isinstance(blocked, ToolMessage)
    assert json.loads(blocked.content) == {
        "status": "blocked_by_policy", "reason": "tool_not_in_specialist_scope",
        "tool": "read_file",
        "recovery": "Use only the disclosed specialist tools for the current clinical task.",
    }

    async def verify_async():
        visible_async = await middleware.awrap_model_call(
            Request(), lambda request: asyncio.sleep(0, result=request.tools))
        assert [tool["name"] for tool in visible_async] == ["fetch_evidence_receipt"]

        async def async_forbidden_handler(request):
            raise AssertionError("Async history reads must be blocked too")

        return await middleware.awrap_tool_call(Request(), async_forbidden_handler)

    blocked_async = asyncio.run(verify_async())
    assert json.loads(blocked_async.content)["status"] == "blocked_by_policy"


def test_stable_revision_visibility_uses_one_real_middleware_instance():
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langchain_core.messages import AIMessage, HumanMessage
    from pydantic import BaseModel, Field
    from core.clinical_sa_middleware import SpecialistToolVisibilityMiddleware, create_clinical_agent
    from core.schema_utils import make_tool_strategy

    class SyntheticResult(BaseModel):
        result: str

    class ToolModel(FakeMessagesListChatModel):
        bound_tool_names: list[str] = Field(default_factory=list)

        def bind_tools(self, tools, **kwargs):
            self.bound_tool_names = [getattr(tool, "name", None) or tool.get("name") for tool in tools]
            return self

    model = ToolModel(responses=[AIMessage(content="", tool_calls=[{
        "name": "SyntheticResult", "args": {"result": "completed"},
        "id": "output-stable-revision", "type": "tool_call",
    }])])
    agent = create_clinical_agent(
        model=model, name="oncology-pharmacy-specialist", tools=[],
        middleware=[
            SpecialistToolVisibilityMiddleware(
                "oncology-pharmacy-specialist", exclude_tools={"read_file"}),
            SpecialistToolVisibilityMiddleware(
                "oncology-pharmacy-specialist", exclude_tools={"search_evidence"}),
        ],
        response_format=make_tool_strategy(SyntheticResult),
    )
    result = agent.invoke({"messages": [HumanMessage(content="synthetic revision")]})
    assert result["structured_response"].result == "completed"
    assert not {"read_file", "search_evidence"}.intersection(model.bound_tool_names)


def _old_receipt_message():
    from langchain_core.messages import ToolMessage
    payload = {
        "handoff_version": "1.0.0",
        "receipt_handle": "E-source",
        "tool_name": "search_evidence",
        "status": "success",
        "hits": [{
            "evidence_handle": "E-source:hit:1",
            "text": "evidence-" + "x" * 4000,
            "provenance": {
                "corpus_id": "guideline", "line_range": [10, 30],
                "document_id": "doc", "unrelated_large_field": "y" * 4000,
            },
        }],
    }
    return ToolMessage(content=json.dumps(payload), tool_call_id="old-search", name="search_evidence")


def test_old_evidence_projection_is_compact_recoverable_and_non_mutating():
    from langchain_core.messages import HumanMessage
    from core.clinical_sa_middleware import project_clinical_history

    original = _old_receipt_message()
    original_content = original.content
    recent = [HumanMessage(content=f"recent-{index}") for index in range(12)]
    projected = project_clinical_history([original, *recent])

    assert original.content == original_content
    assert projected[1:] == recent
    assert all(projected[index + 1] is recent[index] for index in range(12))
    body = json.loads(projected[0].content)
    assert body["receipt_handle"] == "E-source"
    assert body["hits"][0]["evidence_handle"] == "E-source:hit:1"
    assert body["hits"][0]["provenance"] == {
        "corpus_id": "guideline", "line_range": [10, 30], "document_id": "doc",
    }
    assert body["hits"][0]["read_required"] is True
    assert body["hits"][0]["next_read"] == {
        "tool_name": "fetch_evidence_receipt",
        "args": {"receipt_id": "E-source:hit:1", "offset": 0, "max_chars": 12000},
    }
    assert "text" not in body["hits"][0]
    assert len(body["hits"][0]["text_preview"]) == 500
    assert "unrelated_large_field" not in body["hits"][0]["provenance"]
    assert len(projected[0].content) < len(original.content) // 3


def test_recent_legacy_output_and_image_messages_are_not_projected():
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
    from core.clinical_sa_middleware import project_clinical_history

    old = _old_receipt_message()
    legacy = ToolMessage(content="legacy full result " + "z" * 5000, tool_call_id="legacy")
    output_call = {"name": "FakeOutput", "id": "output-1", "args": {"large": "q" * 5000}}
    output_ai = AIMessage(content="", tool_calls=[output_call])
    output_tool = ToolMessage(
        content=json.dumps({"evidence_handle": "E-output", "text": "full output"}),
        tool_call_id="output-1", name="FakeOutput",
    )
    image = ToolMessage(
        content=[{"type": "text", "text": json.dumps({"evidence_handle": "E-image"})},
                 {"type": "image_url", "image_url": {"url": "data:image/png;base64,abc"}}],
        tool_call_id="image-1", name="view_evidence_page",
    )
    recent_receipt = _old_receipt_message()
    recent_receipt.tool_call_id = "recent-search"
    messages = [old, legacy, output_ai, output_tool, image,
                *[HumanMessage(content=str(index)) for index in range(11)], recent_receipt]

    projected = project_clinical_history(messages)
    assert projected[0] is not old
    assert projected[1] is legacy
    assert projected[2] is output_ai
    assert projected[3] is output_tool
    assert projected[4] is image
    assert projected[-1] is recent_receipt
    assert output_ai.tool_calls[0]["args"]["large"] == "q" * 5000


def test_old_framework_file_reads_are_previewed_without_mutating_checkpoint():
    from langchain_core.messages import AIMessage, ToolMessage
    from core.clinical_sa_middleware import project_clinical_history

    old_text = "old transcript " + "h" * 80000
    latest_text = "latest tool result " + "L" * 80000
    skill_text = "skill instructions " + "s" * 5000
    old_call = {
        "name": "read_file", "id": "history-read", "type": "tool_call",
        "args": {"file_path": "/conversation_history/session.md", "offset": 2280},
    }
    latest_call = {
        "name": "read_file", "id": "latest-read", "type": "tool_call",
        "args": {"file_path": "/large_tool_results/result.txt", "limit": 120},
    }
    parallel_call = {
        "name": "read_file", "id": "parallel-read", "type": "tool_call",
        "args": {"file_path": "/conversation_history/parallel.md", "offset": 100},
    }
    skill_call = {
        "name": "read_file", "id": "skill-read", "type": "tool_call",
        "args": {"file_path": "/skills/pdf-inspector/SKILL.md"},
    }
    old = ToolMessage(
        content=old_text, tool_call_id="history-read", name="read_file")
    latest = ToolMessage(
        content=latest_text, tool_call_id="latest-read", name="read_file")
    parallel_text = "parallel tool result " + "P" * 80000
    parallel = ToolMessage(
        content=parallel_text, tool_call_id="parallel-read", name="read_file")
    skill = ToolMessage(content=skill_text, tool_call_id="skill-read", name="read_file")
    messages = [
        AIMessage(content="", tool_calls=[old_call]), old,
        AIMessage(content="", tool_calls=[skill_call]), skill,
        AIMessage(content="", tool_calls=[latest_call, parallel_call]), latest, parallel,
        AIMessage(content="", tool_calls=[{
            "name": "fetch_evidence_receipt", "id": "later-evidence", "type": "tool_call",
            "args": {"receipt_id": "E-source"},
        }]),
        ToolMessage(
            content="later evidence result", tool_call_id="later-evidence",
            name="fetch_evidence_receipt"),
    ]

    projected = project_clinical_history(messages)

    assert old.content == old_text
    assert projected[1] is not old
    body = json.loads(projected[1].content)
    assert body["history_projection"] == {
        "kind": "older_framework_file_read", "original_chars": len(old_text),
        "read_arguments": old_call["args"],
    }
    assert body["text_preview"] == old_text[:500]
    assert "overlapping bulk reads" in body["read_instruction"]
    assert len(projected[1].content) < 1000
    assert projected[3] is skill
    assert projected[5] is latest
    assert projected[6] is parallel
    assert latest.content == latest_text
    assert parallel.content == parallel_text


def test_projected_read_preserves_continuation_not_restarts_section():
    from langchain_core.messages import ToolMessage
    from core.clinical_sa_middleware import project_clinical_history

    continuation = {
        "tool_name": "fetch_evidence_receipt",
        "args": {"receipt_id": "E-source:section:warnings", "offset": 12000, "max_chars": 12000},
    }
    message = ToolMessage(content=json.dumps({
        "evidence_handle": "E-read", "resolved_source_handle": "E-source:section:warnings",
        "continuation_handle": "E-source:section:warnings", "offset": 0,
        "continuation_offset": 12000, "next_read": continuation,
        "text": "w" * 12000, "read_required": True, "truncated": True,
    }), tool_call_id="read-1", name="fetch_evidence_receipt")
    projected = project_clinical_history([message, *[_old_receipt_message() for _ in range(12)]])
    body = json.loads(projected[0].content)
    assert body["next_read"] == continuation
    assert body["evidence_handle"] == "E-read"
    assert body["text_preview_truncated"] is True
    assert body["read_required"] is True


def test_stage1_downstream_projection_preserves_clinical_claims_and_original():
    from core.clinical_sa_middleware import project_stage1_output_for_downstream

    output = {
        "reasoning": "Keep the complete clinical reasoning.",
        "oncology_citations": [{
            "claim": "Keep this claim",
            "evidence_handle": "E-source:hit:1",
            "source_core_summary": "source-" + "x" * 5000,
            "source_provenance": {
                "document_id": "doc", "line_range": [1, 20], "path": "/local/path",
                "ranking": {"rrf_score": 0.1},
            },
            "tool_args": {"query": "large replay payload"},
            "tool_args_json": "{\"query\":\"large replay payload\"}",
        }],
        "systemic_assessment": {"options": [{
            "claim": "Nested claim",
            "evidence_receipt_id": "er_nested",
            "source_core_summary": "nested-" + "y" * 3000,
        }]},
        "patient_citation": {
            "claim": "No recoverable handle", "source_core_summary": "p" * 3000,
        },
    }
    original = json.loads(json.dumps(output))
    projected = project_stage1_output_for_downstream(output)

    assert output == original
    assert projected["reasoning"] == output["reasoning"]
    citation = projected["oncology_citations"][0]
    assert citation["claim"] == "Keep this claim"
    assert citation["evidence_handle"] == "E-source:hit:1"
    assert citation["source_core_summary"] == ("source-" + "x" * 5000)[:1200]
    assert citation["source_core_summary_projection"]["original_chars"] == 5007
    assert citation["source_provenance"] == {"document_id": "doc", "line_range": [1, 20]}
    assert "tool_args" not in citation and "tool_args_json" not in citation
    nested = projected["systemic_assessment"]["options"][0]
    assert nested["source_core_summary_projection"]["read_required"] is True
    assert len(nested["source_core_summary"]) == 1200
    assert projected["patient_citation"]["source_core_summary"] == "p" * 3000


def test_clinical_model_middleware_supports_async_calls():
    import asyncio
    from langchain_core.messages import HumanMessage, SystemMessage
    from core.clinical_sa_middleware import (
        ClinicalHistoryProjectionMiddleware,
        ClinicalOutputBoundaryMiddleware,
        SpecialistToolVisibilityMiddleware,
    )

    class Request:
        def __init__(self):
            self.tools = [{"name": "write_todos"}, {"name": "search_evidence"}]
            self.messages = [_old_receipt_message(), *[HumanMessage(content=str(i)) for i in range(12)]]
            self.system_message = SystemMessage(content="original")

        def override(self, **updates):
            return SimpleNamespace(**{**self.__dict__, **updates})

    async def handler(request):
        return request

    request = Request()
    scoped = asyncio.run(SpecialistToolVisibilityMiddleware(
        "primary-oncology-specialist").awrap_model_call(request, handler))
    assert [tool["name"] for tool in scoped.tools] == ["search_evidence"]

    bounded = asyncio.run(ClinicalOutputBoundaryMiddleware().awrap_model_call(request, handler))
    assert "original" in bounded.system_message.text
    assert "Clinical SA completion boundary" in bounded.system_message.text

    projected = asyncio.run(ClinicalHistoryProjectionMiddleware().awrap_model_call(request, handler))
    assert projected.messages[0] is not request.messages[0]
    assert json.loads(projected.messages[0].content)["history_projection"]
    assert projected.messages[1:] == request.messages[1:]


def test_history_projection_marks_omitted_short_hits_unresolved():
    from langchain_core.messages import HumanMessage, ToolMessage
    from core.clinical_sa_middleware import project_clinical_history

    message = ToolMessage(content=json.dumps({
        "handoff_version": "1.0.0", "receipt_handle": "E-root",
        "hits": [{"evidence_handle": f"E-{i}", "text": f"short-{i}"} for i in range(5)],
        "read_required": False, "truncated": False,
    }), tool_call_id="search-1", name="search_evidence")
    projected = project_clinical_history([message, *[HumanMessage(content=str(i)) for i in range(12)]])
    body = json.loads(projected[0].content)
    assert body["hits_total"] == 5 and body["hits_omitted"] == 1
    assert body["read_required"] is True and body["truncated"] is True
    assert body["next_read"]["args"] == {
        "receipt_id": "E-root", "offset": 0, "max_chars": 12000,
    }


def test_scoped_agent_blocks_hidden_tool_in_real_tool_node():
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
    from pydantic import BaseModel, Field
    from core.clinical_sa_middleware import create_clinical_agent
    from core.schema_utils import make_tool_strategy

    class ToolModel(FakeMessagesListChatModel):
        bound_tool_names: list[str] = Field(default_factory=list)

        def bind_tools(self, tools, **kwargs):
            self.bound_tool_names = [getattr(tool, "name", None) or tool.get("name") for tool in tools]
            return self

    class SyntheticResult(BaseModel):
        result: str

    model = ToolModel(responses=[
        AIMessage(content="", tool_calls=[{
            "name": "write_file", "args": {"file_path": "/should-not-exist", "content": "no"},
            "id": "write-1", "type": "tool_call",
        }]),
        AIMessage(content="", tool_calls=[{
            "name": "SyntheticResult", "args": {"result": "completed"},
            "id": "output-1", "type": "tool_call",
        }]),
    ])
    agent = create_clinical_agent(
        model=model, name="imaging-specialist", tools=[],
        response_format=make_tool_strategy(SyntheticResult),
    )
    result = agent.invoke({"messages": [HumanMessage(content="synthetic")]})
    blocked = next(m for m in result["messages"] if isinstance(m, ToolMessage) and m.tool_call_id == "write-1")
    assert json.loads(blocked.content)["reason"] == "tool_not_in_specialist_scope"
    assert result["structured_response"].result == "completed"
    assert not (result.get("files") or {}).get("/should-not-exist")
    assert "read_file" in model.bound_tool_names
    assert not {"write_todos", "task", "execute", "write_file", "edit_file"}.intersection(model.bound_tool_names)


@pytest.mark.parametrize("use_async", [False, True])
def test_imaging_skill_is_visible_and_readable_through_real_scoped_backend(use_async):
    import asyncio
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
    from pydantic import BaseModel, Field
    from core.clinical_sa_middleware import create_clinical_agent
    from core.sa_configs import get_sa_config
    from core.schema_utils import make_tool_strategy

    class SyntheticResult(BaseModel):
        result: str

    class SkillModel(FakeMessagesListChatModel):
        requests: list[list[str]] = Field(default_factory=list)

        def bind_tools(self, tools, **kwargs):
            return self

        def _generate(self, messages, *args, **kwargs):
            self.requests.append([str(message.content) for message in messages])
            return super()._generate(messages, *args, **kwargs)

    config = get_sa_config("imaging-specialist", resolve_model=False)
    model = SkillModel(responses=[
        AIMessage(content="", tool_calls=[{
            "name": "read_file", "args": {"file_path": "/skills/pdf-inspector/SKILL.md"},
            "id": "read-skill", "type": "tool_call",
        }]),
        AIMessage(content="", tool_calls=[{
            "name": "SyntheticResult", "args": {"result": "completed"},
            "id": "output-skill", "type": "tool_call",
        }]),
    ])
    agent = create_clinical_agent(
        model=model, name=config["name"], tools=[], system_prompt=config["system_prompt"],
        backend=config["backend"], skills=config["skills"],
        response_format=make_tool_strategy(SyntheticResult),
    )
    payload = {"messages": [HumanMessage(content="synthetic")]}
    result = asyncio.run(agent.ainvoke(payload)) if use_async else agent.invoke(payload)
    read = next(m for m in result["messages"]
                if isinstance(m, ToolMessage) and m.tool_call_id == "read-skill")
    assert "Scoped PDF inspection" in read.content
    assert "file-not-found" not in read.content.lower()
    disclosure = next(content for request in model.requests for content in request
                      if "/skills/pdf-inspector/SKILL.md" in content)
    assert "Read-only PDF evidence inspection" in disclosure
    assert result["structured_response"].result == "completed"


def test_projection_precedes_real_summarizer_threshold_check():
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
    from pydantic import BaseModel, Field
    from core.clinical_sa_middleware import create_clinical_agent
    from core.schema_utils import make_tool_strategy

    class SpyModel(FakeMessagesListChatModel):
        request_chars: list[int] = Field(default_factory=list)

        def bind_tools(self, *args, **kwargs):
            return self

        def _generate(self, messages, *args, **kwargs):
            self.request_chars.append(sum(len(str(message.content)) for message in messages))
            return super()._generate(messages, *args, **kwargs)

    class SyntheticResult(BaseModel):
        result: str

    payload = {
        "handoff_version": "1.0.0", "receipt_handle": "E-large",
        "hits": [{"evidence_handle": "E-large:hit:1", "text": "x" * 60000}],
    }
    history = [
        HumanMessage(content="synthetic task"),
        AIMessage(content="", tool_calls=[{
            "name": "search_evidence", "args": {"query": "synthetic"},
            "id": "search-large", "type": "tool_call",
        }]),
        ToolMessage(content=json.dumps(payload), tool_call_id="search-large", name="search_evidence"),
        *[HumanMessage(content=f"recent-{i}") for i in range(12)],
    ]
    model = SpyModel(responses=[AIMessage(content="", tool_calls=[{
        "name": "SyntheticResult", "args": {"result": "completed"},
        "id": "output-large", "type": "tool_call",
    }])])
    model.profile = {"max_input_tokens": 16000}
    agent = create_clinical_agent(
        model=model, name="primary-oncology-specialist", tools=[],
        response_format=make_tool_strategy(SyntheticResult),
    )
    result = agent.invoke({"messages": history})
    assert result["structured_response"].result == "completed"
    assert len(model.request_chars) == 1
    assert model.request_chars[0] < 10000


def test_evidence_workset_preserves_real_handles_ranges_and_unique_continuation():
    from langchain_core.messages import ToolMessage
    from core.clinical_sa_middleware import build_evidence_workset

    messages = []
    offsets = (0, 1600, 4600, 7600, 8600, 9600)
    sizes = (1600, 3000, 3000, 1000, 1000, 1000)
    for index, (offset, size) in enumerate(zip(offsets, sizes)):
        messages.append(ToolMessage(content=json.dumps({
            "status": "success", "resolved_source_handle": "E-parent:section:dosage",
            "continuation_handle": "E-parent:section:dosage", "parent_receipt_id": "er-parent",
            "evidence_handle": f"E-read-{index}", "offset": offset, "text": "x" * size,
            "next_read": {"tool_name": "fetch_evidence_receipt", "args": {
                "receipt_id": "E-parent:section:dosage", "offset": offset + size,
                "max_chars": 12000,
            }},
        }), tool_call_id=f"read-{index}", name="fetch_evidence_receipt"))
    messages.append(ToolMessage(content=json.dumps({
        "status": "error", "reason": "non_contiguous_receipt_read", "evidence_handle": "not-executed",
        "offset": 0, "text": "must not enter sources or attempts",
    }), tool_call_id="rejected", name="fetch_evidence_receipt"))
    messages.append(ToolMessage(content=json.dumps([
        {"path": "/patient/imaging.pdf", "size": 1234},
    ]), tool_call_id="file-list", name="glob"))
    workset = build_evidence_workset(messages)
    source = workset["sources"][0]
    assert source["covered_ranges"] == [[0, 10600]]
    assert [read["evidence_handle"] for read in source["reads"]] == [
        "E-read-2", "E-read-3", "E-read-4", "E-read-5"]
    assert source["reads_omitted"] == 2
    assert source["next_read"]["args"]["offset"] == 10600
    assert len(source["text_preview"]) == 240
    assert workset["execution_attempts"] == [{
        "status": "error", "reason": "non_contiguous_receipt_read",
        "evidence_handle": "not-executed",
    }]
    assert "must not enter sources or attempts" not in json.dumps(workset)


def test_workset_preserves_all_sources_and_is_added_only_to_model_request():
    from langchain_core.messages import SystemMessage, ToolMessage
    from core.clinical_sa_middleware import ClinicalHistoryProjectionMiddleware, build_evidence_workset

    reads = []
    for index in range(10):
        source_handle = "E-source-0:section:dosage" if index == 0 else f"E-source-{index}"
        evidence_handle = "E-dosage-read" if index == 0 else f"E-read-{index}"
        reads.append(ToolMessage(content=json.dumps({
            "status": "success", "continuation_handle": source_handle,
            "evidence_handle": evidence_handle, "offset": 0, "text": "x" * 500,
            "next_read": None,
        }), tool_call_id=f"read-{index}", name="fetch_evidence_receipt"))
    original = SystemMessage(content="clinical instructions")
    request = SimpleNamespace(messages=reads, system_message=original)
    request.override = lambda **updates: SimpleNamespace(**{**request.__dict__, **updates})
    projected = ClinicalHistoryProjectionMiddleware().wrap_model_call(request, lambda value: value)
    workset = json.loads(projected.system_message.content_blocks[-1]["text"])
    assert len(workset["sources"]) == 10
    assert workset["sources_omitted"] == 0
    assert workset["sources"][0]["source_handle"] == "E-source-0:section:dosage"
    assert workset["sources"][0]["reads"][0]["evidence_handle"] == "E-dosage-read"
    assert build_evidence_workset(reads, max_sources=1)["sources"] == workset["sources"]
    assert request.system_message is original
    assert all("executed_evidence_workset" not in message.content for message in reads)


def test_workset_replays_do_not_displace_unique_windows_or_attempts():
    from langchain_core.messages import ToolMessage
    from core.clinical_sa_middleware import build_evidence_workset

    messages = []
    for index in range(4):
        messages.append(ToolMessage(content=json.dumps({
            "status": "success", "continuation_handle": "E-source",
            "evidence_handle": f"E-read-{index}", "offset": index * 100,
            "text": chr(65 + index) * 100, "next_read": None,
        }), tool_call_id=f"read-{index}", name="fetch_evidence_receipt"))
    messages.extend([messages[0], messages[0], messages[0]])
    failure = ToolMessage(content=json.dumps({
        "handoff_version": "1.0.0", "receipt_handle": "E-failed",
        "status": "no_hits", "retrieval_status": "no_hits",
        "tool_name": "pubmed_search_skill", "tool_args_json": '{"queries":["x"]}',
    }), tool_call_id="failed", name="pubmed_search_skill")
    messages.extend([failure, failure, failure])

    workset = build_evidence_workset(messages)
    source = workset["sources"][0]
    assert [read["evidence_handle"] for read in source["reads"]] == [
        "E-read-0", "E-read-1", "E-read-2", "E-read-3"]
    assert source["reads_omitted"] == 0
    assert source["covered_ranges"] == [[0, 400]]
    assert workset["execution_attempts"] == [{
        "handoff_version": "1.0.0", "status": "no_hits", "retrieval_status": "no_hits",
        "tool_name": "pubmed_search_skill", "tool_args_json": '{"queries":["x"]}',
        "receipt_handle": "E-failed",
    }]


def test_failed_handoffs_are_compact_execution_attempts_even_without_sources():
    from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
    from core.clinical_sa_middleware import (
        ClinicalHistoryProjectionMiddleware, build_evidence_workset, project_clinical_history,
    )

    messages = [
        ToolMessage(content=json.dumps({
            "handoff_version": "1.0.0", "receipt_handle": "E-blocked",
            "evidence_receipt_id": "er-blocked", "evidence_handle": "E-blocked:hit:1",
            "status": "blocked_by_policy", "retrieval_status": "error",
            "reason": "label_date_outside_or_unknown_at_knowledge_cutoff",
            "origin_tool_name": "drug_label_lookup_skill",
            "origin_tool_args_json": json.dumps({"drug_name": "osimertinib"}),
            "identity": {"canonical_name": "osimertinib"},
            "text": "blocked full body must not be projected",
        }), tool_call_id="blocked", name="fetch_evidence_receipt"),
        ToolMessage(content=json.dumps({
            "handoff_version": "1.0.0", "requested_handle": "E-error",
            "status": "error", "retrieval_status": "error", "reason": "network_failure",
            "tool_name": "search_evidence", "tool_args_json": json.dumps({"query": "osimertinib"}),
            "attempts": [{"source": "DailyMed", "request_ok": False, "error": "fixture outage"}],
            "text": "error full body must not be projected",
        }), tool_call_id="error", name="search_evidence"),
    ]
    workset = build_evidence_workset(messages)
    assert workset["sources"] == []
    assert workset["sources_omitted"] == 0
    assert len(workset["execution_attempts"]) == 2
    blocked, error = workset["execution_attempts"]
    assert blocked["status"] == "blocked_by_policy"
    assert blocked["retrieval_status"] == "error"
    assert blocked["reason"] == "label_date_outside_or_unknown_at_knowledge_cutoff"
    assert blocked["origin_tool_name"] == "drug_label_lookup_skill"
    assert json.loads(blocked["origin_tool_args_json"]) == {"drug_name": "osimertinib"}
    assert blocked["identity"] == {"canonical_name": "osimertinib"}
    assert blocked["receipt_handle"] == "E-blocked"
    assert blocked["evidence_handle"] == "E-blocked:hit:1"
    assert error["status"] == "error" and error["requested_handle"] == "E-error"
    assert error["attempts"][0]["error"] == "fixture outage"
    assert json.loads(error["tool_args_json"]) == {"query": "osimertinib"}
    serialized = json.dumps(workset)
    assert "full body must not be projected" not in serialized
    older = project_clinical_history([*messages, *[HumanMessage(content=str(i)) for i in range(12)]])
    assert json.loads(older[1].content)["attempts"][0]["error"] == "fixture outage"
    assert "error full body must not be projected" not in older[1].content

    original = SystemMessage(content="clinical instructions")
    request = SimpleNamespace(messages=messages, system_message=original)
    request.override = lambda **updates: SimpleNamespace(**{**request.__dict__, **updates})
    projected = ClinicalHistoryProjectionMiddleware().wrap_model_call(request, lambda value: value)
    injected = json.loads(projected.system_message.content_blocks[-1]["text"])
    assert injected["execution_attempts"] == workset["execution_attempts"]
    assert request.system_message is original
    assert all("executed_evidence_workset" not in message.content for message in messages)


def test_raw_read_of_failed_receipt_is_not_projected_as_clinical_source_text():
    from langchain_core.messages import HumanMessage, ToolMessage
    from core.clinical_sa_middleware import build_evidence_workset, project_clinical_history
    message = ToolMessage(content=json.dumps({
        "handoff_version": "1.0.0", "status": "success",
        "original_retrieval_status": "error", "evidence_handle": "E-raw-read",
        "receipt_handle": "E-raw-read", "continuation_handle": "E-parent",
        "offset": 0, "text": "raw failed retrieval body",
    }), tool_call_id="raw-failed", name="fetch_evidence_receipt")
    workset = build_evidence_workset([message])
    assert workset["sources"] == []
    assert workset["execution_attempts"][0]["original_retrieval_status"] == "error"
    older = project_clinical_history([message, *[HumanMessage(content=str(i)) for i in range(12)]])
    projected = json.loads(older[0].content)
    assert "text" not in projected and "text_preview" not in projected


def test_pre_truncated_attempt_omissions_are_accumulated_not_recomputed():
    from langchain_core.messages import HumanMessage, ToolMessage
    from core.clinical_sa_middleware import build_evidence_workset, project_clinical_history
    message = ToolMessage(content=json.dumps({
        "handoff_version": "1.0.0", "status": "error", "retrieval_status": "error",
        "receipt_handle": "E-failed", "attempts_omitted": 76,
        "attempts": [{"source": "DailyMed", "request_ok": False, "error": "outage"}
                     for _ in range(24)],
    }), tool_call_id="failed", name="pharmacy_label_lookup")
    attempt = build_evidence_workset([message])["execution_attempts"][0]
    assert len(attempt["attempts"]) == 6 and attempt["attempts_omitted"] == 94
    older = project_clinical_history([message, *[HumanMessage(content=str(i)) for i in range(12)]])
    projected = json.loads(older[0].content)
    assert len(projected["attempts"]) == 6 and projected["attempts_omitted"] == 94


def test_partial_label_raw_read_is_not_offered_as_a_bindable_section():
    from langchain_core.messages import ToolMessage
    from core.clinical_sa_middleware import build_evidence_workset
    from core.evidence_policy import evidence_context, validate_context
    from core.evidence_receipts import ReceiptStore, bind_claim_receipts, fetch_evidence_receipt
    from skills.evidence_reliability.scripts.handoff import receipt_handle
    ctx = validate_context({
        "pharmacy_review_v1": True, "evidence_handoff_version": "1.0.0",
        "receipt_run_id": "partial-workset",
    })
    ctx["_receipt_store"] = ReceiptStore(ctx, "partial-workset/oncology-pharmacy-specialist")
    row = ctx["_receipt_store"].record("pharmacy_label_lookup", {"drug_name": "synthetic"}, json.dumps({
        "status": "partial", "retrieval_status": "partial_content",
        "safety_sections": {"warnings_precautions": "actual warning"},
    }))
    with evidence_context(ctx):
        raw = fetch_evidence_receipt(receipt_handle(row))
        section = fetch_evidence_receipt(receipt_handle(row) + ":section:warnings_precautions")
    raw_message = ToolMessage(content=raw, tool_call_id="raw", name="fetch_evidence_receipt")
    section_message = ToolMessage(content=section, tool_call_id="section", name="fetch_evidence_receipt")
    assert build_evidence_workset([raw_message])["sources"] == []
    assert len(build_evidence_workset([section_message])["sources"]) == 1
    raw_claim = {"claim": "warning", "evidence_handle": json.loads(raw)["evidence_handle"]}
    findings = bind_claim_receipts([raw_claim], ctx["_receipt_store"].rows(), ctx)
    assert findings[0]["reason"] == "parent_receipt_has_no_successful_evidence"
    section_claim = {"claim": "warning", "evidence_handle": json.loads(section)["evidence_handle"]}
    assert bind_claim_receipts([section_claim], ctx["_receipt_store"].rows(), ctx) == []


def test_workset_and_history_bound_nested_and_cross_receipt_attempts():
    from langchain_core.messages import HumanMessage, ToolMessage
    from core.clinical_sa_middleware import build_evidence_workset, project_clinical_history
    messages = [ToolMessage(content=json.dumps({
        "handoff_version": "1.0.0", "status": "error", "retrieval_status": "error",
        "receipt_handle": f"E-failed-{index}",
        "attempts": [{"source": "DailyMed", "request_ok": False, "error": "e" * 500}
                     for _ in range(100)],
    }), tool_call_id=f"failed-{index}", name="pharmacy_label_lookup") for index in range(100)]
    workset = build_evidence_workset(messages)
    assert len(workset["execution_attempts"]) == 8
    assert workset["execution_attempts_omitted"] == 92
    assert workset["execution_attempts"][-1]["receipt_handle"] == "E-failed-99"
    assert all(len(attempt["attempts"]) == 6 for attempt in workset["execution_attempts"])
    assert all(attempt["attempts_omitted"] == 94 for attempt in workset["execution_attempts"])
    assert len(json.dumps(workset)) < 60000
    older = project_clinical_history([messages[0], *[HumanMessage(content=str(i)) for i in range(12)]])
    projected = json.loads(older[0].content)
    assert len(projected["attempts"]) == 6 and projected["attempts_omitted"] == 94


def test_scoped_receipt_reader_runs_through_real_tool_node_with_duplicate_suppression():
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
    from pydantic import BaseModel
    from core.clinical_sa_middleware import create_clinical_agent
    from core.evidence_policy import evidence_context, validate_context
    from core.evidence_receipts import ReceiptStore
    from core.sa_configs import get_sa_config
    from core.schema_utils import make_tool_strategy
    from core.tool_dedup_guard import enter_dedup_session, exit_dedup_session
    from skills.evidence_reliability.scripts.handoff import receipt_handle

    class SyntheticResult(BaseModel):
        result: str

    class ReceiptModel(FakeMessagesListChatModel):
        def bind_tools(self, tools, **kwargs):
            return self

    ctx = validate_context({
        "pharmacy_review_v1": True, "evidence_handoff_version": "1.0.0",
        "receipt_run_id": "tool-node",
    })
    ctx["_receipt_store"] = ReceiptStore(ctx, "tool-node/primary-oncology-specialist")
    row = ctx["_receipt_store"].record("search_evidence", {"query": "synthetic"}, json.dumps({
        "status": "success", "hits": [{"text": "A" * 20000, "provenance": {"document_id": "synthetic"}}],
    }))
    handle = receipt_handle(row) + ":hit:1"
    with evidence_context(ctx):
        config = get_sa_config("primary-oncology-specialist", resolve_model=False)
    model = ReceiptModel(responses=[
        AIMessage(content="", tool_calls=[{
            "name": "fetch_evidence_receipt", "id": "read-first",
            "args": {"receipt_id": handle, "offset": 0, "max_chars": 1600}, "type": "tool_call",
        }]),
        AIMessage(content="", tool_calls=[{
            "name": "fetch_evidence_receipt", "id": "read-cache",
            "args": {"receipt_id": handle, "max_chars": 1600}, "type": "tool_call",
        }]),
        AIMessage(content="", tool_calls=[{
            "name": "fetch_evidence_receipt", "id": "read-overlap",
            "args": {"receipt_id": handle, "offset": 0, "max_chars": 3000}, "type": "tool_call",
        }]),
        AIMessage(content="", tool_calls=[{
            "name": "SyntheticResult", "id": "output-receipt",
            "args": {"result": "completed"}, "type": "tool_call",
        }]),
    ])
    agent = create_clinical_agent(
        model=model, name=config["name"], tools=config["tools"],
        system_prompt=config["system_prompt"], middleware=config["middleware"],
        response_format=make_tool_strategy(SyntheticResult),
    )
    with evidence_context(ctx):
        token = enter_dedup_session()
        try:
            result = agent.invoke({"messages": [HumanMessage(content="synthetic")]})
        finally:
            exit_dedup_session(token)
    first = next(m for m in result["messages"] if isinstance(m, ToolMessage) and m.tool_call_id == "read-first")
    duplicate = next(m for m in result["messages"] if isinstance(m, ToolMessage) and m.tool_call_id == "read-cache")
    overlap = next(m for m in result["messages"] if isinstance(m, ToolMessage) and m.tool_call_id == "read-overlap")
    first_body = json.loads(first.content)
    duplicate_body = json.loads(duplicate.content)
    assert duplicate_body["status"] == "duplicate_call_suppressed"
    assert duplicate_body["args"] == {
        "receipt_id": handle, "offset": 0, "max_chars": 1600, "section": "",
    }
    assert "text" not in duplicate_body
    assert json.loads(overlap.content)["reason"] == "non_contiguous_receipt_read"
    assert json.loads(overlap.content)["next_read"]["args"]["offset"] == 1600
    assert len([r for r in ctx["_receipt_store"].rows()
                if r["tool_name"] == "fetch_evidence_receipt"]) == 1
    assert result["structured_response"].result == "completed"


def _handoff_tool_config(monkeypatch, function):
    from langchain_core.tools import tool as lc_tool
    from core.evidence_policy import evidence_context, validate_context
    from core.evidence_receipts import ReceiptStore
    from core.sa_configs import SA_CONFIGS, get_sa_config
    from core.tool_dedup_guard import dedup

    agent = "primary-oncology-specialist"
    function.__doc__ = "Synthetic PubMed execution."
    monkeypatch.setitem(SA_CONFIGS, agent, {
        **SA_CONFIGS[agent], "tools": [lc_tool(dedup(function))],
    })
    context = validate_context({
        "pharmacy_review_v1": True, "evidence_handoff_version": "1.0.0",
        "receipt_run_id": "handoff-dedup",
    })
    context["_receipt_store"] = ReceiptStore(context, "handoff-dedup/" + agent)
    with evidence_context(context):
        config = get_sa_config(agent, resolve_model=False)
    return config, context


@pytest.mark.parametrize("payload", [
    {"status": "success", "hits": [{"text": "evidence", "provenance": {}}]},
    {"status": "no_hits", "hits": []},
])
def test_handoff_tool_dedup_is_outside_receipt_binding(monkeypatch, payload):
    from core.tool_dedup_guard import enter_dedup_session, exit_dedup_session

    calls = 0

    def pubmed_search_skill(queries: list[str], max_results_per_query: int = 5):
        nonlocal calls
        calls += 1
        return json.dumps(payload)

    config, context = _handoff_tool_config(monkeypatch, pubmed_search_skill)
    token = enter_dedup_session()
    try:
        first = config["tools"][0].func(queries=["brain metastases"])
        duplicate = config["tools"][0].func(queries=["brain metastases"])
    finally:
        exit_dedup_session(token)
    assert calls == 1
    assert json.loads(first)["status"] == payload["status"]
    duplicate_body = json.loads(duplicate)
    assert duplicate_body["status"] == "duplicate_call_suppressed"
    assert "hits" not in duplicate_body
    assert len(context["_receipt_store"].rows()) == 1


def test_handoff_tool_dedup_does_not_cache_execution_exception(monkeypatch):
    from core.tool_dedup_guard import enter_dedup_session, exit_dedup_session

    calls = 0

    def pubmed_search_skill(queries: list[str]):
        nonlocal calls
        calls += 1
        raise RuntimeError("synthetic transport failure")

    config, context = _handoff_tool_config(monkeypatch, pubmed_search_skill)
    token = enter_dedup_session()
    try:
        with pytest.raises(RuntimeError, match="synthetic transport failure"):
            config["tools"][0].func(queries=["brain metastases"])
        duplicate = json.loads(config["tools"][0].func(queries=["brain metastases"]))
    finally:
        exit_dedup_session(token)
    assert calls == 1
    assert duplicate["status"] == "duplicate_call_suppressed"
    assert len(context["_receipt_store"].rows()) == 1


def test_handoff_tool_seeded_checkpoint_call_stays_suppressed(monkeypatch):
    from core.tool_dedup_guard import (
        enter_dedup_session, exit_dedup_session, seed_dedup_history,
    )

    calls = 0

    def pubmed_search_skill(queries: list[str], max_results_per_query: int = 5):
        nonlocal calls
        calls += 1
        return json.dumps({"status": "success"})

    config, context = _handoff_tool_config(monkeypatch, pubmed_search_skill)
    token = enter_dedup_session()
    try:
        seeded = seed_dedup_history(
            [("pubmed_search_skill", {"queries": ["brain metastases"]})],
            {"pubmed_search_skill": config["tools"][0].func})
        duplicate = json.loads(config["tools"][0].func(
            queries=["brain metastases"], max_results_per_query=5))
    finally:
        exit_dedup_session(token)
    assert seeded == 1
    assert calls == 0
    assert duplicate["status"] == "duplicate_call_suppressed"
    assert context["_receipt_store"].rows() == []


def test_receipt_reader_replays_only_after_history_projection_and_allows_next_read():
    import asyncio
    from types import SimpleNamespace
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
    from core.clinical_sa_middleware import ClinicalHistoryProjectionMiddleware
    from core.evidence_policy import evidence_context
    from core.evidence_receipts import ReceiptStore, scoped_receipt_reader
    from core.tool_dedup_guard import dedup, enter_dedup_session, exit_dedup_session
    from skills.evidence_reliability.scripts.handoff import receipt_handle

    context = {
        "pharmacy_review_v1": True, "evidence_handoff_version": "1.0.0",
        "receipt_run_id": "dedup",
    }
    store = ReceiptStore(context, "dedup/primary-oncology-specialist")
    context["_receipt_store"] = store
    row = store.record("search_evidence", {"query": "synthetic"}, json.dumps({
        "status": "success", "hits": [{"text": "A" * 20000, "provenance": {}}],
    }))
    wrapped = dedup(scoped_receipt_reader)
    args = {"receipt_id": receipt_handle(row) + ":hit:1"}
    with evidence_context(context):
        token = enter_dedup_session()
        try:
            first = json.loads(wrapped(**args))
            duplicate = json.loads(wrapped(**args))
            original = [
                AIMessage(content="", tool_calls=[{
                    "name": "fetch_evidence_receipt", "id": "read-first",
                    "args": args, "type": "tool_call",
                }]),
                ToolMessage(
                    content=json.dumps(first), tool_call_id="read-first",
                    name="fetch_evidence_receipt"),
                AIMessage(content="", tool_calls=[{
                    "name": "fetch_evidence_receipt", "id": "read-duplicate",
                    "args": args, "type": "tool_call",
                }]),
                ToolMessage(
                    content=json.dumps(duplicate), tool_call_id="read-duplicate",
                    name="fetch_evidence_receipt"),
                *[HumanMessage(content=f"recent-{index}") for index in range(12)],
            ]
            request = SimpleNamespace(
                messages=original, system_message=None,
                tools=[SimpleNamespace(
                    name="fetch_evidence_receipt", func=wrapped)],
            )
            request.override = lambda **updates: SimpleNamespace(
                **{**request.__dict__, **updates})
            middleware = ClinicalHistoryProjectionMiddleware()
            projected = middleware.wrap_model_call(request, lambda value: value)
            assert "text" not in json.loads(projected.messages[1].content)
            recovered = json.loads(wrapped(**args))

            async def project_async():
                return await middleware.awrap_model_call(
                    request, lambda value: asyncio.sleep(0, result=value))

            awaitable = asyncio.run(project_async())
            assert "text" not in json.loads(awaitable.messages[1].content)
            recovered_async = json.loads(wrapped(**args))
            continuation = json.loads(wrapped(**first["next_read"]["args"]))
        finally:
            exit_dedup_session(token)
    assert first["status"] == "success"
    assert duplicate["status"] == "duplicate_call_suppressed"
    assert "text" not in duplicate
    assert recovered == first
    assert recovered_async == first
    assert continuation["status"] == "success"
    assert continuation["offset"] == 12000
    assert continuation["text"]
    assert len([r for r in store.rows() if r["tool_name"] == "fetch_evidence_receipt"]) == 2


@pytest.mark.parametrize("overrides", [
    {"status": "error", "retrieval_status": "error"},
    {"status": "partial", "retrieval_status": "partial_content"},
    {
        "status": "success", "original_retrieval_status": "partial_content",
        "source_kind": "raw_body",
    },
])
def test_failed_receipt_projection_never_reenables_body_replay(overrides):
    from types import SimpleNamespace
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
    from core.clinical_sa_middleware import ClinicalHistoryProjectionMiddleware
    from core.tool_dedup_guard import dedup, enter_dedup_session, exit_dedup_session

    payload = {
        "receipt_handle": "E-failed", "evidence_handle": "E-failed-read",
        "continuation_handle": "E-failed", "offset": 0,
        "text": "unusable source body " * 100, "next_read": None,
        **overrides,
    }

    def fetch_evidence_receipt(receipt_id, offset=0, max_chars=12000, section=""):
        return json.dumps(payload)

    wrapped = dedup(fetch_evidence_receipt)
    token = enter_dedup_session()
    try:
        first = json.loads(wrapped("E-failed"))
        history = [
            AIMessage(content="", tool_calls=[{
                "name": "fetch_evidence_receipt", "id": "failed-read",
                "args": {"receipt_id": "E-failed"},
            }]),
            ToolMessage(
                content=json.dumps(first), tool_call_id="failed-read",
                name="fetch_evidence_receipt"),
            *[HumanMessage(content=f"recent-{index}") for index in range(12)],
        ]
        request = SimpleNamespace(
            messages=history, system_message=None,
            tools=[SimpleNamespace(name="fetch_evidence_receipt", func=wrapped)])
        request.override = lambda **updates: SimpleNamespace(
            **{**request.__dict__, **updates})
        projected = ClinicalHistoryProjectionMiddleware().wrap_model_call(
            request, lambda value: value)
        assert "text" not in json.loads(projected.messages[1].content)
        duplicate = json.loads(wrapped("E-failed"))
    finally:
        exit_dedup_session(token)
    assert duplicate["status"] == "duplicate_call_suppressed"
    assert "text" not in duplicate
    assert "unusable source body" not in json.dumps(duplicate)


def test_concurrent_duplicate_waits_for_one_physical_result():
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context
    import threading
    from core.tool_dedup_guard import dedup, enter_dedup_session, exit_dedup_session

    started = threading.Event()
    release = threading.Event()
    calls = 0

    def read_source(receipt_id, offset=0):
        nonlocal calls
        calls += 1
        started.set()
        assert release.wait(timeout=5)
        return json.dumps({"receipt_id": receipt_id, "offset": offset})

    wrapped = dedup(read_source)
    token = enter_dedup_session()
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(copy_context().run, wrapped, "R")
            assert started.wait(timeout=5)
            duplicate = executor.submit(
                copy_context().run, wrapped, receipt_id="R", offset=0)
            release.set()
            assert json.loads(first.result(timeout=5))["receipt_id"] == "R"
            duplicate_body = json.loads(duplicate.result(timeout=5))
            assert duplicate_body["status"] == "duplicate_call_suppressed"
    finally:
        release.set()
        exit_dedup_session(token)
    assert calls == 1


def test_revision_seed_and_explicit_default_arguments_share_one_dedup_key():
    from core.tool_dedup_guard import dedup, enter_dedup_session, exit_dedup_session, seed_dedup_history

    def fetch_evidence_receipt(receipt_id, offset=0, max_chars=12000, section=""):
        raise AssertionError("The seeded call must be suppressed before physical execution")

    wrapped = dedup(fetch_evidence_receipt)
    token = enter_dedup_session()
    try:
        seeded = seed_dedup_history(
            [("fetch_evidence_receipt", {"receipt_id": "R"})],
            {"fetch_evidence_receipt": fetch_evidence_receipt},
        )
        duplicate = json.loads(wrapped(
            receipt_id="R", offset=0, max_chars=12000, section=""))
    finally:
        exit_dedup_session(token)
    assert seeded == 1
    assert duplicate["status"] == "duplicate_call_suppressed"
    assert duplicate["previous_call_count"] == 1


def test_revision_seed_reuses_only_actual_next_read_without_replaying_body():
    from types import SimpleNamespace
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
    from core.clinical_sa_middleware import ClinicalHistoryProjectionMiddleware
    from core.tool_dedup_guard import dedup, enter_dedup_session, exit_dedup_session, seed_dedup_history

    continuation = {
        "tool_name": "fetch_evidence_receipt",
        "args": {"receipt_id": "R:section:dosage", "offset": 12000, "max_chars": 12000},
    }

    def fetch_evidence_receipt(receipt_id, offset=0, max_chars=12000, section=""):
        raise AssertionError("The seeded call must be suppressed before physical execution")

    wrapped = dedup(fetch_evidence_receipt)
    token = enter_dedup_session()
    try:
        args = {"receipt_id": "R:section:dosage", "section": "dosage"}
        seeded = seed_dedup_history([
            ("fetch_evidence_receipt", args),
            ("fetch_evidence_receipt", args, json.dumps({
                "status": "success", "text": "private evidence body",
                "next_read": continuation,
            })),
        ], {"fetch_evidence_receipt": fetch_evidence_receipt})
        duplicate = json.loads(wrapped(
            receipt_id="R:section:dosage", section="dosage"))
        prior_body = json.dumps({
            "status": "success", "evidence_handle": "E-seeded", "offset": 0,
            "continuation_handle": "R:section:dosage",
            "text": "private evidence body " * 100, "next_read": continuation,
        })
        history = [
            AIMessage(content="", tool_calls=[{
                "name": "fetch_evidence_receipt", "id": "seeded-read", "args": args,
            }]),
            ToolMessage(
                content=prior_body, tool_call_id="seeded-read",
                name="fetch_evidence_receipt"),
            *[HumanMessage(content=f"recent-{index}") for index in range(12)],
        ]
        request = SimpleNamespace(
            messages=history, system_message=None,
            tools=[SimpleNamespace(name="fetch_evidence_receipt", func=wrapped)])
        request.override = lambda **updates: SimpleNamespace(
            **{**request.__dict__, **updates})
        projected = ClinicalHistoryProjectionMiddleware().wrap_model_call(
            request, lambda value: value)
        assert "text" not in json.loads(projected.messages[1].content)
        projected_duplicate = json.loads(wrapped(
            receipt_id="R:section:dosage", section="dosage"))
    finally:
        exit_dedup_session(token)
    assert seeded == 2
    for result in (duplicate, projected_duplicate):
        assert result["status"] == "duplicate_call_suppressed"
        assert result["next_read"] == continuation
        assert "copy next_read.args" in result["guidance"]
        assert "text" not in result
        assert "private evidence body" not in json.dumps(result)
    assert duplicate["previous_call_count"] == 2
    assert projected_duplicate["previous_call_count"] == 3


def test_duplicate_loop_guard_counts_only_consecutive_fully_duplicate_batches():
    from core.tool_dedup_guard import advance_duplicate_only_round

    seen = {}
    streak = 0

    def batch(*keys):
        nonlocal streak
        streak = advance_duplicate_only_round(list(keys), seen, streak)
        for key in keys:
            seen[key] = seen.get(key, 0) + 1
        return streak

    assert batch(("search", "A")) == 0
    assert batch(("search", "A"), ("fetch", "B")) == 0
    assert batch(("search", "A")) == 1
    assert batch(("fetch", "B")) == 2
    assert batch(("fetch", "C")) == 0
    assert batch() == 0
    assert batch(("search", "A")) == 1
    assert batch(("search", "A"), ("fetch", "B")) == 2
    assert advance_duplicate_only_round(
        [("fetch", "B")], seen, 2, recovery_keys={("fetch", "B")}) == 0
    assert advance_duplicate_only_round(
        [("search", "A")], seen, 2, recovery_keys={("fetch", "B")}) == 3
    assert advance_duplicate_only_round([], seen, 2, recovery_keys=seen) == 2
    assert batch(("search", "A")) == 3


def test_execution_guard_exposes_remaining_budget_before_abrupt_stop():
    import asyncio
    from langchain_core.messages import SystemMessage
    from core.clinical_sa_middleware import SpecialistExecutionGuardMiddleware

    def request():
        def override(**updates):
            return SimpleNamespace(messages=[], override=override, **updates)
        return SimpleNamespace(messages=[], system_message=SystemMessage(content="base"), override=override)

    early = SpecialistExecutionGuardMiddleware("SyntheticResult", max_model_calls=40)
    early_seen = []
    early.wrap_model_call(request(), lambda value: early_seen.append(value))
    assert "Execution budget" not in early_seen[0].system_message.content

    for method in ("wrap_model_call", "awrap_model_call"):
        guard = SpecialistExecutionGuardMiddleware(
            "SyntheticResult", max_model_calls=40, counter={"model_calls": 30})
        seen = []
        if method == "wrap_model_call":
            guard.wrap_model_call(request(), lambda value: seen.append(value))
        else:
            async def handler(value):
                seen.append(value)
            asyncio.run(guard.awrap_model_call(request(), handler))
        text = seen[0].system_message.content_blocks[-1]["text"]
        assert "model call 31/40" in text
        assert "9 calls remain" in text
        assert "Do not open new broad retrieval" in text
        assert "Submit SyntheticResult" in text
        assert guard.model_calls == 31


def test_execution_guard_async_uses_same_budget_and_output_rejection_boundary():
    import asyncio
    from langchain_core.messages import AIMessage, ToolMessage
    from core.clinical_sa_middleware import (
        SpecialistExecutionBudgetExceeded, SpecialistExecutionGuardMiddleware,
        SpecialistOutputRejected,
    )

    guard = SpecialistExecutionGuardMiddleware("SyntheticResult", max_model_calls=1)
    request = SimpleNamespace(messages=[])
    assert asyncio.run(guard.awrap_model_call(request, lambda value: asyncio.sleep(0, result="called"))) == "called"
    with pytest.raises(SpecialistExecutionBudgetExceeded):
        asyncio.run(guard.awrap_model_call(request, lambda value: asyncio.sleep(0)))

    rejected = SpecialistExecutionGuardMiddleware("SyntheticResult")
    request.messages = [
        AIMessage(content="", tool_calls=[{
            "name": "SyntheticResult", "id": "out-async", "args": {}, "type": "tool_call",
        }]),
        ToolMessage(content="Error: invalid SyntheticResult", tool_call_id="out-async", name="SyntheticResult"),
    ]
    with pytest.raises(SpecialistOutputRejected):
        asyncio.run(rejected.awrap_model_call(request, lambda value: asyncio.sleep(0)))
    assert rejected.model_calls == 0


def test_tail_first_workset_points_to_head_gap_instead_of_false_completion():
    from langchain_core.messages import ToolMessage
    from core.clinical_sa_middleware import build_evidence_workset
    message = ToolMessage(content=json.dumps({
        "status": "success", "continuation_handle": "E-source:section:warnings",
        "evidence_handle": "E-tail", "offset": 12000, "text": "T" * 5000,
        "next_read": None,
    }), tool_call_id="tail", name="fetch_evidence_receipt")
    source = build_evidence_workset([message])["sources"][0]
    assert source["next_read"]["args"] == {
        "receipt_id": "E-source:section:warnings", "offset": 0, "max_chars": 12000}


def test_compiled_async_agent_stops_after_first_rejected_output():
    import asyncio
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langchain_core.messages import AIMessage, HumanMessage
    from pydantic import BaseModel
    from core.clinical_sa_middleware import (
        SpecialistOutputRejected, create_clinical_agent,
    )
    from core.schema_utils import make_tool_strategy

    class SyntheticResult(BaseModel):
        result: str

    class AsyncModel(FakeMessagesListChatModel):
        ordinary_requests: int = 0

        def bind_tools(self, tools, **kwargs):
            return self

        def _generate(self, messages, *args, **kwargs):
            self.ordinary_requests += 1
            return super()._generate(messages, *args, **kwargs)

    model = AsyncModel(responses=[
        AIMessage(content="", tool_calls=[{
            "name": "SyntheticResult", "id": "async-rejected", "args": {},
            "type": "tool_call",
        }]),
        AIMessage(content="must not be requested"),
    ])
    agent = create_clinical_agent(
        model=model, name="primary-oncology-specialist", tools=[],
        response_format=make_tool_strategy(SyntheticResult),
    )
    with pytest.raises(SpecialistOutputRejected):
        asyncio.run(agent.ainvoke({"messages": [HumanMessage(content="synthetic")]}))
    assert model.ordinary_requests == 1
