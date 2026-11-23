import os
import sys
import math
import hashlib
import socket
# 引入 LangChain 的封装，因为 DeepAgents 需要 LangChain 对象，而不是纯 OpenAI client
from langchain_openai import ChatOpenAI, AzureChatOpenAI
from openai import OpenAI, AzureOpenAI # 保留原生 Client 给 VLM 用

# 动态加载根目录 config
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
import config
import httpx

import asyncio
import contextvars
import threading
import time
from functools import lru_cache
from langchain_core.callbacks import BaseCallbackHandler

_async_transport_loop = contextvars.ContextVar("mdt_async_transport_loop", default=None)
_transport_run_id = contextvars.ContextVar("mdt_transport_run_id", default=None)

class LLMStallTimeout(TimeoutError):
    """A bounded provider-request watchdog expired before any transport activity."""


def retryable_transport_error(exc):
    """Typed transport classification; clinical text cannot mint a retry."""
    from openai import APIConnectionError, APITimeoutError, RateLimitError, InternalServerError
    return isinstance(exc, (LLMStallTimeout, APIConnectionError, APITimeoutError,
                            RateLimitError, InternalServerError, httpx.TransportError))


def stalled_transport_error(exc):
    from openai import APIConnectionError, APITimeoutError
    return isinstance(exc, (LLMStallTimeout, APIConnectionError,
                            APITimeoutError, httpx.TransportError))


class LLMTransportRetryBudget:
    """Per-call retry receipt; provider retries cannot duplicate a repair loop."""
    def __init__(self, *, large_request=False, max_retries=1):
        self.large_request = large_request
        self.max_retries = 0 if large_request else max_retries
        self.attempts = 0

    def allow(self, exc):
        if self.attempts >= self.max_retries or not retryable_transport_error(exc):
            return False
        self.attempts += 1
        return True


def _is_retryable_transport_error(exc):
    """The SDK already retries network/429/5xx; only watchdog stalls need us."""
    return isinstance(exc, LLMStallTimeout)


class _RequestRecoveryMixin:
    """Serialize each model's public requests and bound stalled calls."""

    def model_post_init(self, context, /):
        super().model_post_init(context)
        object.__setattr__(self, "_request_lock", threading.RLock())
        object.__setattr__(self, "_async_request_lock", asyncio.Lock())

    def generate(self, *args, **kwargs):
        with self._request_lock:
            return super().generate(*args, **kwargs)

    def stream(self, *args, **kwargs):
        with self._request_lock:
            yield from super().stream(*args, **kwargs)

    async def agenerate(self, *args, **kwargs):
        token = _async_transport_loop.set(asyncio.get_running_loop())
        try:
            async with self._async_request_lock:
                return await super().agenerate(*args, **kwargs)
        finally:
            _async_transport_loop.reset(token)

    async def astream(self, *args, **kwargs):
        token = _async_transport_loop.set(asyncio.get_running_loop())
        try:
            async with self._async_request_lock:
                inner = super().astream(*args, **kwargs)
                try:
                    async for chunk in inner:
                        yield chunk
                finally:
                    await inner.aclose()
        finally:
            _async_transport_loop.reset(token)

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        # A stalled socket can bypass the SDK's usual retry exception classes.
        # Only that case gets an extra bounded retry. Preserve the SDK's native
        # network/status retries and all non-transport exception behavior.
        with self._request_lock:
            request_chars = sum(len(str(getattr(message, "content", "") or ""))
                                for message in messages)
            large_request = request_chars > 60000
            budget = LLMTransportRetryBudget(
                large_request=large_request, max_retries=self.max_retries or 0)
            while True:
                try:
                    return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)
                except Exception as exc:
                    if not budget.allow(exc):
                        raise
                    attempt = budget.attempts
                    attempts = budget.max_retries
                    # BaseChatModel.generate owns the sole terminal error callback.
                    # Calling it here too would finish the watchdog before its typed
                    # timeout reaches that outer boundary and would double notifications.
                    if attempt >= attempts or not _is_retryable_transport_error(exc):
                        raise
                    delay = 2 ** attempt
                    print(
                        f"  ⏳ provider transport {type(exc).__name__}; "
                        f"retry {attempt + 1}/{attempts} after {delay:g}s.", flush=True)
                    time.sleep(delay)

        raise AssertionError("bounded provider retry exhausted without a result")

    def _stream(self, messages, stop=None, run_manager=None, **kwargs):
        # The lock stays held until the stream is consumed. A queued request must
        # never mistake another request's healthy connection for its own stall.
        with self._request_lock:
            yield from super()._stream(
                messages, stop=stop, run_manager=run_manager, **kwargs)


class BoyueChatOpenAI(_RequestRecoveryMixin, ChatOpenAI):
    """Boyue supports function tools, not OpenAI json_schema response_format.

    DeepAgents uses function tools directly. This class makes the independent
    ``with_structured_output`` calls use the same compatible transport instead
    of sending the provider's unsupported response_format payload.
    """

    def with_structured_output(self, schema=None, *, method="function_calling", **kwargs):
        if method != "function_calling":
            raise ValueError("Boyue structured output supports function_calling only")
        return super().with_structured_output(schema, method=method, **kwargs)


class AzureRequestRecoveryChatOpenAI(_RequestRecoveryMixin, AzureChatOpenAI):
    """Apply request bounds to the Azure specialist transport."""


class OpenAIRequestRecoveryChatOpenAI(_RequestRecoveryMixin, ChatOpenAI):
    """Apply request bounds to a non-Azure OpenAI-compatible specialist."""


def _shutdown_connection_socket(connection):
    inner = getattr(connection, "_connection", None)
    stream = getattr(inner, "_network_stream", None)
    sock = getattr(stream, "_sock", None)
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


async def _close_async_connection(connection, pool=None):
    _shutdown_connection_socket(connection)
    await connection.aclose()
    if pool is not None:
        await _reassign_pending_async_requests(pool)


def _reassign_pending_requests(pool):
    assign = getattr(pool, "_assign_requests_to_connections", None)
    lock = getattr(pool, "_optional_thread_lock", None)
    close = getattr(pool, "_close_connections", None)
    if assign is None or lock is None or close is None:
        return
    if any(not hasattr(connection, "is_closed")
           for connection in getattr(pool, "_connections", [])):
        return
    with lock:
        closing = assign()
    close(closing)


async def _reassign_pending_async_requests(pool):
    assign = getattr(pool, "_assign_requests_to_connections", None)
    lock = getattr(pool, "_optional_thread_lock", None)
    close = getattr(pool, "_close_connections", None)
    if assign is None or lock is None or close is None:
        return
    with lock:
        closing = assign()
    await close(closing)


class _RequestStallWatchdog:
    """Stop one inactive HTTP/1.1 request without waiting for its pool lock."""
    def __init__(self, idle_seconds: float, close_transport):
        self._idle_seconds = idle_seconds
        self._close_transport = close_transport
        self._activity = threading.Condition()
        self._finished = False
        # CLOCK_MONOTONIC pauses while macOS is asleep; the wall clock can be
        # adjusted. The larger elapsed value covers both sleep and clock rollback.
        self._last_activity = time.time()
        self._last_monotonic_activity = time.monotonic()
        self._agent = "unknown"
        self._thread = threading.Thread(
            target=self._watch, name="mdt-llm-request-watchdog", daemon=True)
        self._thread.start()

    def _note_activity(self):
        self._last_activity = time.time()
        self._last_monotonic_activity = time.monotonic()

    def start(self, agent: str):
        with self._activity:
            self._agent = agent
            self._note_activity()
            self._activity.notify_all()
        print(f"  ⏱ [{agent}] provider request started.", flush=True)

    def active(self):
        with self._activity:
            self._note_activity()
            self._activity.notify_all()

    def cancel(self):
        with self._activity:
            self._finished = True
            self._activity.notify_all()

    def finish(self):
        self.cancel()
        self._thread.join(timeout=5)

    def _watch(self):
        with self._activity:
            while True:
                if self._finished:
                    return
                elapsed = max(
                    0.0,
                    time.time() - self._last_activity,
                    time.monotonic() - self._last_monotonic_activity,
                )
                remaining = self._idle_seconds - elapsed
                if remaining > 0:
                    self._activity.wait(timeout=remaining)
                    continue
                try:
                    self._close_transport()
                except Exception as exc:
                    print(
                        f"  ⚠️ [{self._agent}] watchdog could not close the transport: "
                        f"{type(exc).__name__}", flush=True)
                self._note_activity()


class LLMRequestWatchdogCallback(BaseCallbackHandler):
    """Install one watchdog on the model, not on global mutable agent state.

    A request is inactive when neither response chunks, retries, nor terminal
    callbacks arrive for ``idle_seconds``. Response progress resets the timer;
    a silent non-streaming connection therefore cannot wait for hours.
    """

    def __init__(self, model, idle_seconds: float):
        self._model = model
        self._idle_seconds = idle_seconds
        self._watchdogs = {}
        self._closed_run_ids = set()
        self._agents = {}
        self._closing_run_ids = set()
        self._terminal_run_ids = set()
        self._run_loops = {}
        self._observations = {}
        self._lock = threading.RLock()
        # LangChain otherwise logs and swallows exceptions from error callbacks.
        # The typed stall must reach the graph's bounded transport recovery.
        self.raise_error = True
        self._install_transport_activity_hooks()

    def _install_transport_activity_hooks(self):
        clients = [(getattr(getattr(self._model, "root_client", None), "_client", None), False)]
        async_root = getattr(self._model, "root_async_client", None)
        clients.append((getattr(async_root, "_client", None), True))
        for client, asynchronous in clients:
            hooks = getattr(client, "event_hooks", None)
            if hooks is None:
                continue
            if asynchronous:
                async def on_request(request):
                    self._note_async_transport_activity()

                async def on_response(response):
                    self._note_async_transport_activity()
            else:
                def on_request(request):
                    self._note_transport_activity()

                def on_response(response):
                    self._note_transport_activity()
            hooks["request"].append(on_request)
            hooks["response"].append(on_response)

    def _note_transport_activity(self):
        self._refresh_transport_run(_transport_run_id.get())

    def _note_async_transport_activity(self):
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        with self._lock:
            candidates = [candidate for candidate, run_loop in self._run_loops.items()
                          if run_loop is loop and candidate in self._watchdogs]
        if len(candidates) == 1:
            self._refresh_transport_run(candidates[0])

    def _refresh_transport_run(self, run_id):
        if run_id is None:
            return
        with self._lock:
            watchdog = self._watchdogs.get(run_id)
            self._closed_run_ids.discard(run_id)
        if watchdog is not None:
            watchdog.active()

    def _watchdog(self, run_id):
        with self._lock:
            watchdog = self._watchdogs.get(run_id)
            if watchdog is None:
                watchdog = _RequestStallWatchdog(
                    self._idle_seconds, lambda: self._close_transport(run_id))
                self._watchdogs[run_id] = watchdog
            return watchdog

    def _close_transport(self, run_id):
        with self._lock:
            if run_id in self._closing_run_ids or run_id not in self._watchdogs:
                return
            previously_closed = run_id in self._closed_run_ids
            self._closing_run_ids.add(run_id)
            loop = self._run_loops.get(run_id)
        try:
            root_client = self._model.root_async_client if loop is not None else self._model.root_client
            client = root_client._client
            # Requests on one model and transport are serialized, so its pool
            # belongs to this run. SDK-internal retries keep the same watchdog.
            pool = getattr(client._transport, "_pool", None)
            connections = list(getattr(pool, "_connections", []) or [])
            if not connections:
                if previously_closed:
                    return
                raise RuntimeError("inactive request has no closable HTTP connection")
            with self._lock:
                self._closed_run_ids.add(run_id)
            print(
                f"  ⏳ [{self._agent_name_for_run(run_id)}] no provider transport activity for "
                f"{self._idle_seconds:g}s; closing the HTTP/1.1 connection.", flush=True)
            for connection in connections:
                if loop is None:
                    _shutdown_connection_socket(connection)
                    is_idle = getattr(connection, "is_idle", None)
                    if is_idle is None or is_idle():
                        connection.close()
                else:
                    future = asyncio.run_coroutine_threadsafe(
                        _close_async_connection(connection, pool), loop)
                    try:
                        future.result(timeout=5)
                    except BaseException:
                        future.cancel()
                        raise
            if loop is None:
                _reassign_pending_requests(pool)
        except Exception:
            with self._lock:
                if not previously_closed:
                    self._closed_run_ids.discard(run_id)
            raise
        finally:
            with self._lock:
                self._closing_run_ids.discard(run_id)
                if run_id in self._terminal_run_ids:
                    self._terminal_run_ids.discard(run_id)
                    watchdog = self._watchdogs.pop(run_id, None)
                    self._agents.pop(run_id, None)
                    self._run_loops.pop(run_id, None)
                    self._closed_run_ids.discard(run_id)
                else:
                    watchdog = None
            if watchdog is not None:
                watchdog.cancel()

    def _take(self, run_id):
        with self._lock:
            if run_id in self._closing_run_ids:
                # Keep the timeout marker while transport closure is in
                # progress. on_llm_error must still raise the typed exception.
                self._terminal_run_ids.add(run_id)
                return None
            self._terminal_run_ids.discard(run_id)
            self._agents.pop(run_id, None)
            self._run_loops.pop(run_id, None)
            self._closed_run_ids.discard(run_id)
            return self._watchdogs.pop(run_id, None)

    def _agent_name_for_run(self, run_id):
        with self._lock:
            return self._agents.get(run_id, "unknown")

    @staticmethod
    def _agent_name(kwargs):
        metadata = kwargs.get("metadata") or {}
        return str(metadata.get("agent_name") or metadata.get("langgraph_node")
                   or metadata.get("run_name") or kwargs.get("run_name") or "unknown")

    def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        _transport_run_id.set(run_id)
        agent = self._agent_name(kwargs)
        # DeepAgents owns its inner model turns; the outer graph's fallback
        # helper cannot see them. Keep only numeric telemetry, scoped through
        # the current node's ContextVar and never a global counter.
        try:
            from core.harness_observability import (
                request_observation_enabled, llm_observation_writer,
                request_text_chars, note_provider_activity_observation,
            )
            if request_observation_enabled():
                observation = {
                    "request_id": str(run_id), "node_label": agent,
                    "request_text_chars": request_text_chars(messages),
                    "started_at": time.monotonic(),
                }
                llm_observation_writer()({"harness_observability": {
                    "llm_request_count": 1,
                    "llm_requests": [{
                        "request_id": str(run_id),
                        "node_label": agent, "request_text_chars": request_text_chars(messages),
                        "status": "started", "duration_ms": 0, "token_usage": {},
                    }],
                }})
                note_provider_activity_observation(run_id)
                with self._lock:
                    self._observations[run_id] = observation
        except Exception:
            # Observation is optional outside an executing graph node; it never
            # changes the provider call or clinical error semantics.
            pass
        with self._lock:
            self._agents[run_id] = agent
            self._closed_run_ids.discard(run_id)
            loop = _async_transport_loop.get()
            if loop is None:
                self._run_loops.pop(run_id, None)
            else:
                self._run_loops[run_id] = loop
        self._watchdog(run_id).start(agent)

    def on_llm_new_token(self, token, *, run_id, **kwargs):
        with self._lock:
            watchdog = self._watchdogs.get(run_id)
        if watchdog is not None:
            watchdog.active()

    def _observe_terminal(self, status, error_type=None, response=None, run_id=None):
        """Complete the same request record; never persist message contents."""
        with self._lock:
            observation = self._observations.pop(run_id, None) or {}
            had_start_observation = bool(observation)
            started = observation.pop("started_at", None)
            duration = ((time.monotonic() - started) * 1000
                        if started is not None else 0)
        try:
            from core.harness_observability import (
                request_observation_enabled, llm_observation_writer, response_token_usage,
                note_provider_terminal_observation,
            )
            if request_observation_enabled():
                llm_observation_writer()({"harness_observability": {
                    "llm_request_count": 0 if had_start_observation else 1,
                    "llm_requests": [{
                        **observation,
                        "request_id": observation.get("request_id", str(run_id)),
                        "node_label": observation.get("node_label", "unknown"),
                        "status": status, "error_type": error_type,
                        "duration_ms": round(duration, 3),
                        "token_usage": response_token_usage(response) if response is not None else {},
                    }],
                }})
                note_provider_terminal_observation()
        except Exception:
            pass

    def on_llm_error(self, error, *, run_id, **kwargs):
        self._observe_terminal("error", type(error).__name__, run_id=run_id)
        with self._lock:
            # Preserve expiry even if transport closure is still unwinding.
            timed_out = run_id in self._closed_run_ids
        watchdog = self._take(run_id)
        if watchdog is not None:
            watchdog.finish()
        with self._lock:
            if timed_out and self.raise_error:
                self._closed_run_ids.discard(run_id)
        if timed_out and self.raise_error and stalled_transport_error(error):
            raise LLMStallTimeout(
                f"No provider transport activity for {self._idle_seconds:g}s; "
                "the inactive request was closed") from error

    def on_llm_end(self, response, *, run_id, **kwargs):
        self._observe_terminal("complete", response=response, run_id=run_id)
        watchdog = self._take(run_id)
        if watchdog is not None:
            watchdog.finish()
        with self._lock:
            self._agents.pop(run_id, None)


class RetryMonitorCallback(BaseCallbackHandler):
    """v8.5.3 (R6): 仅在真正的 LLM 错误事件触发，并发安全。

    旧实现挂在 on_chat_model_start 上检查用户/系统 prompt 字面，每次模型调用都做一次 O(L)
    字符串扫描，且 retry_count 在多 SA 并行时被互相覆盖。新实现只看 on_llm_error。"""

    _PARSE_KEYWORDS = (
        "Failed to parse",
        "OutputParserException",
        "ValidationError",
        "valid json",
        "json decode error",
    )

    def __init__(self):
        self._lock = threading.Lock()
        self._retry_count_by_agent: dict[str, int] = {}

    @staticmethod
    def _agent_name_from_kwargs(kwargs) -> str:
        metadata = kwargs.get("metadata") or {}
        if isinstance(metadata, dict):
            for key in ("agent_name", "langgraph_node", "run_name"):
                value = metadata.get(key)
                if value:
                    return str(value)
        return "unknown"

    def on_llm_error(self, error, **kwargs):
        try:
            msg = str(error)
            low = msg.lower()
            if not any(kw.lower() in low for kw in self._PARSE_KEYWORDS):
                return
            agent = self._agent_name_from_kwargs(kwargs)
            with self._lock:
                n = self._retry_count_by_agent.get(agent, 0) + 1
                self._retry_count_by_agent[agent] = n
            if n >= 3:
                print(
                    f"\n🚨 [{agent}] LLM 解析重试 {n} 次（疑似 JSON 死循环）；"
                    f"请查看 LangGraph trace/checkpointer 记录，可 Ctrl+C 终止。",
                    flush=True,
                )
        except Exception:
            pass

    def on_llm_end(self, response, **kwargs):
        try:
            agent = self._agent_name_from_kwargs(kwargs)
            with self._lock:
                self._retry_count_by_agent.pop(agent, None)
        except Exception:
            pass

_retry_monitor = RetryMonitorCallback()


def _is_azure_openai(base_url: str) -> bool:
    """cognitiveservices.azure.com = Azure OpenAI 原生端点，需用 AzureChatOpenAI。
    services.ai.azure.com = Azure MaaS Serverless，用 ChatOpenAI + base_url 即可。"""
    return bool(base_url and "cognitiveservices.azure.com" in base_url)


def _bounded_http_client(read_timeout, max_connections=20):
    """Keep the injected SDK client and LangChain timeout on the same bound."""
    return httpx.Client(
        http2=False,
        timeout=httpx.Timeout(read_timeout, connect=30.0, read=read_timeout, pool=10.0),
        limits=httpx.Limits(max_connections=max_connections,
                            max_keepalive_connections=min(5, max_connections)),
        verify=True,
        trust_env=True,
    )


@lru_cache(maxsize=8)
def _shared_client_for_timeout(read_timeout):
    """Brain traffic may pool independent requests on its long-lived client."""
    return _bounded_http_client(read_timeout)


def _specialist_http_client(read_timeout):
    """One transport per specialist model, never shared by concurrent SAs.

    A watchdog therefore cannot close an unrelated request or exhaust a shared
    one-connection pool while another specialist is using the same model route.
    """
    client = _bounded_http_client(read_timeout, max_connections=1)
    client._mdt_read_timeout = read_timeout
    return client


# Brain traffic preserves its long read allowance. Specialist traffic gets a
# separate bounded client; a shared 1800s client must not override SDK settings.
_shared_client = _shared_client_for_timeout(1800.0)


def _is_boyue(base_url: str) -> bool:
    return "boyuerichdata.com" in (base_url or "")


def brain_transport_settings():
    """Non-secret effective settings; long structured reports may exceed 120s."""
    default_timeout = 600 if _is_azure_openai(config.BRAIN_BASE_URL) else 1800
    try:
        timeout = float(os.getenv("BRAIN_REQUEST_TIMEOUT_SECONDS", str(default_timeout)))
    except ValueError:
        raise ValueError("BRAIN_REQUEST_TIMEOUT_SECONDS must be a finite positive number") from None
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("BRAIN_REQUEST_TIMEOUT_SECONDS must be a finite positive number")
    try:
        retries = int(os.getenv("BRAIN_MAX_RETRIES", "3"))
    except ValueError:
        raise ValueError("BRAIN_MAX_RETRIES must be a non-negative integer") from None
    if retries < 0:
        raise ValueError("BRAIN_MAX_RETRIES must be a non-negative integer")
    return {"request_timeout_seconds": timeout, "sdk_max_retries": retries}


def subagent_transport_settings():
    """Bound specialist transport; do not inherit the shared 1800s HTTP read."""
    default_timeout = 300 if _is_azure_openai(config.SUBAGENT_BASE_URL) else 1800
    # Long non-streaming generations need an inactivity watchdog, not a
    # multi-hour socket wait. Streaming responses reset the watchdog on chunks.
    default_timeout = min(default_timeout, 300)
    try:
        timeout = float(os.getenv("SUBAGENT_REQUEST_TIMEOUT_SECONDS", str(default_timeout)))
    except ValueError:
        raise ValueError("SUBAGENT_REQUEST_TIMEOUT_SECONDS must be a finite positive number") from None
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("SUBAGENT_REQUEST_TIMEOUT_SECONDS must be a finite positive number")
    try:
        retries = int(os.getenv("SUBAGENT_MAX_RETRIES", "2"))
    except ValueError:
        raise ValueError("SUBAGENT_MAX_RETRIES must be a non-negative integer") from None
    if retries < 0:
        raise ValueError("SUBAGENT_MAX_RETRIES must be a non-negative integer")
    return {"request_timeout_seconds": timeout, "sdk_max_retries": retries}


def chat_model_compatibility(model_name: str) -> dict:
    """Sol/Luna Chat Completions function tools require reasoning disabled.

    Preserve existing settings for other models; never silently change API or model.
    """
    if any(model_name == name or model_name.startswith(name + "-")
           for name in ("gpt-6-sol", "gpt-6-luna")):
        return {"reasoning_effort": "none"}
    return {}


def model_route_snapshot() -> dict:
    """Non-secret effective routes used to reject cross-model checkpoint resumes."""
    routes = {}
    for role, prefix in (("brain", "BRAIN"), ("subagent", "SUBAGENT"), ("vlm", "VLM")):
        model = getattr(config, prefix + "_MODEL_NAME")
        endpoint = getattr(config, prefix + "_BASE_URL") or ""
        routes[role] = {
            "model": model,
            "endpoint_sha256": hashlib.sha256(endpoint.encode()).hexdigest(),
            "api_version": getattr(config, prefix + "_API_VERSION", None),
            "compatibility": chat_model_compatibility(model) if role != "vlm" else {},
        }
    return routes


def get_brain_client_langchain():
    """
    [Orchestrator] 获取支持思考模式的 LangChain 对象
    用于复杂推理任务（仲裁、报告合成、多阶段规划）

    路由规则:
    - Azure OpenAI (cognitiveservices.azure.com) → AzureChatOpenAI, default timeout=600s
    - Azure MaaS / DashScope → ChatOpenAI, timeout=1800s (DeepSeek silent buffering)
    """
    if not config.BRAIN_API_KEY:
        raise ValueError(f"❌ MISSING: API key for model '{config.BRAIN_MODEL_NAME}'.")
    transport = brain_transport_settings()

    if _is_azure_openai(config.BRAIN_BASE_URL):
        return AzureChatOpenAI(
            azure_deployment=config.BRAIN_MODEL_NAME,
            azure_endpoint=config.BRAIN_BASE_URL,
            api_version=getattr(config, "BRAIN_API_VERSION", None) or os.getenv("AZURE_OPENAI_API_VERSION", "2025-01-01-preview"),
            api_key=config.BRAIN_API_KEY,
            temperature=0.6,
            request_timeout=transport["request_timeout_seconds"],
            max_retries=transport["sdk_max_retries"],
            http_client=_shared_client,
            callbacks=[_retry_monitor],
            **chat_model_compatibility(config.BRAIN_MODEL_NAME),
        )

    kwargs = dict(
        model=config.BRAIN_MODEL_NAME,
        api_key=config.BRAIN_API_KEY,
        base_url=config.BRAIN_BASE_URL,
        temperature=0.6,
        request_timeout=transport["request_timeout_seconds"],
        max_retries=transport["sdk_max_retries"],
        http_client=_shared_client,
        **chat_model_compatibility(config.BRAIN_MODEL_NAME),
    )
    if "dashscope" in config.BRAIN_BASE_URL:
        kwargs["extra_body"] = {"enable_thinking": True}
    elif "azure.com" in config.BRAIN_BASE_URL:
        kwargs["default_query"] = {"api-version": "2024-05-01-preview"}

    model_class = BoyueChatOpenAI if _is_boyue(config.BRAIN_BASE_URL) else ChatOpenAI
    return model_class(**kwargs)


def get_subagent_client_langchain():
    """
    [SubAgent] SubAgent 专用 LangChain 对象

    路由规则:
    - Azure OpenAI (cognitiveservices.azure.com) → AzureChatOpenAI, default timeout=300s
    - Azure MaaS / DashScope → ChatOpenAI, default timeout=1800s
    Both paths use an HTTP client with the same effective read bound.
    """
    # v8.5.3 (F1, R1): SA 默认 streaming=False。LangChain AIMessageChunk 合并对带
    # tool_calls 的结构化输出是 O(N²) (参见 docs/ROOT_CAUSE_HANG_AND_CPU.md §R1)。
    # 调试需要时设 MDT_SA_STREAMING=1 临时打开。
    # Provider liveness is monitored separately; a silent stream can be closed
    # without forcing every large tool call through the chunk-merge path.
    _sa_streaming = os.environ.get("MDT_SA_STREAMING", "0") == "1"

    transport = subagent_transport_settings()
    subagent_http_client = _specialist_http_client(transport["request_timeout_seconds"])
    if _is_azure_openai(config.SUBAGENT_BASE_URL):
        client = AzureRequestRecoveryChatOpenAI(
            azure_deployment=config.SUBAGENT_MODEL_NAME,
            azure_endpoint=config.SUBAGENT_BASE_URL,
            api_version=getattr(config, "SUBAGENT_API_VERSION", None) or os.getenv("AZURE_OPENAI_API_VERSION", "2025-01-01-preview"),
            api_key=config.SUBAGENT_API_KEY,
            temperature=0.3,
            streaming=_sa_streaming,
            request_timeout=transport["request_timeout_seconds"],
            max_retries=transport["sdk_max_retries"],
            http_client=subagent_http_client,
            callbacks=[_retry_monitor],
            **chat_model_compatibility(config.SUBAGENT_MODEL_NAME),
        )
        callbacks = client.callbacks or []
        if not isinstance(callbacks, list):
            callbacks = [callbacks]
        client.callbacks = [*callbacks,
                            LLMRequestWatchdogCallback(client, transport["request_timeout_seconds"])]
        return client

    if not config.SUBAGENT_API_KEY:
        raise ValueError("❌ MISSING: API KEY for SubAgent")

    kwargs = dict(
        model=config.SUBAGENT_MODEL_NAME,
        api_key=config.SUBAGENT_API_KEY,
        base_url=config.SUBAGENT_BASE_URL,
        temperature=0.3,
        streaming=_sa_streaming,  # v8.5.3 (F1): 默认 False，避免 R1 O(N²) 合并
        request_timeout=transport["request_timeout_seconds"],
        max_retries=transport["sdk_max_retries"],
        http_client=subagent_http_client,
        callbacks=[_retry_monitor],
        **chat_model_compatibility(config.SUBAGENT_MODEL_NAME),
    )
    if "dashscope" in config.SUBAGENT_BASE_URL:
        kwargs["extra_body"] = {"enable_thinking": True}
    elif "azure.com" in config.SUBAGENT_BASE_URL:
        kwargs["default_query"] = {"api-version": "2024-05-01-preview"}

    model_class = (BoyueChatOpenAI if _is_boyue(config.SUBAGENT_BASE_URL)
                   else OpenAIRequestRecoveryChatOpenAI)
    client = model_class(**kwargs)
    callbacks = client.callbacks or []
    if not isinstance(callbacks, list):
        callbacks = [callbacks]
    client.callbacks = [*callbacks,
                        LLMRequestWatchdogCallback(client, transport["request_timeout_seconds"])]
    return client


def get_vlm_client():
    """
    [Vision Tool] 获取 VLM 原生 Client (用于 analyze_image 工具)

    支持模型后端切换（通过 config.VLM_MODEL_NAME）：
    - Azure "gpt-4o-mini"
    - DashScope "qwen-vl-flash"
    """
    model_name = config.VLM_MODEL_NAME

    if "azure.com" in config.VLM_BASE_URL:
        return AzureOpenAI(
            api_version=getattr(config, "VLM_API_VERSION", "2024-12-01-preview"),
            azure_endpoint=config.VLM_BASE_URL,
            api_key=config.VLM_API_KEY,
        )

    # 默认 fallback 到兼容模式
    if "dashscope" in config.VLM_BASE_URL or not config.VLM_API_KEY:
        key = config.VLM_API_KEY or os.getenv("DASHSCOPE_API_KEY")
        if not key:
            raise ValueError("❌ MISSING: DASHSCOPE_API_KEY (for VLM).")
        return OpenAI(api_key=key, base_url=config.VLM_BASE_URL)

    return OpenAI(
        api_key=config.VLM_API_KEY,
        base_url=config.VLM_BASE_URL,
    )
