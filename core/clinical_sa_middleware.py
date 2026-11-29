"""Scoped clinical tools and deterministic, replay-safe request projections."""
from copy import deepcopy
import json
import os

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import SystemMessage, ToolMessage


DEFAULT_CLINICAL_CONTEXT_TOKENS = 128000
CLINICAL_HISTORY_TAIL_MESSAGES = 12
CLINICAL_HISTORY_PREVIEW_CHARS = 500
CLINICAL_HISTORY_MAX_HITS = 4
EVIDENCE_WORKSET_MAX_SOURCES = 8
EVIDENCE_WORKSET_MAX_READS = 4
EVIDENCE_WORKSET_MAX_EXECUTION_ATTEMPTS = 8
EVIDENCE_WORKSET_MAX_NESTED_ATTEMPTS = 6
CLINICAL_HISTORY_MAX_NESTED_ATTEMPTS = 6
EVIDENCE_WORKSET_PREVIEW_CHARS = 240
DOWNSTREAM_SOURCE_PREVIEW_CHARS = 1200
RECEIPT_READ_CHARS = 12000
DEFAULT_SPECIALIST_MODEL_CALLS = 40

_NON_IMAGING_HIDDEN_TOOLS = frozenset({
    "write_todos", "task", "execute", "write_file", "edit_file",
    "glob", "grep", "ls",
})
_IMAGING_HIDDEN_TOOLS = frozenset({
    "write_todos", "task", "execute", "write_file", "edit_file",
})
_PROJECTION_KEYS = (
    "handoff_version", "receipt_handle", "evidence_receipt_id", "evidence_handle",
    "requested_handle", "resolved_source_handle", "parent_receipt_id", "source_selector",
    "continuation_handle", "continuation_offset", "next_read", "available_sections",
    "section_handles", "section_chars", "missing_sections", "allowed_sections",
    "invalid_sections", "status", "retrieval_status", "original_retrieval_status",
    "reason", "tool_name", "origin_tool_name", "origin_tool_args_json", "source_kind",
    "source_provenance", "corpus_id", "line_range", "identity", "interaction_found",
    "interaction_status", "retryable", "body_chars", "reused", "clinical_approval",
    "attempts", "attempts_omitted", "stop", "result_version", "pdf_page", "offset", "text_sha256", "source_is_excerpt",
)
_PROVENANCE_KEYS = (
    "document_id", "source_sha256", "source_version", "pdf_pages", "block_id",
    "extraction_version", "quality_status", "quality_flags", "corpus_id", "line_range",
    "published_at", "eligible_as_of_cutoff",
)
_EXECUTION_ATTEMPT_KEYS = (
    "handoff_version", "status", "retrieval_status", "original_retrieval_status", "reason",
    "tool_name", "origin_tool_name", "origin_tool_args_json", "tool_args_json", "identity",
    "receipt_handle", "evidence_receipt_id", "evidence_handle", "requested_handle",
    "resolved_source_handle", "parent_receipt_id", "continuation_handle", "retryable", "attempts",
    "attempts_omitted",
)
_FAILED_RETRIEVAL_STATUSES = {
    "error", "no_hits", "blocked_by_policy", "duplicate_call_suppressed", "metadata_only",
}


def _failed_result(data):
    return (data.get("status") in _FAILED_RETRIEVAL_STATUSES | {"partial"}
            or data.get("original_retrieval_status") in _FAILED_RETRIEVAL_STATUSES
            or (data.get("original_retrieval_status") == "partial_content"
                and data.get("source_kind") == "raw_body"))


def _bound_nested_attempts(projected, limit):
    if "attempts" not in projected:
        return
    from skills.evidence_reliability.scripts.handoff import bounded_attempts
    previous = projected.get("attempts_omitted", 0)
    if not isinstance(previous, int) or previous < 0:
        previous = 0
    projected["attempts"], omitted = bounded_attempts(projected["attempts"], limit)
    if previous or omitted:
        projected["attempts_omitted"] = previous + omitted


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
        return model
    return model


def _tool_name(tool):
    if isinstance(tool, dict):
        return tool.get("name")
    return getattr(tool, "name", None)


class SpecialistToolVisibilityMiddleware(AgentMiddleware):
    """Do not advertise generic harness capabilities to a clinical specialist."""

    def __init__(self, agent_name, exclude_tools=()):
        baseline = (_IMAGING_HIDDEN_TOOLS if agent_name == "imaging-specialist"
                    else _NON_IMAGING_HIDDEN_TOOLS)
        self.excluded = tuple(dict.fromkeys([*baseline, *exclude_tools]))

    def wrap_model_call(self, request, handler):
        visible = [tool for tool in request.tools if _tool_name(tool) not in self.excluded]
        return handler(request.override(tools=visible))

    async def awrap_model_call(self, request, handler):
        visible = [tool for tool in request.tools if _tool_name(tool) not in self.excluded]
        return await handler(request.override(tools=visible))

    def _deny_tool(self, request):
        name = request.tool_call["name"]
        if name not in self.excluded:
            return None
        return ToolMessage(
            content=json.dumps({
                "status": "blocked_by_policy",
                "reason": "tool_not_in_specialist_scope",
                "tool": name,
                "recovery": "Use only the disclosed specialist tools for the current clinical task.",
            }, ensure_ascii=False),
            tool_call_id=request.tool_call["id"],
            name=name,
        )

    def wrap_tool_call(self, request, handler):
        denial = self._deny_tool(request)
        return denial if denial is not None else handler(request)

    async def awrap_tool_call(self, request, handler):
        denial = self._deny_tool(request)
        return denial if denial is not None else await handler(request)


def _with_completion_boundary(request):
    instruction = (
        "Clinical SA completion boundary: the current task, recent results, and recoverable "
        "evidence handles are sufficient working memory. Do not restart retrieval or delegate "
        "a subagent merely to reconstruct the transcript. If the current supporting-context "
        "preview provides an exact /conversation_history/ path, read_file may recover more of "
        "that input; do not browse unrelated history. Re-read an exact receipt only when its "
        "evidence is needed. If required evidence is "
        "absent, disclose that limitation in the structured Output and submit it now. "
        "Do not claim unexecuted tools."
    )
    original = request.system_message
    content = [*original.content_blocks] if original is not None else []
    content.append({"type": "text", "text": instruction})
    return request.override(system_message=SystemMessage(content_blocks=content))


class ClinicalOutputBoundaryMiddleware(AgentMiddleware):
    """Keep history compaction from becoming an unbounded file-recovery task."""

    def wrap_model_call(self, request, handler):
        return handler(_with_completion_boundary(request))

    async def awrap_model_call(self, request, handler):
        return await handler(_with_completion_boundary(request))


class SpecialistExecutionControlFlow(RuntimeError):
    """Stop the clinical loop without treating control flow as a transport failure."""


class SpecialistExecutionBudgetExceeded(SpecialistExecutionControlFlow):
    pass


class SpecialistOutputRejected(SpecialistExecutionControlFlow):
    pass


class SpecialistExecutionGuardMiddleware(AgentMiddleware):
    """Count attempted clinical model calls and close a rejected Output immediately."""

    def __init__(self, output_schema_name=None, max_model_calls=DEFAULT_SPECIALIST_MODEL_CALLS,
                 counter=None):
        self.output_schema_name = output_schema_name
        self.max_model_calls = max_model_calls
        self.counter = counter if counter is not None else {"model_calls": 0}

    @property
    def model_calls(self):
        return self.counter["model_calls"]

    def _before_model_call(self, messages):
        if self.output_schema_name:
            from core.schema_repair import rejected_output_attempts
            attempts = rejected_output_attempts(messages, self.output_schema_name)
            latest = messages[-1] if messages else None
            latest_call_id = getattr(latest, "tool_call_id", None)
            if attempts and latest_call_id == attempts[-1]["tool_call_id"]:
                raise SpecialistOutputRejected(attempts[-1]["tool_error"])
        if self.model_calls >= self.max_model_calls:
            raise SpecialistExecutionBudgetExceeded(
                f"Clinical specialist reached {self.max_model_calls} model calls without an admitted Output")
        self.counter["model_calls"] += 1

    def _with_execution_budget(self, request):
        remaining = self.max_model_calls - self.model_calls
        if remaining >= 10 or not hasattr(request, "override"):
            return request
        original = getattr(request, "system_message", None)
        content = [*original.content_blocks] if original is not None else []
        content.append({"type": "text", "text": (
            f"Execution budget: model call {self.model_calls}/{self.max_model_calls}; "
            f"{remaining} calls remain after this request. Do not open new broad retrieval. "
            "Use already-read evidence and only exact receipt reads required for a cited claim. "
            f"Submit {self.output_schema_name or 'the structured Output'} as soon as clinically sufficient. "
            "If evidence is incomplete, disclose the limitation and submit instead of exhausting the budget."
        )})
        return request.override(system_message=SystemMessage(content_blocks=content))

    def wrap_model_call(self, request, handler):
        self._before_model_call(request.messages)
        return handler(self._with_execution_budget(request))

    async def awrap_model_call(self, request, handler):
        self._before_model_call(request.messages)
        return await handler(self._with_execution_budget(request))


def _downstream_read_request(citation):
    scope = citation.get("source_snapshot_scope") or {}
    selector = str(scope.get("selector", ""))
    if (scope.get("kind") == "complete_label_section" and scope.get("source_handle")
            and selector.startswith("section:")):
        return _read_call(
            scope["source_handle"], 0, RECEIPT_READ_CHARS, selector.split(":", 1)[1],
        )
    handle = citation.get("evidence_handle") or citation.get("evidence_receipt_id")
    args = citation.get("tool_args")
    if not isinstance(args, dict):
        try:
            args = json.loads(citation.get("tool_args_json") or "{}")
        except (TypeError, ValueError):
            args = {}
    if not isinstance(args, dict):
        args = {}
    is_read = (citation.get("tool_name") or citation.get("origin_tool_name")) == "fetch_evidence_receipt"
    section = args.get("section", "")
    if not section and str(args.get("selector", "")).startswith("section:"):
        section = args["selector"].split(":", 1)[1]
    return _read_call(
        handle,
        args.get("offset", 0) if is_read else 0,
        args.get("max_chars", RECEIPT_READ_CHARS) if is_read else RECEIPT_READ_CHARS,
        section if is_read else "",
    )


def project_stage1_output_for_downstream(output):
    """Keep clinical content while projecting replay payloads and recoverable source text."""
    def project(value):
        if isinstance(value, list):
            return [project(item) for item in value]
        if not isinstance(value, dict):
            return deepcopy(value)
        result = {}
        for key, item in value.items():
            if key in {"tool_args", "tool_args_json", "propagation_path", "physical_replay_status"}:
                continue
            if key == "source_provenance":
                result[key] = _project_provenance(item)
            elif (key == "source_core_summary" and isinstance(item, str)
                  and len(item) > DOWNSTREAM_SOURCE_PREVIEW_CHARS
                  and (value.get("evidence_handle") or value.get("evidence_receipt_id"))):
                result[key] = item[:DOWNSTREAM_SOURCE_PREVIEW_CHARS]
                result["source_core_summary_projection"] = {
                    "truncated": True,
                    "original_chars": len(item),
                    "read_required": True,
                    "read_request": _downstream_read_request(value),
                    "instruction": (
                        "Preview only. Execute read_request and follow next_read until "
                        "original_chars are recovered before relying on omitted source text."
                    ),
                }
            else:
                result[key] = project(item)
        return result
    return project(output)


def _read_call(handle, offset=0, max_chars=RECEIPT_READ_CHARS, section=""):
    try:
        offset = max(0, int(offset or 0))
    except (TypeError, ValueError):
        offset = 0
    try:
        max_chars = max(1, min(RECEIPT_READ_CHARS, int(max_chars or RECEIPT_READ_CHARS)))
    except (TypeError, ValueError):
        max_chars = RECEIPT_READ_CHARS
    args = {
        "receipt_id": handle,
        "offset": offset,
        "max_chars": max_chars,
    }
    if section:
        args["section"] = section
    return {"tool_name": "fetch_evidence_receipt", "args": args}


def _project_provenance(value):
    if not isinstance(value, dict):
        return deepcopy(value)
    return {key: deepcopy(value[key]) for key in _PROVENANCE_KEYS if key in value}


def _project_hit(hit):
    if not isinstance(hit, dict):
        return {"text_preview": str(hit)[:CLINICAL_HISTORY_PREVIEW_CHARS]}
    projected = {}
    for key in ("evidence_handle", "corpus_id", "line_range", "next_read"):
        if key in hit:
            projected[key] = deepcopy(hit[key])
    if "provenance" in hit:
        projected["provenance"] = _project_provenance(hit["provenance"])
    handle = hit.get("evidence_handle")
    text = hit.get("text")
    was_truncated = bool(hit.get("truncated"))
    if isinstance(text, str):
        if len(text) <= CLINICAL_HISTORY_PREVIEW_CHARS and not was_truncated:
            projected["text"] = text
            projected["truncated"] = False
            projected["read_required"] = bool(hit.get("read_required"))
        else:
            projected["text_preview"] = text[:CLINICAL_HISTORY_PREVIEW_CHARS]
            projected["truncated"] = True
            projected["read_required"] = True
            if handle:
                projected["next_read"] = _read_call(handle)
    else:
        projected["truncated"] = was_truncated
        projected["read_required"] = bool(hit.get("read_required"))
    if projected["read_required"] and handle and "next_read" not in projected:
        projected["next_read"] = _read_call(handle)
    if projected["read_required"]:
        projected["read_instruction"] = (
            "This is a preview, not the complete passage. Fetch the exact handle before citing it."
        )
    return projected


def _project_receipt_content(message):
    if not isinstance(message.content, str) or message.artifact is not None:
        return None
    try:
        data = json.loads(message.content)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict) or not any(
            data.get(key) for key in ("handoff_version", "receipt_handle", "evidence_handle")):
        return None
    projected = {key: deepcopy(data[key]) for key in _PROJECTION_KEYS if key in data}
    _bound_nested_attempts(projected, CLINICAL_HISTORY_MAX_NESTED_ATTEMPTS)
    original_chars = len(message.content)
    projected["history_projection"] = {
        "kind": "older_evidence_tool_result",
        "original_chars": original_chars,
        "recovery": "The full original remains in the checkpoint and receipt store; use next_read or an exact evidence handle.",
    }
    root_handle = data.get("receipt_handle") or data.get("resolved_source_handle")
    hits = data.get("hits")
    if isinstance(hits, list):
        projected["hits"] = [_project_hit(hit) for hit in hits[:CLINICAL_HISTORY_MAX_HITS]]
        projected["hits_total"] = len(hits)
        projected["hits_omitted"] = max(0, len(hits) - CLINICAL_HISTORY_MAX_HITS)
        projected["truncated"] = bool(data.get("truncated") or projected["hits_omitted"])
        if projected["hits_omitted"] and root_handle:
            projected["next_read"] = _read_call(root_handle)
    text = data.get("text")
    if isinstance(text, str):
        projected.pop("text", None)
        if _failed_result(data):
            pass
        elif len(text) <= CLINICAL_HISTORY_PREVIEW_CHARS and not data.get("truncated"):
            projected["text"] = text
        else:
            projected["text_preview"] = text[:CLINICAL_HISTORY_PREVIEW_CHARS]
            projected["text_preview_truncated"] = True
            projected["read_instruction"] = (
                "The old read is previewed here. Re-read the exact source window before relying on omitted text."
            )
            source_handle = (data.get("continuation_handle") or data.get("resolved_source_handle")
                             or data.get("receipt_handle"))
            if source_handle and "next_read" not in projected:
                projected["next_read"] = _read_call(source_handle, data.get("offset", 0))
    omitted = projected.get("hits_omitted", 0)
    projected["read_required"] = bool(data.get("read_required") or omitted)
    projected["truncated"] = bool(
        data.get("truncated") or omitted or projected.get("text_preview_truncated"))
    projected["clinical_approval"] = False
    return json.dumps(projected, ensure_ascii=False, separators=(",", ":"))


def _framework_file_read_calls(messages):
    calls = {}
    for message in messages:
        for call in getattr(message, "tool_calls", None) or []:
            if call.get("name") != "read_file" or not call.get("id"):
                continue
            args = call.get("args") or {}
            if not isinstance(args, dict):
                continue
            path = args.get("file_path")
            if (isinstance(path, str)
                    and path.startswith(("/conversation_history/", "/large_tool_results/"))):
                calls[call["id"]] = {
                    key: deepcopy(args[key]) for key in ("file_path", "offset", "limit")
                    if key in args
                }
    return calls


def _project_framework_file_read(message, call):
    if (not isinstance(message.content, str) or message.artifact is not None
            or len(message.content) <= CLINICAL_HISTORY_PREVIEW_CHARS):
        return None
    projected = {
        "history_projection": {
            "kind": "older_framework_file_read",
            "original_chars": len(message.content),
            "read_arguments": call,
        },
        "text_preview": message.content[:CLINICAL_HISTORY_PREVIEW_CHARS],
        "text_preview_truncated": True,
        "read_instruction": (
            "Only the latest framework file-read batch is retained in full. Use the current "
            "task-scoped inputs and executed evidence handles; do not reconstruct the "
            "transcript with overlapping bulk reads. The original message remains in the checkpoint."
        ),
    }
    return json.dumps(projected, ensure_ascii=False, separators=(",", ":"))


def project_clinical_history(messages, keep_recent=CLINICAL_HISTORY_TAIL_MESSAGES):
    """Project only the model request; never mutate checkpoint messages or receipts."""
    messages = list(messages)
    file_read_calls = _framework_file_read_calls(messages)
    file_read_result_ids = {
        message.tool_call_id for message in messages
        if isinstance(message, ToolMessage) and message.tool_call_id in file_read_calls
    }
    latest_file_read_call_ids = set()
    for message in reversed(messages):
        batch = {
            call["id"] for call in (getattr(message, "tool_calls", None) or [])
            if call.get("id") in file_read_result_ids
        }
        if batch:
            latest_file_read_call_ids = batch
            break
    output_call_ids = {
        call.get("id")
        for message in messages
        for call in (getattr(message, "tool_calls", None) or [])
        if "Output" in str(call.get("name", ""))
    }
    retained_start = max(0, len(messages) - keep_recent)
    projected = []
    for index, message in enumerate(messages):
        content = None
        if (index < retained_start and isinstance(message, ToolMessage)
                and message.tool_call_id not in output_call_ids
                and "Output" not in str(message.name or "")):
            content = _project_receipt_content(message)
        if (content is None and isinstance(message, ToolMessage)
                and message.tool_call_id in file_read_calls
                and message.tool_call_id not in latest_file_read_call_ids):
            content = _project_framework_file_read(
                message, file_read_calls[message.tool_call_id])
        if content is None:
            projected.append(message)
        else:
            projected.append(message.model_copy(update={"content": content}))
    return projected


def build_evidence_workset(messages, max_sources=EVIDENCE_WORKSET_MAX_SOURCES):
    """Project all executed sources and failed handoffs without replaying evidence bodies."""
    sources = {}
    execution_attempts = []
    seen_read_handles = set()
    seen_attempts = set()
    for message in messages:
        if not isinstance(message, ToolMessage) or not isinstance(message.content, str):
            continue
        try:
            data = json.loads(message.content)
        except (TypeError, ValueError):
            continue
        if not isinstance(data, dict) or not any(
                data.get(key) for key in ("handoff_version", "receipt_handle", "evidence_handle")):
            continue
        successful_read = (
            data.get("status") == "success" and not _failed_result(data)
            and data.get("evidence_handle") and isinstance(data.get("text"), str)
            and data.get("offset") is not None
        )
        if not successful_read:
            attempt = {
                key: deepcopy(data[key]) for key in _EXECUTION_ATTEMPT_KEYS if key in data
            }
            _bound_nested_attempts(attempt, EVIDENCE_WORKSET_MAX_NESTED_ATTEMPTS)
            attempt_key = json.dumps(attempt, sort_keys=True, ensure_ascii=False, default=str)
            if attempt_key not in seen_attempts:
                seen_attempts.add(attempt_key)
                execution_attempts.append(attempt)
            continue
        if data["evidence_handle"] in seen_read_handles:
            continue
        seen_read_handles.add(data["evidence_handle"])
        handle = (data.get("continuation_handle") or data.get("resolved_source_handle")
                  or data.get("parent_receipt_id"))
        if not handle:
            continue
        source = sources.setdefault(handle, {"source_handle": handle, "reads": [], "text_preview": ""})
        offset = int(data["offset"])
        source["reads"].append({
            "evidence_handle": data["evidence_handle"], "offset": offset,
            "chars": len(data["text"]), "next_read": deepcopy(data.get("next_read")),
        })
        if not source["text_preview"]:
            source["text_preview"] = data["text"][:EVIDENCE_WORKSET_PREVIEW_CHARS]
    projected = []
    for source in sources.values():
        reads = source["reads"]
        ranges = sorted((read["offset"], read["offset"] + read["chars"]) for read in reads)
        covered = []
        for start, end in ranges:
            if covered and start <= covered[-1][1]:
                covered[-1][1] = max(covered[-1][1], end)
            else:
                covered.append([start, end])
        from core.evidence_receipts import evidence_continuation_plan
        intervals = [{
            "offset": read["offset"], "end": read["offset"] + read["chars"],
            "continuation_offset": ((read.get("next_read") or {}).get("args") or {}).get("offset"),
            "next_read": deepcopy(read.get("next_read")),
        } for read in reads]
        plan = evidence_continuation_plan(intervals, source["source_handle"])
        projected.append({
            "source_handle": source["source_handle"], "covered_ranges": covered,
            "reads": reads[-EVIDENCE_WORKSET_MAX_READS:],
            "reads_omitted": max(0, len(reads) - EVIDENCE_WORKSET_MAX_READS),
            "next_read": deepcopy(plan["next_read"]),
            "text_preview": source["text_preview"],
        })
    execution_attempts_omitted = max(
        0, len(execution_attempts) - EVIDENCE_WORKSET_MAX_EXECUTION_ATTEMPTS)
    if execution_attempts_omitted:
        execution_attempts = execution_attempts[-EVIDENCE_WORKSET_MAX_EXECUTION_ATTEMPTS:]
    return {
        "kind": "executed_evidence_workset", "sources": projected,
        "sources_omitted": 0, "execution_attempts": execution_attempts,
        "execution_attempts_omitted": execution_attempts_omitted,
        "instruction": (
            "These windows and execution attempts actually occurred. Cite successful evidence_handle "
            "values directly; do not reread a window merely to reconstruct a citation. For new text, "
            "use only next_read. Do not report a blocked or failed execution attempt as not_attempted."
        ),
    }


def _with_evidence_workset(request, messages):
    workset = build_evidence_workset(request.messages)
    if not workset["sources"] and not workset["execution_attempts"]:
        return request.override(messages=messages)
    original = request.system_message
    content = [*original.content_blocks] if original is not None else []
    content.append({"type": "text", "text": json.dumps(workset, ensure_ascii=False)})
    return request.override(messages=messages, system_message=SystemMessage(content_blocks=content))


class ClinicalHistoryProjectionMiddleware(AgentMiddleware):
    """Bound repeated replay of old evidence without a model-generated summary."""

    def _project_request(self, request):
        from core.tool_dedup_guard import sync_receipt_replay_visibility

        messages = project_clinical_history(request.messages)
        tool_functions = {
            _tool_name(tool): getattr(tool, "func", tool)
            for tool in getattr(request, "tools", []) if _tool_name(tool)
        }
        sync_receipt_replay_visibility(
            request.messages, messages, tool_functions, is_failed_result=_failed_result)
        return _with_evidence_workset(request, messages)

    def wrap_model_call(self, request, handler):
        return handler(self._project_request(request))

    async def awrap_model_call(self, request, handler):
        return await handler(self._project_request(request))


def _clinical_filesystem_middleware(backend, agent_name):
    from deepagents.middleware import FilesystemMiddleware

    imaging = agent_name == "imaging-specialist"
    prompt = (
        "Use read_file, ls, glob and grep only for patient imaging/PDF inputs and disclosed "
        "skill instructions in the configured read-only backend. Do not write files or execute shell."
        if imaging else
        "Use read_file only for an exact run-local /large_tool_results/ path returned by a tool "
        "or an exact /conversation_history/ path in the current supporting-context preview. "
        "Do not use filesystem tools for guidelines, unrelated patient facts or transcript reconstruction."
    )
    middleware = FilesystemMiddleware(backend=backend, system_prompt=prompt)
    allowed = {"read_file", "ls", "glob", "grep"} if imaging else {"read_file"}
    middleware.tools = [tool for tool in middleware.tools if _tool_name(tool) in allowed]
    return middleware


def clinical_middleware_stack(model, backend, extra, agent_name=None):
    """Project deterministic history before the sole summarization middleware."""
    if not agent_name:
        return [ClinicalOutputBoundaryMiddleware(), *(extra or [])]
    from deepagents.backends import StateBackend
    from deepagents.middleware.patch_tool_calls import PatchToolCallsMiddleware
    from deepagents.middleware.summarization import create_summarization_middleware

    backend = backend or StateBackend()
    extra = list(extra or [])
    visibilities = [item for item in extra if isinstance(item, SpecialistToolVisibilityMiddleware)]
    excluded = [tool for item in visibilities for tool in item.excluded]
    visibility = SpecialistToolVisibilityMiddleware(agent_name, exclude_tools=excluded)
    extra = [item for item in extra if not isinstance(item, SpecialistToolVisibilityMiddleware)]
    return [
        _clinical_filesystem_middleware(backend, agent_name),
        ClinicalHistoryProjectionMiddleware(),
        create_summarization_middleware(model, backend),
        PatchToolCallsMiddleware(),
        ClinicalOutputBoundaryMiddleware(),
        visibility,
        *extra,
    ]


def create_clinical_agent(
    model=None,
    tools=None,
    *,
    system_prompt=None,
    middleware=(),
    backend=None,
    skills=None,
    response_format=None,
    context_schema=None,
    checkpointer=None,
    store=None,
    debug=False,
    name=None,
    cache=None,
    subagents=None,
    memory=None,
    permissions=None,
    interrupt_on=None,
):
    from langchain.agents import create_agent
    from deepagents.backends import StateBackend

    if subagents or memory or permissions or interrupt_on:
        raise ValueError("Clinical specialists do not support generic subagents, memory, permissions or interrupts")
    configure_clinical_model_profile(model)
    backend = backend or StateBackend()
    stack = list(middleware or [])
    if not any(isinstance(item, ClinicalHistoryProjectionMiddleware) for item in stack):
        stack = clinical_middleware_stack(model, backend, stack, agent_name=name)
    if name and not any(isinstance(item, SpecialistExecutionGuardMiddleware) for item in stack):
        schema = getattr(response_format, "schema", None)
        stack.insert(0, SpecialistExecutionGuardMiddleware(
            getattr(schema, "__name__", None)))
    if name == "imaging-specialist" and skills:
        from deepagents.middleware.skills import SkillsMiddleware
        stack.insert(0, SkillsMiddleware(backend=backend, sources=skills))
    agent = create_agent(
        model=model,
        tools=tools,
        system_prompt=system_prompt,
        middleware=stack,
        response_format=response_format,
        context_schema=context_schema,
        checkpointer=checkpointer,
        store=store,
        debug=debug,
        name=name,
        cache=cache,
    )
    return agent.with_config({
        "recursion_limit": 9999,
        "metadata": {"agent_name": name, "ls_integration": "clinical-scoped-agent"},
    })
