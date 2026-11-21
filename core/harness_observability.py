"""Bounded numeric harness telemetry; never persist clinical prompt content."""
from __future__ import annotations

from functools import wraps
from contextlib import contextmanager
import time
import contextvars

_OBSERVATION_WRITER = contextvars.ContextVar("tiantan_observation_writer", default=None)
_PROVIDER_OBSERVATION = contextvars.ContextVar("tiantan_provider_observation", default=None)


def request_observation_enabled():
    return _OBSERVATION_WRITER.get() is not None


def provider_observation_checkpoint():
    scope = _PROVIDER_OBSERVATION.get()
    if scope is None:
        return 0, 0, None
    return scope["activity"], scope["terminal"], scope["request_id"]


@contextmanager
def provider_observation_scope():
    parent = _PROVIDER_OBSERVATION.get()
    scope = {"activity": 0, "terminal": 0, "request_id": None}
    token = _PROVIDER_OBSERVATION.set(scope)
    try:
        yield
    finally:
        _PROVIDER_OBSERVATION.reset(token)
        if parent is not None:
            parent["activity"] += scope["activity"]
            parent["terminal"] += scope["terminal"]
            if scope["request_id"]:
                parent["request_id"] = scope["request_id"]


def _mutable_provider_observation():
    scope = _PROVIDER_OBSERVATION.get()
    if scope is None:
        scope = {"activity": 0, "terminal": 0, "request_id": None}
        _PROVIDER_OBSERVATION.set(scope)
    return scope


def note_provider_activity_observation(request_id):
    scope = _mutable_provider_observation()
    scope["activity"] += 1
    scope["request_id"] = str(request_id)


def note_provider_terminal_observation():
    _mutable_provider_observation()["terminal"] += 1


MAX_RECORDED_LLM_REQUESTS = 256


def initial_observability():
    return {"node_executions": {}, "llm_request_count": 0, "llm_requests": []}


def merge_observability(left=None, right=None, *additional):
    """Merge per-node counters and append bounded request metadata."""
    result = initial_observability()
    for values in (left, right, *additional):
        if not isinstance(values, dict):
            continue
        for name, row in (values.get("node_executions") or {}).items():
            if not isinstance(row, dict):
                continue
            prior = result["node_executions"].get(name, {
                "execution_count": 0, "total_duration_ms": 0,
            })
            result["node_executions"][name] = {
                **prior, **row,
                "execution_count": prior.get("execution_count", 0) + row.get("execution_count", 0),
                "total_duration_ms": prior.get("total_duration_ms", 0) + row.get("total_duration_ms", 0),
            }
        result["llm_request_count"] += values.get("llm_request_count", 0) \
            if isinstance(values.get("llm_request_count"), int) else 0
        for row in values.get("llm_requests") or []:
            if not isinstance(row, dict):
                continue
            request_id = row.get("request_id")
            if not request_id or row.get("status") == "started":
                result["llm_requests"].append(row)
                continue
            existing = next((prior for prior in reversed(result["llm_requests"])
                             if prior.get("request_id") == request_id), None)
            if existing is None:
                result["llm_requests"].append(row)
            else:
                existing.update(row)
    result["llm_requests"] = result["llm_requests"][-MAX_RECORDED_LLM_REQUESTS:]
    return result


def llm_observation_writer():
    """Access the writer via the installed module, not a stale function import."""
    import langgraph.config as graph_config
    return _OBSERVATION_WRITER.get() or graph_config.get_stream_writer()


def observed_graph_node(name, node):
    """Add node execution counts without changing the node's return contract."""
    @wraps(node)
    def observed(state, *args, **kwargs):
        # Scope a stream writer through LangGraph's own context variable. This
        # is concurrency-local, unlike replacing a module/global counter.
        # The caller's graph runtime owns the stream writer; no module-level
        # counter or copy of callback/checkpointer locks is needed here.
        from langgraph import config as graph_config
        runtime_config = graph_config.get_config()
        events = []
        prior_writer = llm_observation_writer()
        def capture(value):
            if isinstance(value, dict) and set(value) == {"harness_observability"}:
                # Numeric telemetry must stay serializable. Never substitute
                # raw clinical payloads for an unserializable request record.
                import json
                json.dumps(value, ensure_ascii=False)
                events.append(value)
            else:
                prior_writer(value)
        # Shallow-copy only configuration containers. Callback managers and
        # checkpointers contain locks and must retain identity, not be pickled.
        child_config = {**runtime_config,
                        graph_config.CONF: dict(runtime_config[graph_config.CONF])}
        from dataclasses import replace
        child_config[graph_config.CONF][graph_config.CONFIG_KEY_RUNTIME] = replace(
            child_config[graph_config.CONF][graph_config.CONFIG_KEY_RUNTIME],
            stream_writer=capture)
        token = graph_config.var_child_runnable_config.set(child_config)
        writer_token = _OBSERVATION_WRITER.set(capture)
        started = time.perf_counter()
        try:
            result = node(state, *args, **kwargs)
        finally:
            elapsed_ms = round((time.perf_counter() - started) * 1000, 3)
            _OBSERVATION_WRITER.reset(writer_token)
            graph_config.var_child_runnable_config.reset(token)
            previous = merge_observability(*(event["harness_observability"]
                                            for event in events))
            merged = merge_observability(previous, {
                "node_executions": {name: {"execution_count": 1,
                                           "total_duration_ms": elapsed_ms}},
            })
            # ``last_duration_ms`` is latest per node, not a sum of last samples.
            merged["node_executions"][name]["last_duration_ms"] = elapsed_ms
            # Child/local states may not declare the global MDT telemetry channel.
            # Emit the same numeric delta as a custom event too, without adding
            # prompt/report text or relying on a mutable process-wide sink.
            try:
                from langgraph.config import get_stream_writer
                get_stream_writer()({"harness_observability": merged})
            except Exception:
                pass
        if not isinstance(result, dict):
            result = {}
        return {**result, "harness_observability": merged}
    # LangGraph preserves the function name as its default retry policy cache
    # key; the runtime metrics key above is the actual graph node name.
    observed.__name__ = name + "_observed"
    return observed


def _text_size(value):
    """Count only text blocks, not image bytes, tool outputs or binary payloads."""
    if isinstance(value, str):
        return len(value)
    if isinstance(value, list):
        return sum(_text_size(row) for row in value)
    if isinstance(value, dict):
        return _text_size(value.get("text", "")) if isinstance(value.get("text"), str) else 0
    return 0


def request_text_chars(payload):
    if isinstance(payload, (list, tuple)):
        return sum(request_text_chars(row) for row in payload)
    if hasattr(payload, "content"):
        return _text_size(payload.content)
    if isinstance(payload, dict):
        if "messages" in payload:
            return request_text_chars(payload["messages"])
        return _text_size(payload.get("content", ""))
    return 0


def response_token_usage(response):
    metadata = getattr(response, "response_metadata", None) or {}
    usage = metadata.get("token_usage") or metadata.get("usage") or {}
    if not usage:
        generations = getattr(response, "generations", None) or []
        for generation in reversed(generations):
            message = getattr(generation, "message", None)
            metadata = getattr(message, "response_metadata", None) or {}
            usage = metadata.get("token_usage") or metadata.get("usage") or {}
            if usage:
                break
    if not usage:
        llm_output = getattr(response, "llm_output", None) or {}
        usage = llm_output.get("token_usage") or llm_output.get("usage") or {}
    if not isinstance(usage, dict):
        return {}
    allowed = {"prompt_tokens", "completion_tokens", "total_tokens",
               "input_tokens", "output_tokens", "input_token_count",
               "output_token_count", "total_token_count"}
    return {key: value for key, value in usage.items()
            if key in allowed and isinstance(value, int) and not isinstance(value, bool)}
