"""Saved-state projection replay is read-only and preserves source identity."""
import sqlite3

from langgraph.checkpoint.sqlite import SqliteSaver

from scripts.replay_pharmacy_projection import (
    latest_outputs, legacy_directory, read_saved_state, replay_projection,
)


def _source_state():
    from core.evidence_receipts import ReceiptStore
    from tests.unit.test_local_pharmacy_patch import fixture
    context, store, read, record = fixture()
    for index in range(40):
        store.record("pharmacy_label_lookup", {"drug_name": f"unrelated-{index}"}, {
            "status": "success", "identity": {"canonical_name": f"unrelated-{index}"}})
    primary = {"agent": "primary-oncology-specialist", "output_id": "test/primary/0",
               "source_revision": 0, "status": "success", "extraction_method": "structured_response",
               "output": {"systemic_assessment": {"systemic_options": [{"option_id": "option-1", "components": []}]}}}
    from skills.evidence_reliability.scripts.handoff import receipt_handle
    read_handle = receipt_handle(read)
    return {"patient_input": "synthetic", "sa_outputs": [primary, record],
            "evidence_receipts": store.rows(), "sa_revision_tasks": {
                "oncology-pharmacy-specialist:binding_ph_1": {
                    "owner": "oncology-pharmacy-specialist", "finding_id": "binding_ph_1",
                    "target_field": "ph_1", "status": "pending",
                    "required_action": "Source handle: " + read_handle,
                }}}, record, read


def test_saved_state_replay_reduces_discovery_without_source_text_or_generation():
    state, record, read = _source_state()
    receipts_before = repr(state["evidence_receipts"])
    result = replay_projection(state)
    assert result["model_or_api_calls"] == 0 and result["generation_calls"] == 0
    assert result["scoped_directory_chars"] < result["legacy_directory_chars"]
    assert result["scoped_directory_source_text_present"] is False
    assert result["physical_receipts_mutated"] is False
    assert repr(state["evidence_receipts"]) == receipts_before
    assert state["sa_outputs"][-1] == record
    # Explicit read handles survive task scoping, with no full source text.
    assert result["scoped_receipt_count"] > 0
    assert read["tool_name"] == "fetch_evidence_receipt"
    assert legacy_directory(state["evidence_receipts"])[0]["tool_name"] == "pharmacy_label_lookup"


def test_immutable_sqlite_reader_does_not_need_compiled_graph(tmp_path):
    state, _, _ = _source_state()
    db = tmp_path / "frozen.db"
    with sqlite3.connect(db) as connection:
        saver = SqliteSaver(connection)
        saver.setup()
        with connection:
            saver.put({"configurable": {"thread_id": "frozen", "checkpoint_ns": "",
                                    "checkpoint_id": "1"}}, {
            "id": "1", "channel_values": state, "channel_versions": {},
            "versions_seen": {}, "updated_channels": [], "pending_sends": [],
        }, {"source": "synthetic", "step": 1, "parents": {}}, {})
    loaded = read_saved_state(db, "frozen")
    assert loaded["sa_outputs"] == state["sa_outputs"]
    assert loaded["evidence_receipts"] == state["evidence_receipts"]
    assert latest_outputs(loaded["sa_outputs"])[0]["agent"] == "primary-oncology-specialist"
