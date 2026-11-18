"""Numeric harness telemetry cannot leak clinical text or change graph semantics."""
from types import SimpleNamespace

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
