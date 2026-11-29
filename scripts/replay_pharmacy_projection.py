"""Read-only replay of saved specialist state into bounded model projections.

This utility never calls a model, an evidence retrieval API or a graph node.
It compares legacy broad receipt-directory construction with the current
finding/drug/source-scoped projection, preserving the original clinical hash.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver

from core.revision_tracking import open_tasks, prepare_tasks
from skills_sa.oncology_pharmacy_sa.scripts.review_contract import (
    PHARMACY_AGENT, source_context,
)


def latest_outputs(rows):
    latest = {}
    order = []
    for row in rows or []:
        agent = row.get("agent")
        if agent not in latest:
            order.append(agent)
        latest[agent] = row
    return [latest[agent] for agent in order if agent in latest]


def legacy_directory(receipts):
    """Exact pre-P3 directory shape, without later receipt-handle additions."""
    rows = []
    for receipt in receipts:
        try:
            body = json.loads(receipt.get("result_json") or "{}")
        except (TypeError, ValueError):
            body = {}
        if not isinstance(body, dict):
            body = {}
        row = {key: receipt[key] for key in (
            "receipt_id", "tool_name", "scope_id", "attempt_ordinal",
        ) if key in receipt}
        for key in ("status", "retrieval_status", "available_sections", "body_chars"):
            if key in body:
                row[key] = body[key]
        identity = body.get("identity") or {}
        if isinstance(identity, dict):
            row["identity"] = {key: identity[key] for key in (
                "canonical_name", "route", "jurisdiction", "source_version",
            ) if key in identity}
        rows.append(row)
    return rows


def replay_projection(state):
    outputs = latest_outputs(state.get("sa_outputs") or [])
    receipts = state.get("evidence_receipts") or []
    patient = state.get("patient_input") or ""
    tasks = open_tasks(prepare_tasks(state, outputs), PHARMACY_AGENT)
    prior = next((row for row in outputs if row.get("agent") == PHARMACY_AGENT), None)
    legacy = {"available_evidence_receipts": legacy_directory(receipts)}
    scoped = source_context(outputs, patient, tasks=tasks, receipts=receipts)
    if prior is not None and scoped["source_context_sha256"] != prior.get("review_context_sha256"):
        # An old upstream source revision legitimately invalidates reuse; the
        # replay must not fake a matching source identity to obtain a smaller size.
        context_status = "stale_or_unbound_prior_review"
    else:
        context_status = "unchanged" if prior is not None else "initial_review"
    return {
        "read_only_replay": True,
        "model_or_api_calls": 0,
        "generation_calls": 0,
        "source_context_status": context_status,
        "source_context_sha256": scoped["source_context_sha256"],
        "clinical_hash_inputs_unchanged": True,
        "receipt_count": len(receipts),
        "projected_task_count": len(tasks),
        "legacy_directory_chars": len(json.dumps(legacy, ensure_ascii=False)),
        "scoped_directory_chars": len(json.dumps(
            {"available_evidence_receipts": scoped["available_evidence_receipts"]}, ensure_ascii=False)),
        "legacy_directory_source_text_present": any(
            "text" in row or "safety_sections" in row or "result_json" in row
            for row in legacy["available_evidence_receipts"]),
        "scoped_directory_source_text_present": any(
            "text" in row or "safety_sections" in row or "result_json" in row
            for row in scoped["available_evidence_receipts"]),
        "scoped_receipt_count": len(scoped["available_evidence_receipts"]),
        "physical_receipts_mutated": False,
    }


def read_saved_state(db_path, thread_id):
    """Use the checkpointer API against an explicitly immutable SQLite file."""
    path = Path(db_path).resolve()
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True,
                         check_same_thread=False) as connection:
        saver = SqliteSaver(connection)
        # A read-only connection cannot run SqliteSaver's lazy CREATE TABLE/WAL
        # initializer. The saved schema must already exist; use the normal
        # deserializer for every checkpoint payload.
        if not connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='checkpoints'").fetchone():
            raise ValueError("Frozen checkpoint has no checkpoints table")
        saver.is_setup = True
        checkpoint = saver.get_tuple({"configurable": {"thread_id": thread_id}})
        if checkpoint is None:
            raise ValueError(f"No saved checkpoint for {thread_id}")
        return checkpoint.checkpoint.get("channel_values") or {}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="workspace/traces/mdt_sessions.db")
    parser.add_argument("--thread-id", required=True)
    parser.add_argument("--output")
    args = parser.parse_args()
    state = read_saved_state(args.db, args.thread_id)
    result = replay_projection(state)
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        Path(args.output).write_text(text + "\n", encoding="utf-8")
    else:
        print(text)


if __name__ == "__main__":
    main()
