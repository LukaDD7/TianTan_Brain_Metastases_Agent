"""Bounded live replay of the saved Case21 primary-oncology rejected Output.

The source SQLite files are read-only. A copied SA checkpoint is used under a
new thread/trace, with no evidence retrieval, no graph resume and no clinical
approval shortcut. One real structured repair is followed by mechanical
admission and one independent exact-output review.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import subprocess

from core.evidence_policy import build_fingerprint, evidence_context, validate_context
from core.evidence_receipts import bind_claim_receipts
from core.revision_review import review_submitted_revisions
from core.revision_tracking import open_tasks
from core.run_artifacts import write_execution_checks
from core.schema_repair import schema_repair_checkpoint_context, serialized_schema_repair_context
from core.trace_recorder import get_sa_checkpointer
from core.v9_orchestrator_graph import (
    _invoke_llm_with_retry, call_specialist, dispatch_sa_revisions, get_sa_config,
    node_orchestrator_failure_arbitration, node_prepare_sa_revisions,
    node_sa_completion_gate,
)
from scripts.replay_pharmacy_projection import read_saved_state


def source_receipt():
    hashes = build_fingerprint(Path(__file__).resolve().parents[1])
    return {
        "git_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "tracked_working_tree_clean": not subprocess.check_output(
            ["git", "status", "--porcelain", "--untracked-files=no"], text=True).strip(),
        "source_hashes": hashes,
        "working_tree_fingerprint": hashlib.sha256(json.dumps(
            hashes, sort_keys=True).encode()).hexdigest(),
    }


def latest_by_agent(rows):
    latest = {}
    for row in rows or []:
        latest[row.get("agent")] = row
    return latest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", required=True, help="New isolated output directory")
    parser.add_argument("--thread-id", required=True)
    parser.add_argument("--source-dir", default="synthetic/harness_case21_worktree_20261116")
    parser.add_argument("--source-thread", default="harness-case21-worktree-20261116-r1")
    args = parser.parse_args()
    source = Path(args.source_dir).resolve()
    target = Path(args.run_dir).resolve()
    if target.exists():
        parser.error("Run directory already exists; preserve it and choose a new directory")
    target.mkdir(parents=True)
    agent = "primary-oncology-specialist"
    # New run ID and copied SA checkpoint: the original trace is never modified.
    trace_dir = target / "traces"
    (trace_dir / "sa_traces").mkdir(parents=True)
    copied_db = trace_dir / "sa_traces" / "primary_oncology_specialist.db"
    source_db = source / "traces" / "sa_traces" / "primary_oncology_specialist.db"
    shutil.copy2(source_db, copied_db)
    for suffix in ("-wal", "-shm"):
        sidecar = source_db.with_name(source_db.name + suffix)
        if sidecar.exists():
            shutil.copy2(sidecar, copied_db.with_name(copied_db.name + suffix))
    import sqlite3
    with sqlite3.connect(copied_db) as connection:
        source_sa_thread = f"{args.source_thread}/{agent}"
        target_sa_thread = f"{args.thread_id}/{agent}"
        for table in ("checkpoints", "writes"):
            connection.execute(
                f"UPDATE {table} SET thread_id=? WHERE thread_id=?",
                (target_sa_thread, source_sa_thread))
        connection.commit()
    get_sa_checkpointer(agent, str(trace_dir))

    state = deepcopy(read_saved_state(
        source / "session.db", args.source_thread))
    saved_context = state["run_contract_context"]
    context = validate_context(deepcopy(saved_context))
    # Receipt identity includes its original execution run. Re-key only this
    # probe's copied checkpoint, not the immutable clinical evidence provenance.
    # call_specialist re-anchors its store to the fresh probe thread below.
    context["source_hashes"] = build_fingerprint(Path(__file__).resolve().parents[1])
    # Fingerprint preservation here is explicit probe provenance, not an
    # assertion that an old graph checkpoint is compatible for resumption.
    state["run_contract_context"] = context
    state["sa_schema_recovery_count"] = 0
    # This stale LLM arbitration request is discarded; current deterministic
    # routing recomputes only the formal execution defect from saved outputs.
    state["sa_revision_requests"] = []
    state["failure_arbitration_decision"] = None
    before_hashes = {
        name: hashlib.sha256(path.read_bytes()).hexdigest()
        for name, path in (("source_session", source / "session.db"),
                           ("source_sa", source_db))
    }
    decision = node_orchestrator_failure_arbitration(state)
    state.update(decision)
    if decision["failure_arbitration_decision"]["action"] != "revise_sa":
        raise RuntimeError("Saved Case21 did not admit the bounded formal repair")
    prepared = node_prepare_sa_revisions(state)
    state.update(prepared)
    send = dispatch_sa_revisions(state)[0]
    worker = send.arg
    worker["run_contract_context"] = {**context, "receipt_run_id": args.thread_id}
    worker["evidence_receipts"] = deepcopy(state.get("evidence_receipts") or [])
    config = {"configurable": {"thread_id": args.thread_id,
                               "trace_run_dir": str(trace_dir)}}
    from langgraph.graph import StateGraph, START, END
    from core.v9_state import AgentCallState
    from core.harness_observability import observed_graph_node, merge_observability
    builder = StateGraph(AgentCallState)
    typed = {}
    def execute_once(state, config=None):
        result = call_specialist(state, config)
        typed.update(result)
        return result
    builder.add_node("repair", observed_graph_node("live_schema_repair", execute_once))
    builder.add_edge(START, "repair")
    builder.add_edge("repair", END)
    telemetry = []
    for event in builder.compile().stream(worker, config, stream_mode="custom"):
        if isinstance(event, dict) and "harness_observability" in event:
            telemetry.append(event["harness_observability"])
    state["sa_outputs"] = [*(state.get("sa_outputs") or []), *typed.get("sa_outputs", [])]
    if typed.get("evidence_receipts"):
        state["evidence_receipts"] = [
            *(state.get("evidence_receipts") or []), *typed["evidence_receipts"]]
    state["harness_observability"] = merge_observability(*telemetry)
    gate = node_sa_completion_gate(state)
    state.update(gate)
    latest = latest_by_agent(state["sa_outputs"])[agent]
    if not latest.get("output_id"):
        raise RuntimeError("Specialist did not return an Output execution record")
    output = latest.get("output") or {}
    mechanical = {
        "schema_valid": latest.get("status") == "success" and not latest.get("error_type"),
        "sa_completion_passed": state.get("sa_completion_passed"),
        "error_type": latest.get("error_type"),
        "error_message": latest.get("error_message"),
        "extraction_method": latest.get("extraction_method"),
        "path": latest.get("path"),
        "cns_penetrance_preserved_unknown": output.get("cns_penetrance_level") is None,
    }
    binding_findings = []
    if mechanical["schema_valid"]:
        binding_findings = bind_claim_receipts(
            output.get("oncology_citations") or [],
            state.get("evidence_receipts") or [], context)
        # The schema checker does not itself perform exact physical binding.
        latest["binding_findings"] = binding_findings
        state = {**state, "sa_outputs": state["sa_outputs"]}
        state.update(node_sa_completion_gate(state))
    review = {"status": "not_required"}
    tasks = open_tasks(state.get("sa_revision_tasks"), agent)
    awaiting = [task for task in tasks if task.get("status") == "awaiting_clinical_review"]
    if mechanical["schema_valid"] and not binding_findings and awaiting:
        with evidence_context(context):
            review = review_submitted_revisions(
                state, auditor_config=get_sa_config("evidence-auditor", resolve_model=True),
                invoke=_invoke_llm_with_retry,
                transport_classifier=lambda exc: False)
        state["audit_result"] = {"submitted_revision_review": review}
    else:
        review = {"status": "not_executed_mechanical_or_binding_failure"}
    metrics = state.get("harness_observability") or {}
    requests = [{
        key: row.get(key) for key in (
            "node_label", "request_text_chars", "duration_ms", "status", "error_type", "token_usage")
    } for row in metrics.get("llm_requests") or []]
    summary = {
        "probe": "case21_saved_rejected_output_live_schema_repair",
        "research_only": True,
        "thread_id": args.thread_id,
        "source_thread_id": args.source_thread,
        "source_files_read_only": True,
        "source_file_hashes_before": before_hashes,
        "checkpoint_graph_resumed": False,
        "new_deepagent_execution": False,
        "new_evidence_retrieval": False,
        "source": source_receipt(),
        "repair_context_chars": None,
        "mechanical": mechanical,
        "binding_finding_count": len(binding_findings),
        "awaiting_review_count": len(awaiting),
        "independent_review_status": review.get("status"),
        "independent_review_errors": review.get("errors") or [],
        "revision_resolutions": review.get("revision_resolutions") or [],
        "schema_recovery_count": state.get("sa_schema_recovery_count"),
        "observed_request_count": metrics.get("llm_request_count") or 0,
        "observed_requests": requests,
        "final_report_present": False,
        "case21_full_workflow_validated": False,
        "clinical_approval": False,
    }
    # This context is already bounded; only its character count is exported.
    saver = get_sa_checkpointer(agent, str(trace_dir))
    checkpoint = saver.get_tuple({"configurable": {
        "thread_id": f"{args.thread_id}/{agent}"}})
    messages = (checkpoint.checkpoint.get("channel_values") or {}).get("messages") or []
    repair_context = schema_repair_checkpoint_context(messages, "PrimaryOncologyOutputV2")
    summary["repair_context_chars"] = len(serialized_schema_repair_context(repair_context))
    summary["repair_feedback_chars"] = sum(map(len, repair_context["recent_checkpoint_messages"]))
    summary["source_file_hashes_after"] = {
        name: hashlib.sha256(path.read_bytes()).hexdigest()
        for name, path in (("source_session", source / "session.db"),
                           ("source_sa", source_db))
    }
    summary["source_files_unchanged"] = summary["source_file_hashes_before"] == summary["source_file_hashes_after"]
    state["run_contract_context"] = {**context, "evidence_handoff_version": "1.0.0"}
    write_execution_checks(trace_dir, args.thread_id, state)
    summary_path = target / "probe_summary.json"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    # Keep the full independently reviewed Output and review verdicts for audit;
    # the summary remains numeric/status metadata without clinical prompt text.
    (target / "review_receipt.json").write_text(json.dumps({
        "output_id": latest.get("output_id"), "source_revision": latest.get("source_revision"),
        "output": output, "binding_findings": binding_findings,
        "independent_review": review,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: value for key, value in summary.items()
                      if key not in {"source", "source_file_hashes_before", "source_file_hashes_after"}},
                     ensure_ascii=False, indent=2))
    print(f"Probe summary: {summary_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
