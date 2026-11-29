"""Bounded live Case17 pharmacy patch and independent exact-output review.

Only the saved pharmacy Output, unresolved local tasks and existing receipts are
used. No triage, other SA, pharmacy DeepAgent, evidence retrieval or report run.
Unresolved clinical findings remain unresolved; no automatic approval is made.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess

from core.evidence_policy import build_fingerprint, evidence_context
from core.evidence_receipts import ReceiptStore
from core.local_pharmacy_patch import (
    complete_label_section_reads, eligible_pharmacy_patch_task, pharmacy_patch_prompt,
    PharmacyEvidencePatch,
)
from core.revision_review import review_submitted_revisions, submitted_review_audit_update
from core.revision_tracking import open_tasks
from core.run_artifacts import write_execution_checks
from core.schema_recovery import schema_repair_recovery_allows
from core.v9_orchestrator_graph import (
    PHARMACY_AGENT, _invoke_llm_with_retry, _latest_sa_outputs,
    _sa_revision_budget_allows, get_sa_config,
    node_local_pharmacy_evidence_patch, node_orchestrator_sa_preflight_review,
    node_prepare_quality_repair, node_prepare_sa_revisions,
    node_submitted_revision_review, node_workflow_validation,
    route_after_orchestrator_sa_preflight_review,
    route_after_submitted_revision_review, route_after_workflow_validation,
)
from scripts.replay_pharmacy_projection import read_saved_state
from utils.llm_factory import get_subagent_client_langchain


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", default="synthetic/harness_live_case17_20261118_r1")
    parser.add_argument("--source-thread", default="harness-live-case17-20261118-r1")
    parser.add_argument("--run-dir", required=True)
    parser.add_argument("--thread-id", required=True)
    parser.add_argument("--task-id", default=None)
    parser.add_argument("--max-patch-calls", type=int, default=4)
    args = parser.parse_args()
    source = Path(args.source_dir).resolve()
    target = Path(args.run_dir).resolve()
    if target.exists():
        parser.error("Run directory already exists; choose a new one")
    target.mkdir(parents=True)
    state = deepcopy(read_saved_state(source / "session.db", args.source_thread))
    context = state["run_contract_context"]
    context["source_hashes"] = build_fingerprint(Path(__file__).resolve().parents[1])
    context["_receipt_store"] = ReceiptStore(
        context, f"{args.source_thread}/{PHARMACY_AGENT}", state.get("evidence_receipts") or [])
    state["run_contract_context"] = context
    record = next(row for row in _latest_sa_outputs(state["sa_outputs"])
                  if row.get("agent") == PHARMACY_AGENT)
    # The independent pharmacy read chain must stay within the pharmacy scope.
    # Other specialists' handles remain immutable history, never patch targets.
    record = deepcopy(record)
    record["binding_findings"] = []
    from core.evidence_receipts import bind_claim_receipts
    with evidence_context(context):
        record["binding_findings"] = bind_claim_receipts(
            record["output"]["pharmacy_citations"], state["evidence_receipts"], context)
    local = [(key, task) for key, task in (state.get("sa_revision_tasks") or {}).items()
             if task.get("status") != "resolved"
             and eligible_pharmacy_patch_task(task, record)]
    reviewed = [task for _, task in local
                if (task.get("clinical_review") or {}).get("status") == "unresolved"]
    def actionable(task):
        if eligible_pharmacy_patch_task(task, record) != "evidence_handle":
            return True
        claim_id = task.get("target_field")
        return sum(claim.get("claim_id") == claim_id
                   for claims in record["output"].values() if isinstance(claims, list)
                   for claim in claims if isinstance(claim, dict)) == 1
    reviewed = [task for task in reviewed if actionable(task)]
    if args.task_id:
        reviewed = [task for task in reviewed if task["finding_id"] == args.task_id]
    selected = reviewed or [task for _, task in local]
    if not selected:
        parser.error("No local pharmacy task is available")
    selected = selected[:args.max_patch_calls]
    if args.task_id and not reviewed:
        parser.error(f"Requested task is not locally actionable: {args.task_id}")
    if args.max_patch_calls == 1 and not args.task_id:
        selected = [next((task for task in selected
                          if eligible_pharmacy_patch_task(task, record) == "source_quote"), selected[0])]
    selected = sorted(selected, key=lambda task: (
        eligible_pharmacy_patch_task(task, record) != "source_quote",
        task.get("finding_id") or ""))
    summary = {
        "probe": "case17_saved_pharmacy_local_patch_and_exact_review",
        "source_thread_id": args.source_thread,
        "thread_id": args.thread_id,
        "source_session_read_only": True,
        "new_full_case": False,
        "new_triage_or_other_sa": False,
        "new_pharmacy_deepagent_or_evidence_retrieval": False,
        "clinical_approval": False,
        "started_at_utc": datetime.now(timezone.utc).isoformat(),
        "source_fingerprint": hashlib.sha256(json.dumps(
            context["source_hashes"], sort_keys=True).encode()).hexdigest(),
        "tracked_working_tree_clean": False,
        "selected_tasks": [{
            "finding_id": task["finding_id"], "target_field": task.get("target_field"),
            "kind": eligible_pharmacy_patch_task(task, record),
            "review_status": (task.get("clinical_review") or {}).get("status"),
        } for task in selected],
        "attempts": [],
    }
    # No graph resume: only local task state and immutable source receipts are
    # projected into the isolated subprocess's new probe thread.
    for index, task in enumerate(selected):
        with evidence_context(context):
            continuation_receipts = []
            if eligible_pharmacy_patch_task(task, record) == "evidence_handle":
                continuation_receipts = complete_label_section_reads(
                    context["_receipt_store"], context,
                    [claim for claims in record["output"].values() if isinstance(claims, list)
                     for claim in claims if isinstance(claim, dict)
                     and claim.get("claim_id") == task.get("target_field")])
                state["evidence_receipts"] = context["_receipt_store"].rows()
            kind, prompt = pharmacy_patch_prompt(
                task, record, state.get("patient_input", ""),
                state.get("evidence_receipts") or [])
            started = datetime.now(timezone.utc)
            attempt = {
                "finding_id": task["finding_id"], "kind": kind,
                "prompt_chars": len(prompt),
                "started_at_utc": started.isoformat(),
            }
            try:
                model = get_subagent_client_langchain().with_structured_output(PharmacyEvidencePatch)
                patch = _invoke_llm_with_retry(model.invoke, [
                    {"role": "system", "content": (
                        "You repair one execution-owned pharmacy evidence identity, not a treatment plan. "
                        "Read actual supplied evidence only. Return exactly the requested local patch; "
                        "never invent handles, evidence, patient values or clinical judgments.")},
                    {"role": "human", "content": prompt},
                ], node_label="local_pharmacy_probe")
                updated = __import__("core.local_pharmacy_patch", fromlist=[
                    "apply_pharmacy_evidence_patch"]).apply_pharmacy_evidence_patch(
                        record, task, patch.model_dump(), state["patient_input"],
                        state["evidence_receipts"], context)
                attempt.update(status="patched", patch=patch.model_dump(),
                               continuation_receipt_count=len(continuation_receipts),
                               binding_findings=updated["binding_findings"],
                               output_id=updated["output_id"])
                record = updated
                state["sa_outputs"] = [*state["sa_outputs"], updated]
                # Re-evaluate the new exact Output, preserving every other
                # finding and its previous independent review history.
                from core.revision_tracking import evaluate_tasks
                state["sa_revision_tasks"] = evaluate_tasks(
                    state["sa_revision_tasks"], _latest_sa_outputs(state["sa_outputs"]))
            except Exception as exc:
                attempt.update(status="failed", error_type=type(exc).__name__,
                               error_message=str(exc))
            attempt["ended_at_utc"] = datetime.now(timezone.utc).isoformat()
            summary["attempts"].append(attempt)
            (target / "progress.json").write_text(
                json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
            if attempt["status"] != "patched":
                break
    # Review only this probe's exact submissions; unrelated historical open
    # findings stay open in the saved case and are not silently dropped here.
    selected_ids = {task["finding_id"] for task in selected}
    state["sa_revision_tasks"] = {
        key: task for key, task in state["sa_revision_tasks"].items()
        if task.get("finding_id") in selected_ids}
    with evidence_context(context):
        validation = node_workflow_validation(state)
        state.update(validation)
    awaiting = [task for task in open_tasks(state["sa_revision_tasks"], PHARMACY_AGENT)
                if task.get("status") == "awaiting_clinical_review"]
    review = {"status": "not_required"}
    if awaiting:
        with evidence_context(context):
            review = review_submitted_revisions(
                state, auditor_config=get_sa_config("evidence-auditor", resolve_model=True),
                invoke=_invoke_llm_with_retry,
                previous_receipts=(state.get("audit_result") or {}).get(
                    "submitted_revision_request_receipts"),
                transport_classifier=lambda exc: False)
        state["audit_result"] = submitted_review_audit_update(
            state.get("audit_result"), review)
        state["sa_revision_tasks"] = state["audit_result"]["sa_revision_tasks"]
    summary.update({
        "workflow_validation": state.get("workflow_validation"),
        "awaiting_review_count": len(awaiting),
        "review_status": review.get("status"),
        "review_errors": review.get("errors") or [],
        "resolutions": review.get("revision_resolutions") or [],
        "task_statuses": {key: task.get("status")
                          for key, task in (state.get("sa_revision_tasks") or {}).items()},
        "source_unchanged": hashlib.sha256((source / "session.db").read_bytes()).hexdigest(),
        "completed_at_utc": datetime.now(timezone.utc).isoformat(),
    })
    summary["output_id"] = record["output_id"]
    state["run_contract_context"] = {**context, "evidence_handoff_version": "1.0.0"}
    write_execution_checks(target, args.thread_id, state)
    (target / "review_receipt.json").write_text(json.dumps({
        "output": record["output"], "binding_findings": record["binding_findings"],
        "independent_review": review,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    (target / "probe_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: value for key, value in summary.items()
                      if key not in {"workflow_validation", "task_statuses"}},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
