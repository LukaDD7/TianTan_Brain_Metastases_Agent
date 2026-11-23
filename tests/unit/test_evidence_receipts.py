import json
import sqlite3

import pytest

from core.evidence_policy import evidence_context, validate_context
from core.evidence_receipts import (
    ReceiptStore, bind_claim_receipts, fetch_evidence_receipt,
    persistent_receipt_db_path,
)
from skills.evidence_reliability.scripts.handoff import receipt_handle


def context():
    return validate_context({
        "pharmacy_review_v1": True,
        "receipt_run_id": "test-run",
        "evidence_handoff_version": "1.0.0",
    })


def test_parent_and_read_receipts_survive_process_restart(tmp_path):
    db_path = tmp_path / "evidence_receipts.db"
    ctx = context()
    scope = "test-run/oncology-pharmacy-specialist"
    store = ReceiptStore(ctx, scope, db_path=db_path)
    ctx["_receipt_store"] = store
    parent = store.record("pharmacy_label_lookup", {"drug_name": "synthetic"}, json.dumps({
        "status": "success",
        "retrieval_status": "content_available",
        "identity": {"canonical_name": "synthetic", "route": "oral"},
        "safety_sections": {"warnings_precautions": "actual label warning"},
    }))
    with evidence_context(ctx):
        read = json.loads(fetch_evidence_receipt(
            receipt_handle(parent) + ":section:warnings_precautions"
        ))
    assert read["status"] == "success"

    restored = ReceiptStore(ctx, scope, db_path=db_path)
    assert {row["receipt_id"] for row in restored.rows()} == {
        parent["receipt_id"], read["evidence_receipt_id"],
    }
    assert {row["receipt_id"] for row in restored.new_rows()} == {
        parent["receipt_id"], read["evidence_receipt_id"],
    }
    raw_parent = json.loads(restored.get(parent["receipt_id"])["result_json"])
    assert raw_parent["safety_sections"]["warnings_precautions"] == "actual label warning"

    ctx["_receipt_store"] = restored
    claim = {"claim_id": "ph_warning", "claim": "warning", "evidence_handle": read["evidence_handle"]}
    assert bind_claim_receipts([claim], restored.rows(), ctx) == []
    assert claim["evidence_receipt_id"] == read["evidence_receipt_id"]


def test_restart_returns_only_receipts_missing_from_graph_state(tmp_path):
    db_path = tmp_path / "evidence_receipts.db"
    ctx = context()
    scope = "test-run/oncology-pharmacy-specialist"
    store = ReceiptStore(ctx, scope, db_path=db_path)
    ctx["_receipt_store"] = store
    parent = store.record("pubmed_fetch_pmids_skill", {"pmids": ["123"]}, json.dumps({
        "status": "success", "source": "PubMed", "articles": [{"pmid": "123", "abstract": "text"}],
    }))
    with evidence_context(ctx):
        read = json.loads(fetch_evidence_receipt(receipt_handle(parent)))

    restored = ReceiptStore(ctx, scope, [parent], db_path=db_path)
    assert restored.is_persisted(parent["receipt_id"])
    assert not restored.is_persisted(read["evidence_receipt_id"])
    assert [row["receipt_id"] for row in restored.new_rows()] == [read["evidence_receipt_id"]]


def test_persistent_receipt_paths_isolate_threads_and_patient_records(tmp_path):
    first = persistent_receipt_db_path(tmp_path, "test-run", "patient A")
    other_patient = persistent_receipt_db_path(tmp_path, "test-run", "patient B")
    other_thread = persistent_receipt_db_path(tmp_path, "other-run", "patient A")
    assert len({first, other_patient, other_thread}) == 3
    ctx = context()
    scope = "test-run/oncology-pharmacy-specialist"
    store = ReceiptStore(ctx, scope, db_path=first)
    store.record("pharmacy_label_lookup", {"drug_name": "synthetic"}, {"status": "success"})
    assert ReceiptStore(ctx, scope, db_path=other_patient).rows() == []


def test_durable_write_rejects_same_id_with_different_payload(tmp_path):
    db_path = tmp_path / "evidence_receipts.db"
    ctx = context()
    store = ReceiptStore(ctx, "test-run/oncology-pharmacy-specialist", db_path=db_path)
    row = store.record("pharmacy_label_lookup", {"drug_name": "synthetic"}, {"status": "success"})
    with sqlite3.connect(db_path) as connection:
        connection.execute("UPDATE receipts SET payload_json='{}' WHERE receipt_id=?", (row["receipt_id"],))
    with pytest.raises(ValueError, match="conflicting_durable_receipt"):
        store._write_durable(row)
