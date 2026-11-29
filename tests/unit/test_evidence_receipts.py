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


def test_parallel_stores_serialize_shared_durable_db(monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, Lock
    import time

    db_path = tmp_path / "shared_receipts.db"
    ctx = context()
    worker_count = 6
    barrier = Barrier(worker_count)
    guard = Lock()
    active_connections = 0
    max_active_connections = 0
    original_connect = ReceiptStore._connect

    def monitored_connect(self):
        nonlocal active_connections, max_active_connections
        with guard:
            active_connections += 1
            max_active_connections = max(max_active_connections, active_connections)
        time.sleep(0.01)
        try:
            return original_connect(self)
        finally:
            with guard:
                active_connections -= 1

    monkeypatch.setattr(ReceiptStore, "_connect", monitored_connect)

    def worker(index):
        barrier.wait()
        scope = f"test-run/agent-{index}"
        store = ReceiptStore(ctx, scope, db_path=db_path)
        return store.record("pubmed_search_skill", {"query": f"synthetic-{index}"},
                            {"status": "success"})

    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        rows = list(executor.map(worker, range(worker_count)))

    assert max_active_connections == 1
    assert len(rows) == worker_count
    for row in rows:
        restored = ReceiptStore(ctx, row["scope_id"], db_path=db_path)
        assert [stored["receipt_id"] for stored in restored.rows()] == [row["receipt_id"]]


@pytest.mark.parametrize("tool_name", [None, "patient_record"])
def test_explicit_patient_record_type_does_not_depend_on_level_display(tool_name):
    from nodes.node_citation_verify.scripts.verify_citations import compute_egr, verify_citations

    ctx = context()
    claim = {
        "claim_id": "patient_fact",
        "claim": "病历记载的客观事实。",
        "citation": "病历 现病史",
        "evidence_level": "N/A（病历事实）",
        "tool_name": tool_name,
        "claim_type": "patient_observation",
        "citation_type": "patient_record",
        "verification_method": "patient_record",
        "source_core_summary": "病历中的原始客观记录。",
    }

    assert bind_claim_receipts([claim], [], ctx) == []
    with evidence_context(ctx):
        updated, verified, failed, skipped = verify_citations([claim], evidence_receipts=[])

    assert (verified, failed, skipped) == (1, 0, 0)
    assert updated[0]["verified"] is True
    assert compute_egr(updated) == 1.0


def test_annotated_na_level_does_not_make_external_evidence_a_patient_record():
    ctx = context()
    claim = {
        "claim_id": "external_claim",
        "claim": "需要外部正文支持的指南主张。",
        "citation": "Guideline",
        "evidence_level": "N/A（指南事实）",
        "tool_name": None,
        "claim_type": "guideline_recommendation",
        "citation_type": "local_guideline",
        "verification_method": "local_grep",
    }

    findings = bind_claim_receipts([claim], [], ctx)

    assert [finding["reason"] for finding in findings] == ["missing_execution_handle"]


def test_external_provenance_conflicts_with_patient_record_type():
    from nodes.node_citation_verify.scripts.verify_citations import compute_egr, verify_citations

    ctx = context()
    claim = {
        "claim_id": "conflicting_patient_fact",
        "claim": "患者使用替莫唑胺。",
        "citation": "Patient record",
        "evidence_level": "N/A（病历事实）",
        "tool_name": None,
        "claim_type": "patient_observation",
        "citation_type": "patient_record",
        "verification_method": "patient_record",
        "source_core_summary": "替莫唑胺240mg",
        "source_provenance": {
            "document_id": "nccn_cns",
            "corpus_id": "nccn_cns",
            "source_sha256": "a" * 64,
            "quality_status": "ok",
        },
    }

    findings = bind_claim_receipts([claim], [], ctx)
    with evidence_context(ctx):
        updated, verified, failed, skipped = verify_citations([claim], evidence_receipts=[])

    assert [finding["reason"] for finding in findings] == ["missing_execution_handle"]
    assert (verified, failed, skipped) == (0, 1, 0)
    assert updated[0]["verified"] is False
    assert compute_egr(updated) == 0.0


def bind_multi_hit_claim(tmp_path, hits, source_summary, explicit_handle=None):
    ctx = context()
    store = ReceiptStore(ctx, "test-run/neurosurgery-specialist", db_path=tmp_path / "receipts.db")
    ctx["_receipt_store"] = store
    parent = store.record("search_evidence", {"query": "synthetic"}, json.dumps({
        "status": "success",
        "hits": [
            {"text": text, "provenance": {"document_id": f"doc-{index}"}, **metadata}
            for index, (text, metadata) in enumerate(hits, 1)
        ],
    }))
    claim = {
        "claim_id": "guideline_claim",
        "claim": "A source-bound guideline statement.",
        "citation": "Synthetic guideline",
        "evidence_level": "Level 4",
        "source_core_summary": source_summary,
        "evidence_handle": explicit_handle or receipt_handle(parent),
    }
    findings = bind_claim_receipts([claim], store.rows(), ctx)
    return claim, findings, parent


def test_unique_multi_hit_parent_recovers_contiguous_summary_with_unicode_normalization(tmp_path):
    summary = "The ﬁnal recommendation supports surgery for selected patients."
    hit_text = "The final recommendation supports surgery for selected patients."
    claim, findings, parent = bind_multi_hit_claim(
        tmp_path,
        [("An unrelated recommendation for radiotherapy.", {}), (hit_text, {})],
        summary,
    )

    assert findings == []
    assert claim["evidence_handle"] == receipt_handle(parent) + ":hit:2"
    assert claim["source_core_summary"] == hit_text
    assert claim["source_provenance"] == {"document_id": "doc-2"}


@pytest.mark.parametrize("summary,hit_text", [
    (
        "Surgery is recommended for selected patients.",
        "Surgery is not recommended for unselected patients.",
    ),
    (
        "原发病灶明确，病灶多发但暂未引起颅内高压及神经功能缺损患者，应继续内科治疗。",
        "原发病灶明确，病灶多发但暂未引起颅内高压及神经功能缺损患者，不应继续内科治疗。",
    ),
    (
        "recommended for selected patients with solitary brain metastasis.",
        "Surgery is not recommended for selected patients with solitary brain metastasis.",
    ),
    (
        "应继续内科治疗并定期复查影像。",
        "患者不应继续内科治疗并定期复查影像。",
    ),
])
def test_multi_hit_parent_rejects_partial_or_noncontiguous_clinical_text(
        tmp_path, summary, hit_text):
    claim, findings, _ = bind_multi_hit_claim(
        tmp_path,
        [("An unrelated recommendation for radiotherapy.", {}), (hit_text, {})],
        summary,
    )

    assert [finding["reason"] for finding in findings] == ["choose_a_specific_passage_handle"]
    assert claim["verified"] is False


def test_multi_hit_parent_stays_failed_when_summary_matches_multiple_hits(tmp_path):
    text = "Surgery is recommended for carefully selected patients."
    claim, findings, _ = bind_multi_hit_claim(
        tmp_path, [(text, {}), (text, {})], text,
    )

    assert [finding["reason"] for finding in findings] == ["choose_a_specific_passage_handle"]
    assert claim["verified"] is False


def test_multi_hit_parent_does_not_join_summary_across_hits(tmp_path):
    claim, findings, _ = bind_multi_hit_claim(
        tmp_path,
        [("Alpha beta gamma delta epsilon.", {}), ("Zeta eta theta iota kappa.", {})],
        "Alpha beta gamma delta epsilon. Zeta eta theta iota kappa.",
    )

    assert [finding["reason"] for finding in findings] == ["choose_a_specific_passage_handle"]
    assert claim["verified"] is False


def test_multi_hit_parent_rejects_short_summary_disambiguation(tmp_path):
    claim, findings, _ = bind_multi_hit_claim(
        tmp_path, [("short prefix", {}), ("short suffix", {})], "short",
    )

    assert [finding["reason"] for finding in findings] == ["choose_a_specific_passage_handle"]
    assert claim["verified"] is False


def test_unique_multi_hit_parent_does_not_bypass_truncated_preview(tmp_path):
    text = "The complete recommendation requires reading the full passage."
    claim, findings, _ = bind_multi_hit_claim(
        tmp_path,
        [("An unrelated recommendation.", {}), (text, {"truncated": True})],
        text,
    )

    assert [finding["reason"] for finding in findings] == [
        "read_truncated_passage_then_cite_read_handle"
    ]
    assert claim["verified"] is False
