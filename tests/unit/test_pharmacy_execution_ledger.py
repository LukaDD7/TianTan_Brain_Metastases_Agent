import json

import pytest

from core.evidence_policy import evidence_context, validate_context
from core.evidence_receipts import ReceiptStore, fetch_evidence_receipt
from core.pharmacy_execution_ledger import build_pharmacy_execution_ledger
from skills.evidence_reliability.scripts.handoff import receipt_handle


SCOPE = "r13/oncology-pharmacy-specialist"
DOSAGE_TEXT = "OSIMERTINIB_DOSAGE_PRIVATE:" + "D" * 19
WARNING_TEXT = "OSIMERTINIB_WARNINGS_PRIVATE:" + "W" * 5


def _read_windows(store, context, parent, section, max_chars, count):
    offset = 0
    results = []
    with evidence_context(context):
        for _ in range(count):
            result = json.loads(fetch_evidence_receipt(
                receipt_handle(parent) + ":section:" + section,
                offset=offset,
                max_chars=max_chars,
            ))
            assert result["status"] == "success"
            results.append(result)
            offset = result["continuation_offset"]
    return results


@pytest.fixture
def r13_receipts():
    context = validate_context({
        "pharmacy_review_v1": True,
        "evidence_handoff_version": "1.0.0",
        "receipt_run_id": "r13",
        "knowledge_cutoff": "2026-06-01",
    })
    store = ReceiptStore(context, SCOPE)
    context["_receipt_store"] = store
    osimertinib_args = {
        "drug_name": "osimertinib",
        "expected_route": "oral",
        "required_sections": "dosage_and_administration,warnings_and_precautions",
    }
    parents = {
        "osimertinib": store.record("pharmacy_label_lookup", osimertinib_args, {
            "status": "success",
            "retrieval_status": "content_available",
            "identity": {
                "canonical_name": "osimertinib",
                "route": "oral",
                "jurisdiction": "US",
                "source_version": "FDA-2026-01",
            },
            "safety_sections": {
                "dosage_administration": DOSAGE_TEXT,
                "warnings_precautions": WARNING_TEXT,
            },
        }),
        "pemetrexed": store.record("pharmacy_label_lookup", {
            "drug_name": "pemetrexed",
            "expected_route": "intravenous",
            "required_sections": ["dosage_administration"],
        }, {
            "status": "success",
            "retrieval_status": "content_available",
            "identity": {
                "canonical_name": "pemetrexed",
                "route": "intravenous",
                "jurisdiction": "US",
                "source_version": "FDA-2025-12",
            },
            "safety_sections": {
                "dosage_administration": "PEMETREXED_DOSAGE_PRIVATE:" + "P" * 3,
            },
        }),
        "carboplatin": store.record("pharmacy_label_lookup", {
            "drug_name": "carboplatin",
            "expected_route": "intravenous",
            "required_sections": ["warnings_precautions"],
        }, {
            "status": "success",
            "retrieval_status": "content_available",
            "identity": {
                "canonical_name": "carboplatin",
                "route": "intravenous",
                "jurisdiction": "US",
                "source_version": "FDA-2025-11",
            },
            "safety_sections": {
                "warnings_precautions": "CARBOPLATIN_WARNINGS_PRIVATE:" + "C" * 3,
            },
        }),
    }
    for drug_name in ("lorlatinib", "alectinib"):
        parents[drug_name] = store.record("pharmacy_label_lookup", {
            "drug_name": drug_name,
            "required_sections": ["dosage_administration"],
        }, {
            "status": "blocked_by_policy",
            "retrieval_status": "error",
            "reason": "label_date_outside_or_unknown_at_knowledge_cutoff",
            "identity": {"canonical_name": drug_name, "route": "oral"},
            "safety_sections": {},
        })
    store.record("drug_interaction_skill", {
        "drug_a": "osimertinib", "drug_b": "carboplatin",
    }, {"status": "error", "reason": "TimeoutError"})
    store.record("drug_interaction_skill", {
        "drug_a": "pemetrexed", "drug_b": "osimertinib",
    }, {"status": "error", "reason": "UpstreamTransportError"})

    _read_windows(store, context, parents["osimertinib"],
                  "dosage_administration", 13, 4)
    _read_windows(store, context, parents["osimertinib"],
                  "warnings_precautions", 17, 2)
    _read_windows(store, context, parents["pemetrexed"],
                  "dosage_administration", 11, 2)
    _read_windows(store, context, parents["carboplatin"],
                  "warnings_precautions", 10, 2)
    return store, context, parents


def _attempt(ledger, drug_name):
    return next(row for row in ledger["attempts"] if row["drug_name"] == drug_name)


def test_r13_shape_preserves_all_attempts_reads_and_source_identity(r13_receipts):
    store, context, _ = r13_receipts
    ledger = build_pharmacy_execution_ledger(store.rows(), context, SCOPE)

    assert ledger["version"] == "1.0.0"
    assert ledger["scope_id"] == SCOPE
    assert len(ledger["attempts"]) == 7
    assert len(ledger["reads"]) == 10
    labels = [row for row in ledger["attempts"]
              if row["tool_name"] == "pharmacy_label_lookup"]
    assert [sum(row["status"] == status for row in labels)
            for status in ("success", "blocked_by_policy")] == [3, 2]
    interactions = [row for row in ledger["attempts"]
                    if row["tool_name"] == "drug_interaction_skill"]
    assert len(interactions) == 2
    assert all(row["status"] == "error" for row in interactions)
    assert interactions[0]["drug_names"] == ["osimertinib", "carboplatin"]

    osimertinib = _attempt(ledger, "osimertinib")
    assert osimertinib["args"]["required_sections"] == (
        "dosage_and_administration,warnings_and_precautions")
    assert osimertinib["required_sections"] == [
        "dosage_administration", "warnings_precautions"]
    assert osimertinib["identity"] == {
        "canonical_name": "osimertinib",
        "route": "oral",
        "jurisdiction": "US",
        "source_version": "FDA-2026-01",
    }
    assert "jurisdiction" not in osimertinib["args"]
    assert osimertinib["receipt_handle"] == receipt_handle(
        next(row for row in store.rows()
             if row["receipt_id"] == osimertinib["receipt_id"]))
    assert not any(row["status"] == "fulfilled" for row in ledger["attempts"])


def test_reads_keep_exact_windows_and_roll_up_to_the_correct_parent(r13_receipts):
    store, context, parents = r13_receipts
    ledger = build_pharmacy_execution_ledger(store.rows(), context, SCOPE)
    osimertinib = _attempt(ledger, "osimertinib")

    assert len({row["receipt_id"] for row in ledger["reads"]}) == 10
    assert len({row["evidence_handle"] for row in ledger["reads"]}) == 10
    assert len(osimertinib["read_receipt_ids"]) == 6
    assert osimertinib["observed_sections"] == [
        "dosage_administration", "warnings_precautions"]
    assert osimertinib["covered_ranges"] == {
        "section:dosage_administration": [[0, len(DOSAGE_TEXT)]],
        "section:warnings_precautions": [[0, len(WARNING_TEXT)]],
    }
    dosage_reads = [row for row in ledger["reads"]
                    if row["parent_receipt_id"] == parents["osimertinib"]["receipt_id"]
                    and row["source_selector"] == "section:dosage_administration"]
    assert len(dosage_reads) == 4
    assert [row["chars"] for row in dosage_reads] == [13, 13, 13, len(DOSAGE_TEXT) - 39]
    assert dosage_reads[0]["next_read"]["args"]["offset"] == 13
    assert dosage_reads[-1]["continuation_offset"] is None
    assert dosage_reads[-1]["next_read"] is None
    assert all(row["origin_tool_name"] == "pharmacy_label_lookup"
               and row["origin_tool_args"]["drug_name"] == "osimertinib"
               for row in dosage_reads)
    for drug_name in ("pemetrexed", "carboplatin"):
        parent = _attempt(ledger, drug_name)
        assert len(parent["read_receipt_ids"]) == 2
        assert set(parent["covered_ranges"]) == {
            "section:dosage_administration" if drug_name == "pemetrexed"
            else "section:warnings_precautions"
        }
    for drug_name in ("lorlatinib", "alectinib"):
        blocked = _attempt(ledger, drug_name)
        assert blocked["status"] == "blocked_by_policy"
        assert blocked["observed_sections"] == []
        assert blocked["covered_ranges"] == {}


def test_invalid_out_of_scope_alias_and_non_body_receipts_are_handled(r13_receipts):
    store, context, parents = r13_receipts
    invalid = dict(parents["osimertinib"])
    invalid["receipt_id"] = "er_tampered"
    invalid["result_json"] = "{}"
    other_store = ReceiptStore(context, "r13/another-specialist")
    out_of_scope = other_store.record("pharmacy_label_lookup", {
        "drug_name": "out-of-scope",
    }, {"status": "success", "safety_sections": {"dosage_administration": "PRIVATE"}})
    normalize = store.record("normalize_drug_name_skill", {
        "drug_name": "奥希替尼",
    }, {
        "status": "success",
        "normalization_status": "matched_alias",
        "canonical_drug_name": "osimertinib",
    })

    ledger = build_pharmacy_execution_ledger(
        [*store.rows(), invalid, out_of_scope], context, SCOPE)
    included = {row["receipt_id"] for row in ledger["attempts"]}
    assert invalid["receipt_id"] not in included
    assert out_of_scope["receipt_id"] not in included
    normalized = next(row for row in ledger["attempts"]
                      if row["receipt_id"] == normalize["receipt_id"])
    assert normalized["observed_sections"] == []
    assert normalized["covered_ranges"] == {}

    alias_parent = store.record("pharmacy_label_lookup", {
        "drug_name": "alias-section",
        "required_sections": ["dosage_and_administration"],
    }, {
        "status": "success",
        "retrieval_status": "content_available",
        "identity": {"canonical_name": "alias-section"},
        "safety_sections": {"dosage_and_administration": "ALIAS_PRIVATE"},
    })
    _read_windows(store, context, alias_parent, "dosage_and_administration", 12, 1)
    ledger = build_pharmacy_execution_ledger(store.rows(), context, SCOPE)
    alias = _attempt(ledger, "alias-section")
    assert alias["required_sections"] == ["dosage_administration"]
    assert alias["observed_sections"] == ["dosage_administration"]
    assert alias["covered_ranges"]["section:dosage_administration"] == [[0, 12]]
    alias_read = next(row for row in ledger["reads"]
                      if row["parent_receipt_id"] == alias_parent["receipt_id"])
    assert alias_read["source_selector"] == "section:dosage_and_administration"


def test_model_view_is_complete_compact_and_contains_no_source_body(r13_receipts):
    store, context, _ = r13_receipts
    ledger = build_pharmacy_execution_ledger(store.rows(), context, SCOPE)
    view = ledger["model_view"]
    serialized = json.dumps(view, ensure_ascii=False)

    assert view["mechanical_facts_only"] is True
    assert view["clinical_approval"] is False
    assert view["note"].startswith("mechanical facts only")
    assert view["attempts"] == ledger["attempts"]
    assert view["reads"] == ledger["reads"]
    assert len(view["reads"]) == 10
    assert "PRIVATE" not in serialized
    assert "result_json" not in serialized
    assert "safety_sections" not in serialized
    assert "source_core_summary" not in serialized
    assert "fulfilled" not in serialized

    def assert_no_body_key(value):
        if isinstance(value, dict):
            assert "text" not in value
            assert "raw_text" not in value
            for child in value.values():
                assert_no_body_key(child)
        elif isinstance(value, list):
            for child in value:
                assert_no_body_key(child)

    assert_no_body_key(view)


def test_cross_specialist_parent_is_an_attempt_only_with_a_pharmacy_read(r13_receipts):
    store, context, parents = r13_receipts
    original = parents["osimertinib"]
    upstream_store = ReceiptStore(context, "r13/primary-oncology-specialist")
    upstream = upstream_store.record(
        original["tool_name"], json.loads(original["tool_args_json"]),
        json.loads(original["result_json"]))
    pharmacy = ReceiptStore(context, SCOPE, [upstream])

    without_read = build_pharmacy_execution_ledger([upstream], context, SCOPE)
    assert without_read["attempts"] == []

    read_context = {**context, "_receipt_store": pharmacy}
    reads = _read_windows(
        pharmacy, read_context, upstream, "dosage_administration", 12000, 1)
    ledger = build_pharmacy_execution_ledger(pharmacy.rows(), context, SCOPE)

    assert [row["receipt_id"] for row in ledger["attempts"]] == [upstream["receipt_id"]]
    assert ledger["attempts"][0]["read_receipt_ids"] == [reads[0]["evidence_receipt_id"]]
    assert ledger["attempts"][0]["covered_ranges"] == {
        "section:dosage_administration": [[0, len(DOSAGE_TEXT)]]}
