"""Exercise real receipt storage and policy wrappers without external services."""
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock
import time

import pytest

from core.evidence_policy import bind_evidence_tool, validate_context
from core.evidence_receipts import ReceiptStore, canonical_json, validate_receipt


def context(tmp_path):
    ctx = validate_context({"evidence_handoff_version": "1.0.0", "receipt_run_id": "test"})
    ctx["_receipt_store"] = ReceiptStore(ctx, "test/agent", db_path=tmp_path / "receipts.db")
    return ctx


@pytest.mark.parametrize("outcome,expected", [("success", 1), ("error", 2), ("raise", 2)])
def test_parallel_exact_calls_share_success_and_bound_failures(tmp_path, outcome, expected):
    ctx = context(tmp_path)
    gate = Barrier(8)
    calls = []

    def search_evidence(query="same"):
        calls.append(query)
        time.sleep(0.02)  # Let duplicate workers reach the cache check during execution.
        if outcome == "raise":
            raise TimeoutError("local transport failure")
        return canonical_json({"status": outcome, "hits": [{"text": "executed"}] if outcome == "success" else []})

    bound = bind_evidence_tool(search_evidence, ctx)

    def worker(index):
        gate.wait(timeout=5)
        try:
            # Defaulted and explicit arguments must share the same execution key.
            return json.loads(bound() if index % 2 else bound(query="same"))
        except TimeoutError:
            return "raised"

    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(worker, range(8)))
    assert len(calls) == expected
    rows = ctx["_receipt_store"].rows()
    assert [r["attempt_ordinal"] for r in rows] == list(range(1, expected + 1))
    assert all(validate_receipt(r, ctx) for r in rows)
    assert sum(r == "raised" for r in results) == (2 if outcome == "raise" else 0)
    visible_ids = {r["evidence_receipt_id"] for r in results if isinstance(r, dict)}
    assert len(visible_ids) == (2 if outcome == "error" else 1)


def test_different_queries_execute_concurrently_and_cache_without_full_store_copy(tmp_path, monkeypatch):
    ctx = context(tmp_path)
    gate = Barrier(2)
    calls = []
    lock = Lock()

    def search_evidence(query):
        gate.wait(timeout=5)  # A store-wide execution lock would deadlock here.
        with lock:
            calls.append(query)
        return canonical_json({"status": "success", "hits": [{"text": query}]})

    bound = bind_evidence_tool(search_evidence, ctx)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = list(executor.map(bound, ["a", "b"]))

    def no_full_copy():
        pytest.fail("exact-call cache must not copy unrelated receipt bodies")

    monkeypatch.setattr(ctx["_receipt_store"], "rows", no_full_copy)
    repeated = [bound("a"), bound("b")]
    assert sorted(calls) == ["a", "b"]
    assert [json.loads(r)["evidence_receipt_id"] for r in first] == [
        json.loads(r)["evidence_receipt_id"] for r in repeated]


def test_index_rebuild_and_replay_preserve_scope_order_and_copy_isolation(tmp_path):
    ctx = context(tmp_path)
    store = ctx["_receipt_store"]
    args = {"query": "x"}
    failed = store.record("search_evidence", args, {"status": "error"})
    restored = ReceiptStore(ctx, store.scope_id, [failed], db_path=store.db_path)
    success = restored.record("search_evidence", args, {"status": "success", "hits": [{"text": "x"}]})
    assert success["attempt_ordinal"] == 2
    # A durable-only restart and an existing-state restart reconstruct the same index.
    for restarted in (ReceiptStore(ctx, store.scope_id, db_path=store.db_path),
                      ReceiptStore(ctx, store.scope_id, restored.rows())):
        found = restarted.call_rows("search_evidence", canonical_json(args))
        assert found == [failed, success]
        found[0]["result_json"] = "mutated"
        assert restarted.get(failed["receipt_id"]) == failed

    replay = ReceiptStore(ctx, store.scope_id)
    replay._admit_replayed_source(failed, ctx)
    replay._admit_replayed_source(failed, ctx)
    assert replay.call_rows("search_evidence", canonical_json(args)) == [failed]
    assert replay.record("search_evidence", args, {"status": "error"})["attempt_ordinal"] == 2
    foreign = ReceiptStore(ctx, "test/other").record("search_evidence", args, {"status": "error"})
    mixed = ReceiptStore(ctx, store.scope_id, [failed, foreign])
    assert mixed.call_rows("search_evidence", canonical_json(args)) == [failed]
