"""One bounded live probe: local evidence repair and independent exact review.

No patient data or external evidence API is used. The two real LLM calls are
bounded to an evidence-handle patch and a separate submitted-output review.
Synthetic records remain research-only and are never treated as clinical proof.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess

from langgraph.graph import END, START, StateGraph
from langchain_core.messages import AIMessage, ToolMessage

from core.evidence_policy import evidence_context, validate_context
from core.evidence_receipts import ReceiptStore
from core.harness_observability import observed_graph_node
from core.revision_tracking import apply_audit_resolutions
from core.revision_review import submitted_tasks
from core.run_artifacts import write_execution_checks
from core.trace_recorder import get_sa_checkpointer
from core.v9_orchestrator_graph import (
    PHARMACY_AGENT, node_local_pharmacy_evidence_patch,
    node_orchestrator_sa_preflight_review, node_pharmacy_review,
    node_submitted_revision_review, node_workflow_validation,
    route_after_orchestrator_sa_preflight_review,
    route_after_submitted_revision_review, route_after_workflow_validation,
)
from core.v9_state import MDTState
from skills.evidence_reliability.scripts.handoff import receipt_handle
from skills_sa.oncology_pharmacy_sa.scripts.review_contract import (
    FACT_PARAMETERS, source_context,
)
from tests.unit.test_local_pharmacy_patch import fixture


def live_probe(output_dir, thread_id):
    context, store, read, record = fixture()
    context = validate_context(context)
    record["output_id"] = f"{thread_id}/{PHARMACY_AGENT}/3"
    assessment = record["output"]["pharmacy_assessment"]
    assessment.update(option_reviews=[{
        "source_option_id": "option-1", "status": "unresolved",
        "assessment": "Synthetic engineering fixture; no clinical conclusion.",
        "limitations": "Not a patient assessment.",
    }], evidence_support_matrix=[{
        "clinical_question": "Synthetic execution-only binding",
        "option_ids": ["option-1"], "component_names": [],
        "evidence_ids": ["ph_1"], "support": "uncertain",
        "patient_applicability": "No patient applicability in this fixture",
        "limitations_and_next_step": "Only test evidence identity repair",
    }])
    for fact in assessment["fact_checks"]:
        if fact["parameter"] == "current_medications":
            fact["source_quote"] = "synthetic"
        elif fact["parameter"] in {"neutrophils", "platelets"}:
            fact["status"] = "needs_recent_value"
    primary = {"agent": "primary-oncology-specialist", "output_id": f"{thread_id}/primary/0",
               "source_revision": 0, "status": "success", "extraction_method": "structured_response",
               "output": {"systemic_assessment": {"systemic_options": [{
                   "option_id": "option-1", "components": []}]}}}
    context["receipt_run_id"] = thread_id
    for row in store.rows():
        # Rebuild all physical receipts under the fresh, isolated thread scope.
        store.scope_id = f"{thread_id}/{PHARMACY_AGENT}"
        break
    rebuilt = ReceiptStore(context, f"{thread_id}/{PHARMACY_AGENT}")
    source_body = json.loads(next(row for row in store.rows()
                                  if row["tool_name"] == "pharmacy_label_lookup")["result_json"])
    source = rebuilt.record("pharmacy_label_lookup", {"drug_name": "synthetic"}, source_body)
    from core.evidence_receipts import _fetch_v1
    _fetch_v1(rebuilt, context, receipt_handle(source) + ":section:warnings_precautions",
              0, 6000, "")
    read = next(row for row in rebuilt.rows() if row["tool_name"] == "fetch_evidence_receipt")
    messages = [AIMessage(content="", tool_calls=[{
        "id": "probe-read-1", "name": "fetch_evidence_receipt",
        "args": {"receipt_id": receipt_handle(source) + ":section:warnings_precautions",
                 "offset": 0, "max_chars": 6000},
    }]), ToolMessage(content=next(row["result_json"] for row in rebuilt.rows()
                                  if row["receipt_id"] == read["receipt_id"]),
                    name="fetch_evidence_receipt", tool_call_id="probe-read-1")]
    checkpointer = get_sa_checkpointer(PHARMACY_AGENT, output_dir)
    checkpointer.setup()
    config = {"configurable": {"thread_id": f"{thread_id}/{PHARMACY_AGENT}",
                               "checkpoint_ns": "", "checkpoint_id": "probe-read-checkpoint"}}
    checkpointer.put(config, {
        "id": "probe-read-checkpoint", "channel_values": {"messages": messages},
        "channel_versions": {"messages": "1"}, "versions_seen": {},
        "pending_sends": [], "updated_channels": ["messages"],
    }, {"source": "synthetic_probe", "step": 0, "parents": {}}, {})
    source_hash = source_context([primary, record], "synthetic")["source_context_sha256"]
    record["review_context_sha256"] = source_hash
    assessment["source_context_sha256"] = source_hash
    record["binding_findings"] = [{
        "claim_id": "ph_1", "reason": "unknown_or_ambiguous_run_handle",
        "source_handle": "Eunknown", "recovery": "Read exact receipt",
    }]
    ledger = {f"{PHARMACY_AGENT}:binding_ph_1": {
        "owner": PHARMACY_AGENT, "finding_id": "binding_ph_1",
        "target_field": "ph_1", "status": "pending",
        "baseline_revision": record["source_revision"],
        "baseline_output_id": record["output_id"],
        "required_action": "Use a valid executed evidence handle",
        "description": "Synthetic evidence handle is invalid",
        "acceptance_checks": [{"kind": "bound_claims", "path": "", "claim_ids": ["ph_1"]}],
    }}
    builder = StateGraph(MDTState)
    for name, node in (
        ("node_pharmacy_review", node_pharmacy_review),
        ("node_workflow_validation", node_workflow_validation),
        ("node_orchestrator_sa_preflight_review", node_orchestrator_sa_preflight_review),
        ("node_local_pharmacy_evidence_patch", node_local_pharmacy_evidence_patch),
        ("node_submitted_revision_review", node_submitted_revision_review),
    ):
        builder.add_node(name, observed_graph_node(name, node))
    builder.add_node("finish", lambda state: {"messages": []})
    builder.add_edge(START, "node_workflow_validation")
    builder.add_edge("node_pharmacy_review", "node_workflow_validation")
    builder.add_conditional_edges("node_workflow_validation", route_after_workflow_validation,
                                  ["node_orchestrator_sa_preflight_review", "node_submitted_revision_review"])
    builder.add_conditional_edges("node_orchestrator_sa_preflight_review",
                                  route_after_orchestrator_sa_preflight_review,
                                  {"node_local_pharmacy_evidence_patch": "node_local_pharmacy_evidence_patch",
                                   "node_cross_validate": "finish", "node_conflict_calculate": "finish",
                                   "node_prepare_sa_revisions": END, END: END})
    builder.add_edge("finish", END)
    builder.add_edge("node_local_pharmacy_evidence_patch", "node_workflow_validation")
    builder.add_conditional_edges("node_submitted_revision_review", route_after_submitted_revision_review,
                                  {"node_pharmacy_review": "node_pharmacy_review",
                                   "node_prepare_quality_repair": "finish", END: END})
    app = builder.compile()
    initial = {
        "patient_input": "synthetic", "run_contract_context": context,
        "sa_outputs": [primary, record], "sa_revision_tasks": ledger,
        "evidence_receipts": rebuilt.rows(), "workflow_validation": {"findings": []},
        "sa_revision_count": 0, "sa_preflight_revision_count": 0,
    }
    with evidence_context(context):
        result = app.invoke(initial, {"configurable": {"thread_id": thread_id,
                                                       "trace_run_dir": output_dir},
                                      "recursion_limit": 14})
    path = write_execution_checks(output_dir, thread_id, result)
    latest = {row["agent"]: row for row in result["sa_outputs"]}
    patched = latest[PHARMACY_AGENT]
    summary = {
        "probe": "bounded_live_local_patch_and_exact_review",
        "research_only": True,
        "source": "fully_synthetic_no_patient_data",
        "thread_id": thread_id,
        "model_route": "runtime configured SA model",
        "pharmacy_output_id": patched["output_id"],
        "local_evidence_patch": patched.get("local_evidence_patch"),
        "binding_findings": patched.get("binding_findings"),
        "workflow_status": result.get("workflow_validation", {}).get("status"),
        "review_status": (result.get("audit_result") or {}).get(
            "submitted_revision_review", {}).get("status"),
        "task_status": result["sa_revision_tasks"][f"{PHARMACY_AGENT}:binding_ph_1"]["status"],
        "review_verdict": (result.get("audit_result") or {}).get(
            "submitted_revision_review", {}).get("revision_resolutions"),
        "terminal_execution_reasons": json.loads(Path(path).read_text())["execution_reasons"],
        "checks_path": str(path),
        "untouched_fact_checks_preserved": patched["output"]["pharmacy_assessment"]["fact_checks"] == [
            {**row, "observed_at": None} for row in assessment["fact_checks"]],
    }
    return summary, result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--thread-id", required=True)
    args = parser.parse_args()
    Path(args.output_dir).mkdir(parents=True, exist_ok=True)
    summary, _ = live_probe(args.output_dir, args.thread_id)
    summary["git_head"] = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    summary["working_tree_contains_uncommitted_harness_changes"] = True
    summary["completed_at"] = datetime.now(timezone.utc).isoformat()
    from utils.llm_factory import model_route_snapshot
    summary["model_route"] = model_route_snapshot()
    output = Path(args.output_dir) / f"{args.thread_id}_probe_summary.json"
    output.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
