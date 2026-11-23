"""Transport configuration is checked on real SDK clients without API calls."""
import json
import asyncio
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
import httpx
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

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


def test_concurrent_specialists_do_not_share_an_interruptible_transport(azure):
    first = llm_factory.get_subagent_client_langchain()
    second = llm_factory.get_subagent_client_langchain()
    assert first.http_client is not second.http_client
    assert first.http_client is not llm_factory._shared_client
    first.root_client.close()
    second.root_client.close()


def test_specialist_watchdog_is_installed_and_preserves_normal_errors(azure):
    azure.setattr(llm_factory.config, "SUBAGENT_BASE_URL", "https://synthetic.boyuerichdata.com/v1")
    azure.setenv("SUBAGENT_REQUEST_TIMEOUT_SECONDS", "240.5")
    client = llm_factory.get_subagent_client_langchain()
    watchdog = next(h for h in client.callbacks if isinstance(h, llm_factory.LLMRequestWatchdogCallback))
    run_id = uuid.uuid4()
    watchdog.on_chat_model_start({}, [], run_id=run_id, metadata={"langgraph_node": "test"})
    watchdog.on_llm_new_token("", run_id=run_id)
    watchdog.on_llm_end(ChatResult(generations=[ChatGeneration(message=AIMessage(content="ok"))]), run_id=run_id)
    assert not client.root_client.is_closed()
    # An ordinary provider failure must not be rewritten as a stall timeout.
    watchdog.on_chat_model_start({}, [], run_id=run_id, metadata={})
    watchdog.on_llm_error(RuntimeError("provider response error"), run_id=run_id)
    assert not client.root_client.is_closed()


def test_specialist_watchdog_closes_an_inactive_request_and_types_timeout(azure):
    azure.setattr(llm_factory.config, "SUBAGENT_BASE_URL", "https://synthetic.boyuerichdata.com/v1")
    azure.setenv("SUBAGENT_REQUEST_TIMEOUT_SECONDS", "0.05")
    client = llm_factory.get_subagent_client_langchain()
    watchdog = next(h for h in client.callbacks if isinstance(h, llm_factory.LLMRequestWatchdogCallback))
    run_id = uuid.uuid4()
    closed = threading.Event()
    pool = client.root_client._client._transport._pool
    pool._connections.append(SimpleNamespace(close=closed.set))
    watchdog.on_chat_model_start({}, [], run_id=run_id, metadata={"langgraph_node": "test"})
    assert closed.wait(timeout=2)
    with pytest.raises(llm_factory.LLMStallTimeout):
        watchdog.on_llm_error(httpx.ReadError("socket closed"), run_id=run_id)
    assert not watchdog._watchdogs
    client.root_client.close()


def test_watchdog_wall_clock_expires_after_macos_sleep(monkeypatch):
    wall_clock = [100.0]
    closed = threading.Event()
    monkeypatch.setattr(llm_factory.time, "time", lambda: wall_clock[0])
    monkeypatch.setattr(llm_factory.time, "monotonic", lambda: 10.0)
    watchdog = llm_factory._RequestStallWatchdog(0.02, closed.set)
    try:
        watchdog.start("sleep-probe")
        wall_clock[0] += 3600
        assert closed.wait(timeout=1), "a paused monotonic clock must not bypass expiry after wake"
    finally:
        watchdog.finish()


def test_watchdog_wall_clock_rollback_cannot_extend_timeout(monkeypatch):
    wall_clock = [100.0]
    monotonic_clock = [10.0]
    closed = threading.Event()
    monkeypatch.setattr(llm_factory.time, "time", lambda: wall_clock[0])
    monkeypatch.setattr(llm_factory.time, "monotonic", lambda: monotonic_clock[0])
    watchdog = llm_factory._RequestStallWatchdog(0.02, closed.set)
    try:
        watchdog.start("rollback-probe")
        wall_clock[0] -= 3600
        monotonic_clock[0] += 3600
        assert closed.wait(timeout=1), "wall-clock rollback must not disable the monotonic bound"
    finally:
        watchdog.finish()


def test_async_transport_hooks_refresh_actual_request_watchdog(monkeypatch):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            payload = json.dumps({
                "id": "local-async-hooks", "object": "chat.completion", "created": 1,
                "model": "synthetic", "choices": [{"index": 0, "message": {
                    "role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    activity = []
    original_active = llm_factory._RequestStallWatchdog.active
    def active(watchdog):
        activity.append(watchdog)
        return original_active(watchdog)
    monkeypatch.setattr(llm_factory._RequestStallWatchdog, "active", active)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    client = llm_factory.BoyueChatOpenAI(
        model="synthetic", api_key="synthetic-key",
        base_url=f"http://127.0.0.1:{server.server_port}/v1",
        request_timeout=10, max_retries=0)
    watchdog = llm_factory.LLMRequestWatchdogCallback(client, 30)
    client.callbacks = [watchdog]
    try:
        async def call():
            try:
                return await client.ainvoke("synthetic")
            finally:
                await client.root_async_client.close()
        response = asyncio.run(call())
        assert response.content == "ok"
        assert len(activity) >= 2, "async request and response hooks must refresh the real run watchdog"
    finally:
        client.root_client.close()
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=2)


def test_failed_transport_close_remains_registered_for_a_real_retry():
    closed_connections = []
    pool = SimpleNamespace(_connections=[])
    transport = SimpleNamespace(_pool=pool)
    client = SimpleNamespace(_transport=transport)
    model = SimpleNamespace(
        streaming=True,
        root_client=SimpleNamespace(_client=client),
    )
    callback = llm_factory.LLMRequestWatchdogCallback(model, 30)
    run_id = uuid.uuid4()
    watchdog = callback._watchdog(run_id)
    try:
        with pytest.raises(RuntimeError, match="no closable HTTP connection"):
            callback._close_transport(run_id)
        assert run_id in callback._watchdogs
        assert run_id not in callback._closed_run_ids
        assert run_id not in callback._closing_run_ids

        pool._connections.append(SimpleNamespace(close=lambda: closed_connections.append(True)))
        callback._close_transport(run_id)
        assert closed_connections == [True]
        assert run_id in callback._watchdogs
        assert run_id in callback._closed_run_ids
        callback.on_llm_end(ChatResult(generations=[]), run_id=run_id)
        assert run_id not in callback._watchdogs
    finally:
        watchdog.finish()


@pytest.mark.parametrize("terminal", ["error", "end"])
@pytest.mark.parametrize("streaming", [True, False])
def test_terminal_during_failed_close_cancels_watchdog(terminal, streaming):
    entered = threading.Event()
    release = threading.Event()

    def fail_close():
        entered.set()
        release.wait(timeout=2)
        raise RuntimeError("injected close failure")

    pool = SimpleNamespace(_connections=[SimpleNamespace(close=fail_close)])
    client = SimpleNamespace(_transport=SimpleNamespace(_pool=pool), _state=None)
    model = SimpleNamespace(
        streaming=streaming,
        root_client=SimpleNamespace(_client=client),
    )
    callback = llm_factory.LLMRequestWatchdogCallback(model, 30)
    run_id = uuid.uuid4()
    callback.on_chat_model_start({}, [], run_id=run_id, metadata={})
    watchdog = callback._watchdogs[run_id]
    close_errors = []

    def close():
        try:
            callback._close_transport(run_id)
        except Exception as exc:
            close_errors.append(exc)

    closer = threading.Thread(target=close)
    closer.start()
    try:
        assert entered.wait(timeout=1)
        if terminal == "error":
            with pytest.raises(llm_factory.LLMStallTimeout):
                callback.on_llm_error(httpx.ReadError("provider ended"), run_id=run_id)
        else:
            callback.on_llm_end(ChatResult(generations=[]), run_id=run_id)
        release.set()
        closer.join(timeout=2)
        assert not closer.is_alive()
        assert len(close_errors) == 1
        watchdog._thread.join(timeout=1)
        assert not watchdog._thread.is_alive()
        assert run_id not in callback._watchdogs
        assert run_id not in callback._closing_run_ids
        assert run_id not in callback._terminal_run_ids
        assert run_id not in callback._closed_run_ids
    finally:
        release.set()
        closer.join(timeout=2)
        watchdog.finish()


def test_boyue_transport_retries_only_bounded_transport_failures(monkeypatch):
    client = llm_factory.BoyueChatOpenAI(
        model="synthetic", api_key="synthetic-key",
        base_url="https://synthetic.boyuerichdata.com/v1", max_retries=2)
    failures = iter([llm_factory.LLMStallTimeout("inactive"), llm_factory.LLMStallTimeout("inactive"), llm_factory.LLMStallTimeout("inactive")])
    monkeypatch.setattr(llm_factory.time, "sleep", lambda _: None)
    def fail(*a, **k):
        raise next(failures)
    monkeypatch.setattr(llm_factory.ChatOpenAI, "_generate", fail)
    with pytest.raises(llm_factory.LLMStallTimeout):
        client.invoke("synthetic")
    monkeypatch.setattr(llm_factory.ChatOpenAI, "_generate", lambda *a, **k: (_ for _ in ()).throw(ValueError("bad payload")))
    with pytest.raises(ValueError, match="bad payload"):
        client.invoke("synthetic")
    client.root_client.close()


def test_terminal_error_during_transport_close_retains_typed_timeout():
    client = llm_factory.BoyueChatOpenAI(
        model="synthetic", api_key="synthetic-key",
        base_url="http://127.0.0.1:1/v1", max_retries=0)
    watchdog = llm_factory.LLMRequestWatchdogCallback(client, 30)
    run_id = uuid.uuid4()
    watchdog.on_chat_model_start({}, [], run_id=run_id, metadata={})
    watchdog._closing_run_ids.add(run_id)
    watchdog._closed_run_ids.add(run_id)
    # A terminal callback may arrive in the narrow socket-close window. It must
    # not turn an actual watchdog expiry into an untyped provider/socket error.
    watchdog.on_llm_end(ChatResult(generations=[]), run_id=run_id)
    with pytest.raises(llm_factory.LLMStallTimeout):
        watchdog.on_llm_error(httpx.ReadError("socket closed"), run_id=run_id)
    client.root_client.close()


@pytest.mark.parametrize("stalled_requests", [1, 2])
@pytest.mark.parametrize("async_api", [False, True])
def test_watchdog_wakes_real_socket_and_retries_on_a_fresh_connection(stalled_requests, async_api):
    """No provider call: controlled local HTTP requests stall before succeeding."""
    received = []
    release_first = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            received.append(self.path)
            if len(received) <= stalled_requests:
                release_first.wait(timeout=10)
                self.close_connection = True
                return
            payload = json.dumps({
                "id": "local-1", "object": "chat.completion", "created": 1,
                "model": "synthetic", "choices": [{"index": 0, "message": {
                    "role": "assistant", "content": "recovered",
                }, "finish_reason": "stop"}],
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    client = None
    try:
        client = llm_factory.BoyueChatOpenAI(
            model="synthetic", api_key="synthetic-key",
            base_url=f"http://127.0.0.1:{server.server_port}/v1",
            http_client=llm_factory._bounded_http_client(10, max_connections=1),
            request_timeout=10,
            max_retries=stalled_requests)
        watchdog = llm_factory.LLMRequestWatchdogCallback(client, 0.1)
        client.callbacks = [watchdog]
        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setattr(llm_factory.time, "sleep", lambda _: None)
        try:
            import time
            started = time.monotonic()
            if async_api:
                async def call():
                    try:
                        return await client.ainvoke("synthetic")
                    finally:
                        await client.root_async_client.close()
                response = asyncio.run(call())
            else:
                response = client.invoke("synthetic")
            elapsed = time.monotonic() - started
        finally:
            monkeypatch.undo()
        assert response.content == "recovered"
        assert elapsed < 5, "watchdog must interrupt the active socket, not wait for its read timeout"
        assert len(received) == stalled_requests + 1
        assert not client.root_client.is_closed()
        assert not watchdog._watchdogs
    finally:
        if client is not None:
            client.root_client.close()
        release_first.set()
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=2)


def test_http_error_after_a_stall_keeps_its_original_type():
    from openai import BadRequestError
    received = []
    release_first = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            received.append(self.path)
            if len(received) == 1:
                release_first.wait(timeout=10)
                self.close_connection = True
                return
            payload = json.dumps({"error": {
                "message": "invalid synthetic request", "type": "invalid_request_error",
            }}).encode()
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    client = llm_factory.BoyueChatOpenAI(
        model="synthetic", api_key="synthetic-key",
        base_url=f"http://127.0.0.1:{server.server_port}/v1",
        http_client=llm_factory._bounded_http_client(10, max_connections=1),
        request_timeout=10, max_retries=1)
    watchdog = llm_factory.LLMRequestWatchdogCallback(client, 0.1)
    client.callbacks = [watchdog]
    try:
        import time
        started = time.monotonic()
        with pytest.raises(BadRequestError):
            client.invoke("synthetic")
        assert time.monotonic() - started < 5
        assert len(received) == 2
        assert not watchdog._watchdogs
    finally:
        client.root_client.close()
        release_first.set()
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=2)


def test_queued_request_cannot_close_another_requests_healthy_stream():
    first_started = threading.Event()
    request_count = 0
    count_lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            nonlocal request_count
            self.rfile.read(int(self.headers["Content-Length"]))
            with count_lock:
                request_count += 1
                index = request_count
            if index == 1:
                first_started.set()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            pieces = ["first", "-", "ok"] if index == 1 else ["second-ok"]
            for piece in pieces:
                payload = json.dumps({
                    "id": f"local-{index}", "object": "chat.completion.chunk", "created": 1,
                    "model": "synthetic", "choices": [{"index": 0, "delta": {
                        "role": "assistant", "content": piece,
                    }, "finish_reason": None}],
                }).encode()
                self.wfile.write(b"data: " + payload + b"\n\n")
                self.wfile.flush()
                if index == 1:
                    import time
                    time.sleep(0.05)
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
            self.close_connection = True

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    client = llm_factory.BoyueChatOpenAI(
        model="synthetic", api_key="synthetic-key", streaming=True,
        base_url=f"http://127.0.0.1:{server.server_port}/v1",
        http_client=llm_factory._bounded_http_client(10, max_connections=1),
        max_retries=0)
    watchdog = llm_factory.LLMRequestWatchdogCallback(client, 0.1)
    client.callbacks = [watchdog]
    results = {}
    errors = []

    def run(name, prompt):
        try:
            results[name] = "".join(chunk.content for chunk in client.stream(prompt))
        except Exception as exc:
            errors.append((name, exc))

    try:
        first = threading.Thread(target=run, args=("first", "first"))
        second = threading.Thread(target=run, args=("second", "second"))
        first.start()
        assert first_started.wait(timeout=2)
        second.start()
        first.join(timeout=5)
        second.join(timeout=5)
        assert not first.is_alive() and not second.is_alive()
        assert not errors
        assert results == {"first": "first-ok", "second": "second-ok"}
        assert request_count == 2
        assert not watchdog._watchdogs
    finally:
        client.root_client.close()
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=2)


def test_async_stream_aclose_finishes_inner_transport_before_returning():
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                for index in range(20):
                    payload = json.dumps({
                        "id": "local-stream", "object": "chat.completion.chunk", "created": 1,
                        "model": "synthetic", "choices": [{"index": 0, "delta": {
                            "role": "assistant", "content": f"chunk-{index}",
                        }, "finish_reason": None}],
                    }).encode()
                    self.wfile.write(b"data: " + payload + b"\n\n")
                    self.wfile.flush()
                    import time
                    time.sleep(0.02)
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                self.close_connection = True

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    client = llm_factory.BoyueChatOpenAI(
        model="synthetic", api_key="synthetic-key", streaming=True,
        base_url=f"http://127.0.0.1:{server.server_port}/v1",
        request_timeout=10, max_retries=0)
    watchdog = llm_factory.LLMRequestWatchdogCallback(client, 1)
    client.callbacks = [watchdog]

    async def call():
        try:
            stream = client.astream("synthetic")
            first = await stream.__anext__()
            assert first.content == "chunk-0"
            pool = client.root_async_client._client._transport._pool
            assert pool._connections
            await stream.aclose()
            assert not watchdog._watchdogs
            assert not watchdog._run_loops
            assert not pool._connections
        finally:
            await client.root_async_client.close()

    try:
        asyncio.run(call())
    finally:
        client.root_client.close()
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=2)


def test_watchdog_does_not_rewrite_an_ordinary_transport_error():
    client = llm_factory.BoyueChatOpenAI(
        model="synthetic", api_key="synthetic-key",
        base_url="http://127.0.0.1:1/v1", max_retries=0)
    watchdog = llm_factory.LLMRequestWatchdogCallback(client, 30)
    client.callbacks = [watchdog]
    # The typed classification only applies when this request actually expired.
    try:
        with pytest.raises(Exception) as exc_info:
            client.invoke("synthetic")
        assert not isinstance(exc_info.value, llm_factory.LLMStallTimeout)
        assert not watchdog._watchdogs
    finally:
        client.root_client.close()


def test_resume_only_allows_reviewed_execution_repair():
    from core.execution_resume import execution_compatible_resume_context
    saved = {"pharmacy_review_v1": True, "source_hashes": {
        "core/v9_orchestrator_graph.py": "old-graph", "utils/llm_factory.py": "old-transport"}}
    requested = {"pharmacy_review_v1": True, "source_hashes": {
        "core/v9_orchestrator_graph.py": "new-graph", "utils/llm_factory.py": "new-transport"}}
    assert execution_compatible_resume_context(saved, requested, None) is None
    assert execution_compatible_resume_context(
        {**saved, "clinical_as_of": None, "knowledge_cutoff": None},
        requested, "commit") is None
    assert execution_compatible_resume_context(
        {**saved, "clinical_as_of": "2025-12-29"}, requested, "commit") is None
    assert execution_compatible_resume_context(saved, {
        **requested, "pharmacy_review_v1": False}, "commit") is None
    assert execution_compatible_resume_context(saved, {
        **requested, "source_hashes": {**requested["source_hashes"],
        "schemas/pharmacy.py": "changed-clinical-schema"}}, "commit") is None


def test_execution_only_repair_modules_are_fingerprinted_and_allowlisted():
    from core.evidence_policy import build_fingerprint
    from core.execution_resume import EXECUTION_ONLY_RESUME_SOURCES
    from pathlib import Path
    expected = {"core/schema_repair.py", "core/schema_recovery.py",
                "core/audit_reuse.py", "core/harness_observability.py",
                "core/revision_review.py", "core/evidence_receipts.py"}
    assert {*expected, "core/local_pharmacy_patch.py"} <= set(
        build_fingerprint(Path(__file__).resolve().parents[2]))
    assert expected <= EXECUTION_ONLY_RESUME_SOURCES
    assert "core/local_pharmacy_patch.py" not in EXECUTION_ONLY_RESUME_SOURCES


def test_output_hydration_modules_are_fingerprinted_without_resume_exemption():
    from core.evidence_policy import build_fingerprint
    from core.execution_resume import EXECUTION_ONLY_RESUME_SOURCES
    from pathlib import Path
    expected = {"core/stable_pharmacy_revision.py", "core/pharmacy_execution_ledger.py",
                "core/pharmacy_output_hydration.py", "core/specialist_output_hydration.py"}
    assert expected <= set(build_fingerprint(Path(__file__).resolve().parents[2]))
    assert expected.isdisjoint(EXECUTION_ONLY_RESUME_SOURCES)


def test_reviewed_execution_commit_preserves_saved_fingerprint(monkeypatch):
    import hashlib
    from types import SimpleNamespace
    from core.execution_resume import execution_compatible_resume_context

    saved = {"pharmacy_review_v1": True, "source_hashes": {
        "core/v9_orchestrator_graph.py": "old-graph",
        "utils/llm_factory.py": "old-transport"}}
    requested = {"pharmacy_review_v1": True, "source_hashes": {
        "core/v9_orchestrator_graph.py": hashlib.sha256(b"new graph").hexdigest(),
        "utils/llm_factory.py": hashlib.sha256(b"new transport").hexdigest()}}
    calls = []

    def reviewed_source(command, **kwargs):
        calls.append(command[2])
        content = b"new graph" if command[2].endswith("v9_orchestrator_graph.py") else b"new transport"
        return SimpleNamespace(stdout=content)

    monkeypatch.setattr("core.execution_resume.subprocess.run", reviewed_source)
    result = execution_compatible_resume_context(saved, requested, "reviewed-commit")
    assert result == {**requested, "source_hashes": saved["source_hashes"]}
    assert sorted(calls) == [
        "reviewed-commit:core/v9_orchestrator_graph.py",
        "reviewed-commit:utils/llm_factory.py",
    ]


def test_mechanical_task_tracking_requires_reviewed_commit(monkeypatch):
    import hashlib
    from types import SimpleNamespace
    from core.execution_resume import execution_compatible_resume_context

    saved = {"source_hashes": {
        "core/revision_tracking.py": "old mechanical projection",
        "core/v9_orchestrator_graph.py": hashlib.sha256(b"unchanged graph").hexdigest(),
        "utils/llm_factory.py": hashlib.sha256(b"unchanged transport").hexdigest()}}
    requested = {"source_hashes": {
        **saved["source_hashes"],
        "core/revision_tracking.py": hashlib.sha256(b"reviewed task projection").hexdigest()}}
    monkeypatch.setattr("core.execution_resume.subprocess.run", lambda command, **kwargs:
        SimpleNamespace(stdout={
            "core/revision_tracking.py": b"reviewed task projection",
            "core/v9_orchestrator_graph.py": b"unchanged graph",
            "utils/llm_factory.py": b"unchanged transport",
        }[command[2].split(":", 1)[1]]))
    assert execution_compatible_resume_context(saved, requested, "reviewed-commit") == {
        **requested, "source_hashes": saved["source_hashes"]}
    # The narrow admission never supplies or approves clinical content. Other
    # fingerprinted modules and an uncommitted task-ledger edit remain blocked.
    assert execution_compatible_resume_context(saved, {
        "source_hashes": {**requested["source_hashes"],
                          "skills_sa/oncology_pharmacy_sa/SKILL.md": "changed prompt"}},
        "reviewed-commit") is None
    assert execution_compatible_resume_context(saved, requested, None) is None


def test_graph_only_execution_commit_is_admitted_without_transport_edit(monkeypatch):
    import hashlib
    from types import SimpleNamespace
    from core.execution_resume import execution_compatible_resume_context

    transport = hashlib.sha256(b"unchanged transport").hexdigest()
    saved = {"pharmacy_review_v1": True, "source_hashes": {
        "core/v9_orchestrator_graph.py": "old-graph", "utils/llm_factory.py": transport}}
    requested = {"pharmacy_review_v1": True, "source_hashes": {
        "core/v9_orchestrator_graph.py": hashlib.sha256(b"new graph").hexdigest(),
        "utils/llm_factory.py": transport}}

    monkeypatch.setattr("core.execution_resume.subprocess.run", lambda command, **kwargs:
        SimpleNamespace(stdout=b"new graph" if command[2].endswith("v9_orchestrator_graph.py")
                        else b"unchanged transport"))
    assert execution_compatible_resume_context(
        saved, requested, "reviewed-commit") == {
            **requested, "source_hashes": saved["source_hashes"]}


def test_execution_commit_rejects_unrelated_unchanged_transport_bytes(monkeypatch):
    import hashlib
    from types import SimpleNamespace
    from core.execution_resume import execution_compatible_resume_context

    saved_transport = hashlib.sha256(b"old transport").hexdigest()
    saved = {"source_hashes": {
        "core/v9_orchestrator_graph.py": "old-graph", "utils/llm_factory.py": saved_transport}}
    requested = {"source_hashes": {
        "core/v9_orchestrator_graph.py": hashlib.sha256(b"new graph").hexdigest(),
        "utils/llm_factory.py": hashlib.sha256(b"uncommitted transport").hexdigest()}}
    monkeypatch.setattr("core.execution_resume.subprocess.run", lambda command, **kwargs:
        SimpleNamespace(stdout=b"new graph" if command[2].endswith("v9_orchestrator_graph.py")
                        else b"reviewed transport"))
    assert execution_compatible_resume_context(saved, requested, "reviewed-commit") is None


def test_transport_factory_is_pinned_in_source_context():
    from pathlib import Path
    assert "utils/llm_factory.py" in build_fingerprint(Path(__file__).resolve().parents[2])


def test_legacy_checkpoint_without_mode_resumes_only_as_legacy():
    from core.execution_resume import execution_compatible_resume_context
    saved = {"pharmacy_review_v1": True, "source_hashes": {"source": "same"}}
    legacy = {**saved, "pharmacy_execution_mode": "legacy"}
    stable = {**saved, "pharmacy_execution_mode": "stable_v1"}
    assert execution_compatible_resume_context(saved, legacy, None) == legacy
    assert execution_compatible_resume_context(saved, stable, None) is None
    assert execution_compatible_resume_context(
        {**saved, "pharmacy_execution_mode": "legacy"}, legacy, None) == legacy
