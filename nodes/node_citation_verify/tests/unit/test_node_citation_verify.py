"""Saved-receipt citation validation; no live tools or model calls."""
import json

import pytest

from core.evidence_policy import evidence_context, validate_context
from core.evidence_receipts import ReceiptStore, fetch_evidence_receipt
from nodes.node_citation_verify.scripts.verify_citations import (
    compute_egr, verify_citations, _is_observation,
)
from skills.evidence_reliability.scripts.handoff import receipt_handle


def _context():
    return validate_context({"evidence_handoff_version": "1.0.0", "receipt_run_id": "test"})


def _receipt(tool_name, tool_args, result):
    ctx = _context()
    store = ReceiptStore(ctx, "test/radiation-oncology-specialist")
    return store.record(
        tool_name, tool_args,
        result if isinstance(result, str) else json.dumps(result),
    )


def _label_receipt(result):
    ctx = _context()
    store = ReceiptStore(ctx, "test/oncology-pharmacy-specialist")
    ctx["_receipt_store"] = store
    parent = store.record("drug_label_lookup_skill", {"drug_name": "synthetic"}, json.dumps(result))
    with evidence_context(ctx):
        read = json.loads(fetch_evidence_receipt(
            receipt_handle(parent) + ":section:warnings_precautions"))
    return [parent, store.get(read["evidence_receipt_id"])]


def _cite(citation, receipt=None, **overrides):
    row = {
        "claim_id": "claim-1",
        "claim": "test claim",
        "citation": citation,
        "evidence_level": "Level 2",
        "source_agent": "radiation-oncology-specialist",
        "source_core_summary": "source passage",
    }
    if receipt is not None:
        row.update({
            "evidence_handle": receipt_handle(receipt),
            "tool_name": receipt["tool_name"],
            "tool_args": json.loads(receipt["tool_args_json"]),
        })
    row.update(overrides)
    return row


def _verify(citations, receipts=()):
    with evidence_context(_context()):
        return verify_citations(citations, evidence_receipts=list(receipts))


def test_is_observation_markers():
    assert _is_observation("Patient MRI observation (from provided patient_text)")
    assert _is_observation("patient mri (current session)")
    assert not _is_observation("NCCN_CNS.md brain mets-a")


def test_patient_observation_is_verified_without_external_receipt():
    citation = _cite(
        "Patient MRI observation", evidence_level="N/A",
        claim_type="patient_observation", citation_type="patient_record",
        verification_method="patient_record",
    )
    updated, verified, failed, skipped = _verify([citation])
    assert (verified, failed, skipped) == (1, 0, 0)
    assert updated[0]["verified"] is True


def test_bare_pmid_is_not_evidence_without_an_execution_receipt():
    updated, verified, failed, skipped = _verify([_cite("PMID:28981612")])
    assert (verified, failed, skipped) == (0, 1, 0)
    assert updated[0]["verified"] is False


def test_matching_tool_arguments_do_not_recover_a_missing_handle():
    receipt = _receipt("pubmed_search_skill", {"queries": ["test"]}, {
        "status": "success", "articles": [{"pmid": "123", "abstract": "source passage"}],
    })
    citation = _cite("PMID:123", tool_name="pubmed_search_skill",
                     tool_args={"queries": ["test"]})
    updated, verified, failed, _ = _verify([citation], [receipt])
    assert (verified, failed) == (0, 1)
    assert updated[0]["verification_warning"] == "missing_execution_handle"


@pytest.mark.parametrize("tool_name,args,result", [
    ("pubmed_fetch_pmids_skill", {"pmids": ["123"]}, {
        "status": "success", "articles": [{"pmid": "123", "abstract": "source passage"}],
    }),
    ("perioperative_safety_skill", {"drug_name": "bevacizumab"}, {"status": "success", "recommendation": "hold"}),
    ("drug_interaction_skill", {"drug_a": "a", "drug_b": "b"}, {"status": "success", "interactions": []}),
    ("cns_drug_db_skill", {"drug_name": "osimertinib"}, {"status": "success", "penetrance_category": "high"}),
    ("clinical_trials_search_skill", {"condition": "melanoma"}, {"status": "success", "trials": [{"nct_id": "NCT1"}]}),
    ("oncokb_query_skill", {"gene": "KRAS"}, {
        "status": "success", "result_class": "biological_annotation_only", "oncogenic": "Oncogenic",
    }),
    ("fetch_evidence_passage", {"corpus_id": "nccn", "start_line": 1, "end_line": 2}, {
        "status": "success", "hits": [{"text": "source passage", "provenance": {}}],
    }),
])
def test_positive_saved_receipt_verifies_without_live_execution(tool_name, args, result):
    receipt = _receipt(tool_name, args, result)
    updated, verified, failed, skipped = _verify([_cite("Saved source", receipt)], [receipt])
    assert (verified, failed, skipped) == (1, 0, 0)
    assert updated[0]["verified"] is True
    assert updated[0]["physical_replay_status"] == "replayable"


@pytest.mark.parametrize("tool_name,result", [
    ("cns_drug_db_skill", {"status": "no_hits"}),
    ("pubmed_search_skill", {"status": "success", "articles": []}),
    ("oncokb_query_skill", {"status": "success", "oncogenic": "Unknown", "therapy_options": []}),
    ("oncokb_query_skill", {"status": "no_hits", "result_class": "no_oncokb_annotation"}),
    ("fetch_evidence_passage", {"status": "success", "hits": []}),
])
def test_empty_or_failed_saved_result_is_not_positive_evidence(tool_name, result):
    receipt = _receipt(tool_name, {"query": "synthetic"}, result)
    updated, verified, failed, skipped = _verify([_cite("Saved source", receipt)], [receipt])
    assert (verified, failed, skipped) == (0, 1, 0)
    assert updated[0]["physical_replay_status"] == "failed"


def test_invalid_receipt_cannot_be_replaced_by_preserved_positive_summary():
    receipt = _receipt("pubmed_search_skill", {"queries": ["test"]}, {
        "status": "success", "articles": [{"pmid": "123", "abstract": "source passage"}],
    })
    receipt["result_json"] = json.dumps({"status": "error", "reason": "api_failure"})
    citation = _cite("PMID:123", receipt, source_core_summary="A positive model-written summary")
    updated, verified, failed, _ = _verify([citation], [receipt])
    assert (verified, failed) == (0, 1)
    assert updated[0]["verified"] is False


def test_pinned_source_hash_must_match_saved_receipt():
    provenance = {"source_sha256": "new", "document_id": "d", "block_id": "b"}
    receipt = _receipt("fetch_evidence_passage", {"corpus_id": "d"}, {
        "status": "success", "hits": [{"text": "source passage", "provenance": provenance}],
    })
    good = _cite("Guideline", receipt, source_provenance=dict(provenance))
    bad = _cite("Guideline", receipt, source_provenance={**provenance, "source_sha256": "old"})
    updated, verified, failed, _ = _verify([good, bad], [receipt])
    assert (verified, failed) == (1, 1)
    assert updated[0]["verified"] is True
    assert "hash" in updated[1]["verification_warning"]


def test_multi_hit_provenance_must_match_the_selected_hit_not_a_sibling():
    provenance_a = {"source_sha256": "a" * 64, "document_id": "doc-a", "block_id": "a"}
    provenance_b = {"source_sha256": "b" * 64, "document_id": "doc-b", "block_id": "b"}
    receipt = _receipt("search_evidence", {"query": "synthetic"}, {
        "status": "success", "hits": [
            {"text": "passage A", "provenance": provenance_a},
            {"text": "passage B", "provenance": provenance_b},
        ],
    })
    good = _cite("Guideline B", receipt, claim_id="good",
                 evidence_handle=receipt_handle(receipt) + ":hit:2",
                 source_core_summary="passage B", source_provenance=provenance_b)
    wrong = _cite("Guideline B", receipt, claim_id="wrong",
                  evidence_handle=receipt_handle(receipt) + ":hit:2",
                  source_core_summary="passage B", source_provenance=provenance_a)
    updated, verified, failed, _ = _verify([good, wrong], [receipt])
    assert (verified, failed) == (1, 1)
    assert updated[0]["verified"] is True
    assert updated[1]["verified"] is False
    assert "selected source" in updated[1]["verification_warning"]


def test_one_saved_receipt_can_validate_multiple_explicitly_bound_claims():
    receipt = _receipt("fetch_evidence_passage", {"corpus_id": "d"}, {
        "status": "success", "hits": [{"text": "source passage", "provenance": {}}],
    })
    citations = [_cite("Guideline", receipt, claim_id=f"claim-{index}") for index in range(3)]
    updated, verified, failed, _ = _verify(citations, [receipt])
    assert (verified, failed) == (3, 0)
    assert len({claim["evidence_receipt_id"] for claim in updated}) == 1


def test_negative_retrieval_record_is_excluded_from_positive_egr():
    citation = _cite(
        "OncoKB API error: 401 Unauthorized",
        claim="No successful evidence retrieval; targeted therapy evidence is unavailable.",
        source_core_summary="OncoKB API error 401 Unauthorized.",
    )
    updated, verified, failed, skipped = _verify([citation])
    assert (verified, failed, skipped) == (0, 0, 1)
    assert updated[0]["excluded_from_egr"] is True
    assert compute_egr(updated) == 1.0


def test_external_na_gets_warning_but_valid_receipt_still_verifies():
    receipts = _label_receipt({
        "status": "success", "result_version": "2.0.0", "retrieval_status": "content_available",
        "label_source": "DailyMed", "safety_sections": {"warnings_precautions": "source passage"},
    })
    citation = _cite("DailyMed", receipts[-1], evidence_level="N/A", citation_type="drug_label")
    updated, verified, failed, _ = _verify([citation], receipts)
    assert (verified, failed) == (1, 0)
    assert updated[0]["ebm_level_correctness"] is False
    assert "N/A is reserved" in updated[0]["verification_warning"]


def test_egr_counts_only_positive_external_claims():
    citations = [
        {"claim_id": "a", "citation": "Guideline", "verified": True},
        {"claim_id": "b", "citation": "PubMed", "verified": False},
        {"claim_id": "p", "citation": "Patient MRI observation", "evidence_level": "N/A", "verified": True},
        {"claim_id": "n", "citation": "No hits", "claim": "No hits returned", "verified": False},
    ]
    assert compute_egr(citations) == 0.5
    assert compute_egr([]) == 0.0
    assert compute_egr([citations[0], citations[0]]) == 1.0
