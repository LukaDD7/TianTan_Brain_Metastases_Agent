"""Real graph/checkpoint integration; optional Azure-backed specialist execution."""
from copy import deepcopy
import json
import os
from pathlib import Path

import pytest
from core.v9_orchestrator_graph import build_v9_mdt_graph, call_specialist
from core.evidence_policy import validate_context
from skills_sa.oncology_pharmacy_sa.scripts.review_contract import source_context
from skills_sa.oncology_pharmacy_sa.tests.fixtures import records
from utils.llm_factory import get_subagent_client_langchain


def test_real_graph_sqlite_reuses_current_review_and_persists_validation(tmp_path):
    app = build_v9_mdt_graph(str(tmp_path / "graph.db"))
    cfg = {"configurable": {"thread_id": "test"}}
    rows = records(patient_input="synthetic")
    context = validate_context({"pharmacy_review_v1": True, "receipt_run_id": "test"})
    app.update_state(cfg, {"run_contract_context": context, "patient_input": "synthetic",
                          "stage_1_agents": ["primary-oncology-specialist"], "stage_2_agents": [],
                          "sa_outputs": rows, "evidence_receipts": [], "sa_revision_count": 0}, as_node="aggregate_stage_2")
    result = app.invoke(None, config=cfg, interrupt_before=["node_orchestrator_sa_preflight_review"])
    assert result["workflow_validation"]["status"] == "clear"
    assert len(result["sa_outputs"]) == 2
    assert app.get_state(cfg).next == ("node_orchestrator_sa_preflight_review",)
    # A new latest upstream revision reaches the pharmacy refresh node; it
    # cannot silently reuse the checkpointed review of revision zero.
    changed = deepcopy(rows[0]); changed.update(output_id="test/primary/1", source_revision=1)
    app.update_state(cfg, {"sa_outputs": [changed]}, as_node="aggregate_stage_2")
    app.invoke(None, config=cfg, interrupt_before=["node_pharmacy_review"])
    assert app.get_state(cfg).next == ("node_pharmacy_review",)
    assert (tmp_path / "graph.db").stat().st_size > 0


@pytest.mark.skipif(os.getenv("RUN_LIVE_PHARMACY") != "1", reason="explicit live Azure execution required")
def test_real_azure_pharmacy_returns_bound_structured_review(tmp_path):
    # This is a synthetic engineering patient, not a clinical efficacy test.
    import config
    assert config.SUBAGENT_API_KEY, "live test requires configured Azure credentials"
    client = get_subagent_client_langchain()
    assert client is not None
    directory = Path(os.getenv("PHARMACY_LIVE_TEST_DIR", str(tmp_path / "live")))
    directory.mkdir(parents=True, exist_ok=True)
    patient = "合成工程测试患者，无已确认原发肿瘤、无任何药物或检验记录，未提出系统治疗方案。不得给出具体治疗或剂量。"
    expected = source_context([], patient)
    context = validate_context({"pharmacy_review_v1": True, "receipt_run_id": "pharmacy-live-engineering"})
    result = call_specialist({"agent_name": "oncology-pharmacy-specialist",
        "patient_input": patient, "review_context_sha256": expected["source_context_sha256"],
        "clinical_context": json.dumps(expected, ensure_ascii=False), "evidence_receipts": [],
        "run_contract_context": context}, {"configurable": {"thread_id": "pharmacy-live-engineering", "trace_run_dir": str(directory)}})
    record = result["sa_outputs"][0]
    (directory / "agent_record.json").write_text(json.dumps(record, ensure_ascii=False, indent=2))
    assert record["status"] == "success", record.get("error_type")
    assert record["output"]["pharmacy_assessment"]["source_context_sha256"] == expected["source_context_sha256"]
    assert record["output"]["pharmacy_assessment"]["option_reviews"] == []
    assert record["response_model_ids"]
    revised_patient = patient + "\n新增原始字段：既往史明确否认药物过敏史。"
    revised_context = source_context([], revised_patient)
    revision = call_specialist({"agent_name": "oncology-pharmacy-specialist", "is_revision": True,
        "source_revision": 1, "patient_input": revised_patient,
        "review_context_sha256": revised_context["source_context_sha256"], "review_option_ids": [],
        "clinical_context": json.dumps(revised_context, ensure_ascii=False),
        "revision_context": json.dumps(revised_context, ensure_ascii=False),
        "revision_reason": "Input record changed. Recheck seven fact categories and return a new review. Still no drug plan; do not invent therapy.",
        "evidence_receipts": result.get("evidence_receipts", []), "run_contract_context": context},
        {"configurable": {"thread_id": "pharmacy-live-engineering", "trace_run_dir": str(directory)}})
    revised = revision["sa_outputs"][0]
    (directory / "agent_record_revision1.json").write_text(json.dumps(revised, ensure_ascii=False, indent=2))
    assert revised["status"] == "success", revised.get("error_message")
    assert revised["extraction_method"] == "tool_calls"
    assert revised["review_context_sha256"] != record["review_context_sha256"]
    assert revised["output"]["pharmacy_assessment"]["source_context_sha256"] == revised_context["source_context_sha256"]
