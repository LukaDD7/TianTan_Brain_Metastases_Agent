"""Numeric harness telemetry cannot leak clinical text or change graph semantics."""
from types import SimpleNamespace

import pytest
from langchain_core.messages import HumanMessage
from langgraph.graph import END, START, StateGraph

from core.harness_observability import (
    merge_observability, observed_graph_node, request_text_chars,
    response_token_usage,
)
from core.run_artifacts import write_execution_checks
from core.v9_orchestrator_graph import build_v9_mdt_graph
from core.v9_state import MDTState


def test_node_and_llm_metrics_persist_without_clinical_prompt_text(tmp_path):
    assert request_text_chars([HumanMessage(content=[{"type": "text", "text": "sensitive patient"}]),
                               HumanMessage(content="derived context")]) == len("sensitive patient") + len("derived context")
    response = SimpleNamespace(response_metadata={"token_usage": {
        "prompt_tokens": 20, "completion_tokens": 7, "total_tokens": 27,
        "raw_content": "sensitive patient",
    }})
    assert response_token_usage(response)["total_tokens"] == 27
    assert "raw_content" not in response_token_usage(response)

    builder = StateGraph(MDTState)
    builder.add_node("node_triage", observed_graph_node("node_triage", lambda state: {
        "patient_input": "sensitive patient"}))
    builder.add_edge(START, "node_triage")
    builder.add_edge("node_triage", END)
    state = builder.compile().invoke({"patient_input": "",
                                      "run_contract_context": {"evidence_handoff_version": "1.0.0"}})
    assert state["harness_observability"]["node_executions"]["node_triage"]["execution_count"] == 1
    path = write_execution_checks(tmp_path, "metrics", state)
    text = path.read_text()
    assert "sensitive patient" not in text
    metrics = __import__("json").loads(text)["harness_observability"]
    assert metrics["node_executions"]["node_triage"]["execution_count"] == 1


def test_metric_reducer_sums_parallel_nodes_and_bounds_request_records():
    left = {"node_executions": {"node": {"execution_count": 1, "total_duration_ms": 4}},
            "llm_request_count": 1, "llm_requests": [{"request_text_chars": 20}]}
    right = {"node_executions": {"node": {"execution_count": 2, "total_duration_ms": 7}},
             "llm_request_count": 2, "llm_requests": [{"request_text_chars": 30}]}
    result = merge_observability(left, right)
    assert result["node_executions"]["node"]["execution_count"] == 3
    assert result["node_executions"]["node"]["total_duration_ms"] == 11
    assert result["llm_request_count"] == 3
    assert len(result["llm_requests"]) == 2


def test_real_llm_retry_helper_emits_bounded_request_metrics_in_graph():
    import core.v9_orchestrator_graph as graph
    from langchain_core.messages import HumanMessage
    from types import SimpleNamespace
    response = SimpleNamespace(response_metadata={"token_usage": {
        "prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13}})

    builder = StateGraph(MDTState)
    builder.add_node("node_triage", observed_graph_node("node_triage", lambda state: {
        "result": graph._invoke_llm_with_retry(
            lambda payload: response,
            [HumanMessage(content="sensitive patient")], node_label="node_triage").response_metadata
    }))
    builder.add_edge(START, "node_triage")
    builder.add_edge("node_triage", END)
    state = builder.compile().invoke({"patient_input": ""})
    metrics = state["harness_observability"]
    assert metrics["llm_request_count"] == 1
    assert metrics["llm_requests"][0]["request_text_chars"] == len("sensitive patient")
    assert metrics["llm_requests"][0]["token_usage"]["total_tokens"] == 13
    assert "sensitive patient" not in str(metrics)


def test_parallel_nodes_reduce_each_own_metrics_without_writer_cross_talk():
    builder = StateGraph(MDTState)
    def model(name):
        def call(state):
            import core.v9_orchestrator_graph as graph
            graph._invoke_llm_with_retry(lambda payload: SimpleNamespace(
                response_metadata={"token_usage": {"total_tokens": 1}}),
                [HumanMessage(content=name)], node_label=name)
            return {"deterministic_skill_results": {name: 1}}
        return observed_graph_node(name, call)
    for name in ("node_triage", "node_cross_validate", "node_conflict_calculate"):
        builder.add_node(name, model(name))
        builder.add_edge(START, name)
        builder.add_edge(name, END)
    state = builder.compile().invoke({"patient_input": ""})
    metrics = state["harness_observability"]
    assert metrics["llm_request_count"] == 3
    assert {row["node_label"] for row in metrics["llm_requests"]} == {
        "node_triage", "node_cross_validate", "node_conflict_calculate"}
    assert len(metrics["node_executions"]) == 3


def test_provider_watchdog_emits_inner_deepagent_metrics_without_prompt_text():
    from utils.llm_factory import LLMRequestWatchdogCallback
    from langchain_core.messages import HumanMessage
    from langgraph.graph import START, StateGraph
    from core.v9_state import MDTState
    import uuid

    class Model:
        streaming = False
    callback = LLMRequestWatchdogCallback(Model(), 30)
    builder = StateGraph(MDTState)
    def invoke(state):
        run_id = uuid.uuid4()
        callback.on_chat_model_start({}, [HumanMessage(content="sensitive patient")],
                                     run_id=run_id, metadata={"langgraph_node": "inner_sa"})
        callback.on_llm_end(SimpleNamespace(response_metadata={"token_usage": {
            "total_tokens": 9, "raw_content": "sensitive patient"}}), run_id=run_id)
        return {}
    builder.add_node("node_triage", observed_graph_node("node_triage", invoke))
    builder.add_edge(START, "node_triage")
    metrics = builder.compile().invoke({"patient_input": ""})["harness_observability"]
    assert metrics["llm_request_count"] == 1
    assert metrics["llm_requests"][0]["node_label"] == "inner_sa"
    assert metrics["llm_requests"][0]["request_text_chars"] == len("sensitive patient")
    assert metrics["llm_requests"][-1]["token_usage"]["total_tokens"] == 9
    assert "sensitive patient" not in str(metrics)


def test_retry_helper_reuses_watchdog_terminal_observation():
    import uuid
    import core.v9_orchestrator_graph as graph
    from utils.llm_factory import LLMRequestWatchdogCallback

    class Model:
        streaming = False

    callback = LLMRequestWatchdogCallback(Model(), 30)
    response = SimpleNamespace(response_metadata={"token_usage": {"total_tokens": 9}})

    def provider(payload):
        run_id = uuid.uuid4()
        callback.on_chat_model_start({}, payload, run_id=run_id,
                                     metadata={"langgraph_node": "node_triage"})
        callback.on_llm_end(response, run_id=run_id)
        return response

    builder = StateGraph(MDTState)
    builder.add_node("node_triage", observed_graph_node("node_triage", lambda state: {
        "result": graph._invoke_llm_with_retry(
            provider, [HumanMessage(content="sensitive patient")],
            node_label="node_triage").response_metadata,
    }))
    builder.add_edge(START, "node_triage")
    metrics = builder.compile().invoke({"patient_input": ""})["harness_observability"]
    assert metrics["llm_request_count"] == 1
    assert len(metrics["llm_requests"]) == 1
    assert metrics["llm_requests"][0]["request_id"]
    assert metrics["llm_requests"][0]["status"] == "complete"
    assert metrics["llm_requests"][0]["token_usage"]["total_tokens"] == 9
    assert "sensitive patient" not in str(metrics)


def test_watchdog_callbacks_in_copied_thread_context_share_physical_request():
    import contextvars
    import uuid
    from concurrent.futures import ThreadPoolExecutor
    import core.v9_orchestrator_graph as graph
    from utils.llm_factory import LLMRequestWatchdogCallback

    class Model:
        streaming = False

    callback = LLMRequestWatchdogCallback(Model(), 30)
    response = SimpleNamespace(response_metadata={"token_usage": {"total_tokens": 9}})

    def provider(payload):
        run_id = uuid.uuid4()
        with ThreadPoolExecutor(max_workers=1) as executor:
            start_context = contextvars.copy_context()
            executor.submit(
                start_context.run,
                lambda: callback.on_chat_model_start(
                    {}, payload, run_id=run_id,
                    metadata={"langgraph_node": "node_triage"}),
            ).result()
            terminal_context = contextvars.copy_context()
            executor.submit(
                terminal_context.run,
                lambda: callback.on_llm_end(response, run_id=run_id),
            ).result()
        return response

    builder = StateGraph(MDTState)
    builder.add_node("node_triage", observed_graph_node("node_triage", lambda state: {
        "result": graph._invoke_llm_with_retry(
            provider, [HumanMessage(content="sensitive patient")],
            node_label="node_triage").response_metadata,
    }))
    builder.add_edge(START, "node_triage")
    metrics = builder.compile().invoke({"patient_input": ""})["harness_observability"]
    assert metrics["llm_request_count"] == 1
    assert len(metrics["llm_requests"]) == 1
    assert not metrics["llm_requests"][0]["request_id"].startswith("helper-")
    assert metrics["llm_requests"][0]["token_usage"]["total_tokens"] == 9


@pytest.mark.parametrize("with_callback", [True, False])
def test_nested_helper_does_not_count_inner_physical_request_twice(with_callback):
    import uuid
    import core.v9_orchestrator_graph as graph
    from utils.llm_factory import LLMRequestWatchdogCallback

    class Model:
        streaming = False

    callback = LLMRequestWatchdogCallback(Model(), 30)
    response = SimpleNamespace(response_metadata={"token_usage": {"total_tokens": 9}})

    def provider(payload):
        if with_callback:
            run_id = uuid.uuid4()
            callback.on_chat_model_start({}, payload, run_id=run_id,
                                         metadata={"langgraph_node": "node_triage"})
            callback.on_llm_end(response, run_id=run_id)
        return response

    def outer(payload):
        return graph._invoke_llm_with_retry(
            provider, payload, node_label="node_triage")

    builder = StateGraph(MDTState)
    builder.add_node("node_triage", observed_graph_node("node_triage", lambda state: {
        "result": graph._invoke_llm_with_retry(
            outer, [HumanMessage(content="sensitive patient")],
            node_label="node_triage").response_metadata,
    }))
    builder.add_edge(START, "node_triage")
    metrics = builder.compile().invoke({"patient_input": ""})["harness_observability"]
    assert metrics["llm_request_count"] == 1
    assert len(metrics["llm_requests"]) == 1
    if with_callback:
        assert not metrics["llm_requests"][0]["request_id"].startswith("helper-")


def test_helper_writer_failure_cannot_replace_provider_result(monkeypatch):
    import core.harness_observability as observability
    import core.v9_orchestrator_graph as graph

    def failing_writer():
        def write(value):
            raise ValueError("synthetic helper telemetry failure")
        return write

    monkeypatch.setattr(observability, "llm_observation_writer", failing_writer)
    response = SimpleNamespace(response_metadata={"token_usage": {"total_tokens": 9}})
    builder = StateGraph(MDTState)
    builder.add_node("node_triage", observed_graph_node("node_triage", lambda state: {
        "patient_input": str(graph._invoke_llm_with_retry(
            lambda payload: response, [HumanMessage(content="sensitive patient")],
            node_label="node_triage").response_metadata["token_usage"]["total_tokens"]),
    }))
    builder.add_edge(START, "node_triage")
    state = builder.compile().invoke({"patient_input": ""})
    assert state["patient_input"] == "9"
    assert state["harness_observability"]["node_executions"]["node_triage"]["execution_count"] == 1


def test_nested_helper_can_recover_a_transient_inner_writer_failure(monkeypatch):
    import core.harness_observability as observability
    import core.v9_orchestrator_graph as graph

    actual_writer = observability.llm_observation_writer
    failed = False

    def flaky_writer():
        writer = actual_writer()
        def write(value):
            nonlocal failed
            if not failed:
                failed = True
                raise ValueError("transient inner telemetry failure")
            writer(value)
        return write

    monkeypatch.setattr(observability, "llm_observation_writer", flaky_writer)
    response = SimpleNamespace(response_metadata={"token_usage": {"total_tokens": 9}})

    def outer(payload):
        return graph._invoke_llm_with_retry(
            lambda inner_payload: response, payload, node_label="node_triage")

    builder = StateGraph(MDTState)
    builder.add_node("node_triage", observed_graph_node("node_triage", lambda state: {
        "patient_input": str(graph._invoke_llm_with_retry(
            outer, [HumanMessage(content="sensitive patient")],
            node_label="node_triage").response_metadata["token_usage"]["total_tokens"]),
    }))
    builder.add_edge(START, "node_triage")
    state = builder.compile().invoke({"patient_input": ""})
    metrics = state["harness_observability"]
    assert state["patient_input"] == "9"
    assert metrics["llm_request_count"] == 1
    assert len(metrics["llm_requests"]) == 1


@pytest.mark.parametrize("with_start,with_terminal", [
    (False, False), (True, False), (False, True), (True, True),
])
def test_watchdog_helper_combinations_count_each_physical_request_once(
        with_start, with_terminal):
    import uuid
    import core.v9_orchestrator_graph as graph
    from utils.llm_factory import LLMRequestWatchdogCallback

    class Model:
        streaming = False

    callback = LLMRequestWatchdogCallback(Model(), 30)
    response = SimpleNamespace(response_metadata={"token_usage": {"total_tokens": 9}})

    def provider(payload):
        run_id = uuid.uuid4()
        if with_start:
            callback.on_chat_model_start({}, payload, run_id=run_id,
                                         metadata={"langgraph_node": "node_triage"})
        if with_terminal:
            callback.on_llm_end(response, run_id=run_id)
        return response

    builder = StateGraph(MDTState)
    builder.add_node("node_triage", observed_graph_node("node_triage", lambda state: {
        "result": graph._invoke_llm_with_retry(
            provider, [HumanMessage(content="sensitive patient")],
            node_label="node_triage").response_metadata,
    }))
    builder.add_edge(START, "node_triage")
    metrics = builder.compile().invoke({"patient_input": ""})["harness_observability"]
    assert metrics["llm_request_count"] == 1
    assert len(metrics["llm_requests"]) == 1
    assert metrics["llm_requests"][0]["request_id"]
    assert metrics["llm_requests"][0]["status"] == "complete"
    assert metrics["llm_requests"][0]["token_usage"]["total_tokens"] == 9


def test_failed_start_observation_is_counted_by_successful_terminal(monkeypatch):
    import uuid
    import core.harness_observability as observability
    import core.v9_orchestrator_graph as graph
    from utils.llm_factory import LLMRequestWatchdogCallback

    class Model:
        streaming = False

    actual_writer = observability.llm_observation_writer

    def flaky_writer():
        writer = actual_writer()
        def write(value):
            requests = value.get("harness_observability", {}).get("llm_requests", [])
            if any(row.get("status") == "started" for row in requests):
                raise ValueError("start telemetry unavailable")
            writer(value)
        return write

    monkeypatch.setattr(observability, "llm_observation_writer", flaky_writer)
    callback = LLMRequestWatchdogCallback(Model(), 30)
    response = SimpleNamespace(response_metadata={"token_usage": {"total_tokens": 4}})

    def provider(payload):
        run_id = uuid.uuid4()
        callback.on_chat_model_start({}, payload, run_id=run_id,
                                     metadata={"langgraph_node": "node_triage"})
        callback.on_llm_end(response, run_id=run_id)
        return response

    builder = StateGraph(MDTState)
    builder.add_node("node_triage", observed_graph_node("node_triage", lambda state: {
        "result": graph._invoke_llm_with_retry(
            provider, [HumanMessage(content="sensitive patient")],
            node_label="node_triage").response_metadata,
    }))
    builder.add_edge(START, "node_triage")
    metrics = builder.compile().invoke({"patient_input": ""})["harness_observability"]
    assert metrics["llm_request_count"] == 1
    assert len(metrics["llm_requests"]) == 1
    assert metrics["llm_requests"][0]["status"] == "complete"


def test_node_exception_flushes_numeric_observability():
    import core.v9_orchestrator_graph as graph

    def failing_node(state):
        graph._invoke_llm_with_retry(
            lambda payload: SimpleNamespace(response_metadata={"token_usage": {"total_tokens": 3}}),
            [HumanMessage(content="sensitive patient")], node_label="node_triage")
        raise RuntimeError("original node failure")

    builder = StateGraph(MDTState)
    builder.add_node("node_triage", observed_graph_node("node_triage", failing_node))
    builder.add_edge(START, "node_triage")
    events = []
    with pytest.raises(RuntimeError, match="original node failure"):
        for event in builder.compile().stream({"patient_input": ""}, stream_mode="custom"):
            events.append(event)
    metrics = merge_observability(*[
        event["harness_observability"] for event in events
        if isinstance(event, dict) and set(event) == {"harness_observability"}
    ])
    assert metrics["llm_request_count"] == 1
    assert metrics["llm_requests"][0]["token_usage"]["total_tokens"] == 3
    assert metrics["node_executions"]["node_triage"]["execution_count"] == 1
    assert metrics["node_executions"]["node_triage"]["total_duration_ms"] >= 0
    assert "sensitive patient" not in str(metrics)


def test_telemetry_writer_failure_cannot_replace_original_node_exception(monkeypatch):
    def failing_node(state):
        import langgraph.config as graph_config
        def failing_writer():
            def write(value):
                raise ValueError("synthetic telemetry writer failure")
            return write
        monkeypatch.setattr(graph_config, "get_stream_writer", failing_writer)
        raise KeyError("original clinical node failure")

    builder = StateGraph(MDTState)
    builder.add_node("node_triage", observed_graph_node("node_triage", failing_node))
    builder.add_edge(START, "node_triage")
    with pytest.raises(KeyError, match="original clinical node failure"):
        builder.compile().invoke({"patient_input": ""})


def test_recovery_budget_is_numeric_public_telemetry(tmp_path):
    from core.run_artifacts import public_harness_observability
    metrics = public_harness_observability({"sa_schema_recovery_count": 1})
    assert metrics["sa_schema_recovery_count"] == 1
    path = write_execution_checks(tmp_path, "schema-metrics", {
        "run_contract_context": {"evidence_handoff_version": "1.0.0"},
        "sa_schema_recovery_count": 1,
    })
    import json
    assert json.loads(path.read_text())["harness_observability"]["sa_schema_recovery_count"] == 1


def test_real_graph_registers_observation_wrapper_for_all_model_and_gate_nodes():
    app = build_v9_mdt_graph()
    for name in ("node_triage", "node_orchestrator_review", "node_evidence_audit",
                 "node_local_pharmacy_evidence_patch", "node_gate_1"):
        assert app.nodes[name].bound.func.__name__ == name + "_observed"


def test_watchdog_prefers_specialist_identity_over_generic_inner_node():
    from utils.llm_factory import LLMRequestWatchdogCallback
    kwargs = {"metadata": {"agent_name": "primary-oncology-specialist", "langgraph_node": "model"}}
    assert LLMRequestWatchdogCallback._agent_name(kwargs) == "primary-oncology-specialist"
