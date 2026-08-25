"""Unit tests for node_citation_verify — pure Python, no LLM, no filesystem I/O."""
import sys, os
sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(__file__), "../../../../")))

import json
import pytest
from unittest.mock import patch

from nodes.node_citation_verify.scripts.verify_citations import (
    verify_citations, compute_egr, CITATION_TOOL_REGISTRY, _is_observation, _is_pmid,
)


# ── helpers ──────────────────────────────────────────────────────────────────

def _cite(citation, tool_name=None, tool_args=None, verified=False):
    return {
        "claim": "test claim",
        "citation": citation,
        "tool_name": tool_name,
        "tool_args": tool_args,
        "verified": verified,
        "evidence_level": "Level 2",
        "source_agent": "radiation-oncology-specialist",
    }


# ── _is_observation ───────────────────────────────────────────────────────────

def test_is_observation_mri():
    assert _is_observation("Patient MRI observation (from provided patient_text)")

def test_is_observation_case_insensitive():
    assert _is_observation("patient mri (current session)")

def test_is_observation_false_for_nccn():
    assert not _is_observation("NCCN_CNS.md brain mets-a")

def test_is_pmid_true():
    assert _is_pmid("PMID:28981612")

def test_is_pmid_false_for_guideline():
    assert not _is_pmid("NCCN_CNS.md brain mets-a")


# ── verify_citations: observation citations ───────────────────────────────────

def test_observation_always_verified():
    cites = [_cite("Patient MRI observation (from provided patient_text)")]
    updated, n_v, n_f, n_s = verify_citations(cites)
    assert updated[0]["verified"] is True
    assert n_v == 1 and n_f == 0 and n_s == 0

def test_multiple_observations_all_verified():
    cites = [
        _cite("Patient MRI observation"),
        _cite("patient mri (primary data)"),
    ]
    updated, n_v, _, _ = verify_citations(cites)
    assert all(c["verified"] for c in updated)
    assert n_v == 2


# ── verify_citations: PMID citations ─────────────────────────────────────────

def test_pmid_marked_skipped_not_verified():
    cites = [_cite("PMID:28981612")]
    updated, n_v, n_f, n_s = verify_citations(cites)
    assert updated[0]["verified"] is False
    assert n_v == 0 and n_f == 0 and n_s == 1


# ── verify_citations: no tool_name ───────────────────────────────────────────

def test_no_tool_name_marked_failed():
    cites = [_cite("NCCN_CNS.md brain mets-a", tool_name=None, tool_args=None)]
    updated, n_v, n_f, n_s = verify_citations(cites)
    assert updated[0]["verified"] is False
    assert n_f == 1

def test_unknown_tool_name_marked_failed():
    cites = [_cite("some source", tool_name="unknown_tool", tool_args={})]
    updated, _, n_f, _ = verify_citations(cites)
    assert updated[0]["verified"] is False
    assert n_f == 1


# ── verify_citations: tool replay ────────────────────────────────────────────

def test_successful_tool_replay_sets_verified_true():
    cites = [_cite(
        "NCCN_CNS.md brain mets-a",
        tool_name="search_nccn",
        tool_args={"query": "SRS", "section_marker": "brain mets-a"},
    )]
    with patch.dict(CITATION_TOOL_REGISTRY, {"search_nccn": lambda **kw: "SRS recommended for 1–3 lesions"}):
        updated, n_v, n_f, _ = verify_citations(cites)
    assert updated[0]["verified"] is True
    assert n_v == 1 and n_f == 0

def test_not_found_result_sets_verified_false():
    cites = [_cite(
        "NCCN_CNS.md brain mets-a",
        tool_name="search_nccn",
        tool_args={"query": "nonexistent_term"},
    )]
    with patch.dict(CITATION_TOOL_REGISTRY, {"search_nccn": lambda **kw: "NOT FOUND: 'nonexistent_term'"}):
        updated, n_v, n_f, _ = verify_citations(cites)
    assert updated[0]["verified"] is False
    assert n_f == 1

def test_error_result_sets_verified_false():
    cites = [_cite("some source", tool_name="search_nccn", tool_args={"query": "x"})]
    with patch.dict(CITATION_TOOL_REGISTRY, {"search_nccn": lambda **kw: "ERROR: file not found"}):
        updated, _, n_f, _ = verify_citations(cites)
    assert updated[0]["verified"] is False

def test_tool_exception_sets_verified_false():
    cites = [_cite("some source", tool_name="search_nccn", tool_args={"query": "x"})]
    with patch.dict(CITATION_TOOL_REGISTRY, {"search_nccn": lambda **kw: (_ for _ in ()).throw(RuntimeError("boom"))}):
        updated, _, n_f, _ = verify_citations(cites)
    assert updated[0]["verified"] is False

def test_stop_signal_sets_verified_false():
    """Tool returning a STOP signal (from our stopping strategy) is treated as not found."""
    cites = [_cite("some source", tool_name="search_guideline",
                   tool_args={"tumor_type": "nsclc_oncogene", "query": "penetration"})]
    with patch.dict(CITATION_TOOL_REGISTRY, {
        "search_guideline": lambda **kw: "STOP — do not retry this query on search_guideline."
    }):
        updated, _, n_f, _ = verify_citations(cites)
    assert updated[0]["verified"] is False


def test_cns_drug_db_replay_verifies_success_json():
    cites = [_cite(
        "local_cns_penetration_db",
        tool_name="cns_drug_db_skill",
        tool_args={"drug_name": "osimertinib"},
    )]
    updated, n_v, n_f, _ = verify_citations(cites)
    assert updated[0]["verified"] is True
    assert n_v == 1 and n_f == 0


def test_pubmed_fetch_pmids_replay_verifies_articles_json():
    cites = [_cite(
        "PMID:30059262",
        tool_name="pubmed_fetch_pmids_skill",
        tool_args={"pmids": ["30059262"]},
    )]
    with patch.dict(CITATION_TOOL_REGISTRY, {
        "pubmed_fetch_pmids_skill": lambda **kw: json.dumps({
            "status": "success",
            "source": "PubMed",
            "articles": [{"pmid": "30059262", "title": "CNS study"}],
        })
    }):
        updated, n_v, n_f, _ = verify_citations(cites)
    assert updated[0]["verified"] is True
    assert n_v == 1 and n_f == 0


def test_perioperative_safety_replay_verifies_success_json():
    cites = [_cite(
        "Local perioperative holding DB: bevacizumab",
        tool_name="perioperative_safety_skill",
        tool_args={"drug_name": "bevacizumab", "procedure_type": "craniotomy"},
    )]
    updated, n_v, n_f, _ = verify_citations(cites)
    assert updated[0]["verified"] is True
    assert n_v == 1 and n_f == 0


def test_drug_interaction_replay_verifies_success_json_without_live_network():
    cites = [_cite(
        "NLM RxNav Interaction API: osimertinib + dexamethasone",
        tool_name="drug_interaction_skill",
        tool_args={"drug_a": "osimertinib", "drug_b": "dexamethasone"},
    )]
    with patch("skills.drug_interaction_skill.check_drug_interaction",
               return_value="✅ 未发现 'osimertinib' 与 'dexamethasone' 之间的临床明显相互作用。"):
        updated, n_v, n_f, _ = verify_citations(cites)
    assert updated[0]["verified"] is True
    assert n_v == 1 and n_f == 0


def test_json_tool_no_hits_fails():
    cites = [_cite("local_cns_penetration_db", tool_name="mock_json_tool", tool_args={"x": "y"})]
    with patch.dict(CITATION_TOOL_REGISTRY, {"mock_json_tool": lambda **kw: json.dumps({"status": "no_hits"})}):
        updated, n_v, n_f, _ = verify_citations(cites)
    assert updated[0]["verified"] is False
    assert n_v == 0 and n_f == 1


def test_fetch_evidence_passage_json_hit_verifies():
    cites = [_cite(
        "NCCN_CNS lines 1742-1748",
        tool_name="fetch_evidence_passage",
        tool_args={"corpus_id": "nccn_cns", "start_line": 1742, "end_line": 1748},
    )]
    with patch.dict(CITATION_TOOL_REGISTRY, {
        "fetch_evidence_passage": lambda **kw: json.dumps({
            "hits": [{"text": "wbrt: STANDARD DOSES INCLUDE 30 gY IN 10 FRACTIONS"}],
            "stop": None,
        })
    }):
        updated, n_v, n_f, _ = verify_citations(cites)
    assert updated[0]["verified"] is True
    assert n_v == 1 and n_f == 0


def test_pubmed_citation_with_tool_replays_instead_of_skipping():
    cites = [_cite(
        "PMID:40919674",
        tool_name="pubmed_search_skill",
        tool_args={"query": "lazertinib CNS penetration", "max_results": 5},
    )]
    def fake_pubmed(**kw):
        assert kw == {"queries": ["lazertinib CNS penetration"], "max_results_per_query": 5}
        return json.dumps({
            "status": "success",
            "articles": [{"pmid": "40919674", "title": "Lazertinib CNS penetration"}],
        })

    with patch.dict(CITATION_TOOL_REGISTRY, {
        "pubmed_search_skill": fake_pubmed
    }):
        updated, n_v, n_f, n_s = verify_citations(cites)
    assert updated[0]["verified"] is True
    assert n_v == 1 and n_f == 0 and n_s == 0


def test_legacy_search_pubmed_tool_name_is_canonicalized():
    cites = [_cite(
        "PMID:36454580",
        tool_name="search_pubmed.py",
        tool_args={"query": "capecitabine CNS", "max_results": 5},
    )]
    def fake_pubmed(**kw):
        assert kw == {"queries": ["capecitabine CNS"], "max_results_per_query": 5}
        return json.dumps({
            "status": "success",
            "articles": [{"pmid": "36454580", "title": "capecitabine CNS"}],
        })

    with patch.dict(CITATION_TOOL_REGISTRY, {
        "pubmed_search_skill": fake_pubmed
    }):
        updated, n_v, n_f, n_s = verify_citations(cites)
    assert updated[0]["tool_name"] == "pubmed_search_skill"
    assert updated[0]["verified"] is True
    assert n_v == 1 and n_f == 0 and n_s == 0


def test_pubmed_success_with_empty_articles_fails():
    cites = [_cite(
        "PMID:40919674",
        tool_name="pubmed_search_skill",
        tool_args={"query": "missing", "max_results": 5},
    )]
    def fake_pubmed(**kw):
        assert kw == {"queries": ["missing"], "max_results_per_query": 5}
        return json.dumps({"status": "success", "articles": []})

    with patch.dict(CITATION_TOOL_REGISTRY, {
        "pubmed_search_skill": fake_pubmed
    }):
        updated, n_v, n_f, _ = verify_citations(cites)
    assert updated[0]["verified"] is False
    assert n_v == 0 and n_f == 1


def test_oncokb_success_without_actionable_content_fails():
    cites = [_cite(
        "OncoKB EGFR exon 19 deletion",
        tool_name="oncokb_query_skill",
        tool_args={"gene": "EGFR", "alteration": "exon 19 deletion", "tumor_type": "NSCLC"},
    )]
    with patch.dict(CITATION_TOOL_REGISTRY, {
        "oncokb_query_skill": lambda **kw: json.dumps({
            "status": "success",
            "highest_sensitive_level": None,
            "highest_resistance_level": None,
            "oncogenic": "Unknown",
            "therapy_options": [],
        })
    }):
        updated, n_v, n_f, _ = verify_citations(cites)
    assert updated[0]["verified"] is False
    assert n_v == 0 and n_f == 1


def test_oncokb_no_annotation_result_class_fails():
    cites = [_cite(
        "OncoKB SMARCA4 splice variant no annotation",
        tool_name="oncokb_query_skill",
        tool_args={"gene": "SMARCA4", "alteration": "c.356-2A>T", "tumor_type": "NSCLC"},
    )]
    with patch.dict(CITATION_TOOL_REGISTRY, {
        "oncokb_query_skill": lambda **kw: json.dumps({
            "status": "no_hits",
            "result_class": "no_oncokb_annotation",
            "highest_sensitive_level": None,
            "highest_resistance_level": None,
            "oncogenic": "Unknown",
            "therapy_options": [],
        })
    }):
        updated, n_v, n_f, _ = verify_citations(cites)
    assert updated[0]["verified"] is False
    assert n_v == 0 and n_f == 1


def test_negative_oncokb_error_citation_is_uncertainty_not_egr_denominator():
    cites = [_cite(
        "OncoKB API error: 401 Unauthorized",
        tool_name="oncokb_query_skill",
        tool_args={"gene": "EGFR", "alteration": "L858R", "tumor_type": "NSCLC"},
    )]
    cites[0]["claim"] = "OncoKB API error; targeted therapy evidence was not retrieved."
    cites[0]["source_core_summary"] = "OncoKB API error 401 Unauthorized."

    updated, n_v, n_f, n_s = verify_citations(cites)

    assert updated[0]["verified"] is False
    assert updated[0]["excluded_from_egr"] is True
    assert "Negative/error evidence record" in updated[0]["verification_warning"]
    assert n_v == 0 and n_f == 0 and n_s == 1
    assert compute_egr(updated) == 1.0


def test_negative_no_hit_citation_does_not_penalize_positive_egr():
    cites = [
        {
            "claim": "Guideline supports WBRT 30 Gy/10 fractions.",
            "citation": "NCCN CNS 2026 BMET-A",
            "verified": True,
            "citation_type": "guideline",
        },
        {
            "claim": "No successful evidence retrieval for a conditional drug option.",
            "citation": "Tool not executed in this session / no hits",
            "verified": False,
            "citation_type": "uncertainty_log",
        },
    ]

    assert compute_egr(cites) == 1.0


def test_clinical_reasoning_missing_quantification_excluded_from_egr():
    cites = [
        {
            "claim": "If mass effect worsens, surgical urgency should increase.",
            "citation": "Clinical reasoning based on mass effect escalation; missing midline shift quantification.",
            "verified": False,
            "citation_type": "pubmed",
            "source_core_summary": "imaging-specialist: mass effect not measurable from provided text.",
        }
    ]

    updated, n_v, n_f, n_s = verify_citations(cites)

    assert updated[0]["excluded_from_egr"] is True
    assert n_v == 0 and n_f == 0 and n_s == 1
    assert compute_egr(updated) == 1.0


def test_oncokb_biological_annotation_only_can_verify_biology_claim():
    cites = [_cite(
        "OncoKB KRAS G12V oncogenic gain-of-function",
        tool_name="oncokb_query_skill",
        tool_args={"gene": "KRAS", "alteration": "G12V", "tumor_type": "Colorectal Cancer"},
    )]
    with patch.dict(CITATION_TOOL_REGISTRY, {
        "oncokb_query_skill": lambda **kw: json.dumps({
            "status": "success",
            "result_class": "biological_annotation_only",
            "highest_sensitive_level": None,
            "highest_resistance_level": None,
            "oncogenic": "Oncogenic",
            "mutation_effect": "Gain-of-function",
            "therapy_options": [],
        })
    }):
        updated, n_v, n_f, _ = verify_citations(cites)
    assert updated[0]["verified"] is True
    assert n_v == 1 and n_f == 0


def test_clinical_trials_tool_uses_trials_field_for_success():
    cites = [_cite(
        "ClinicalTrials.gov NCT123",
        tool_name="clinical_trials_search_skill",
        tool_args={"condition": "melanoma", "biomarker": "BRAF V600E", "max_results": 1},
    )]
    with patch.dict(CITATION_TOOL_REGISTRY, {
        "clinical_trials_search_skill": lambda **kw: json.dumps({
            "status": "success",
            "trials": [{"nct_id": "NCT123", "title": "BRAF trial"}],
        })
    }):
        updated, n_v, n_f, _ = verify_citations(cites)
    assert updated[0]["verified"] is True
    assert n_v == 1 and n_f == 0


# ── mixed batch ───────────────────────────────────────────────────────────────

def test_mixed_batch():
    cites = [
        _cite("Patient MRI observation"),                               # observation → verified
        _cite("PMID:12345678"),                                         # PMID → skipped
        _cite("NCCN_CNS.md brain mets-a", "search_nccn", {"query": "SRS"}),  # tool → verified
        _cite("EANOeESMO.md", tool_name=None),                         # no tool → failed
    ]
    with patch.dict(CITATION_TOOL_REGISTRY, {"search_nccn": lambda **kw: "SRS is recommended"}):
        updated, n_v, n_f, n_s = verify_citations(cites)

    assert updated[0]["verified"] is True
    assert updated[1]["verified"] is False
    assert updated[2]["verified"] is True
    assert updated[3]["verified"] is False
    assert n_v == 2 and n_f == 1 and n_s == 1


# ── compute_egr ───────────────────────────────────────────────────────────────

def test_egr_all_verified():
    cites = [{"verified": True}, {"verified": True}]
    assert compute_egr(cites) == 1.0

def test_egr_none_verified():
    cites = [{"verified": False}, {"verified": False}]
    assert compute_egr(cites) == 0.0

def test_egr_partial():
    cites = [{"verified": True}, {"verified": False}, {"verified": True}, {"verified": False}]
    assert compute_egr(cites) == 0.5

def test_egr_empty():
    assert compute_egr([]) == 0.0

def test_egr_rounds_to_4_decimal_places():
    cites = [{"verified": True}] * 2 + [{"verified": False}]
    assert compute_egr(cites) == round(2 / 3, 4)


def test_egr_excludes_patient_observation_na_only():
    cites = [
        {"citation": "Patient MRI observation", "evidence_level": "N/A", "verified": True},
        {"citation": "DailyMed drug label", "citation_type": "drug_label", "evidence_level": "N/A", "verified": False},
    ]
    assert compute_egr(cites) == 0.0


def test_external_na_gets_ebm_warning_but_replays_tool():
    cites = [_cite(
        "DailyMed/openFDA drug label",
        tool_name="drug_label_lookup_skill",
        tool_args={"drug_name": "cetuximab"},
    )]
    cites[0]["evidence_level"] = "N/A"
    cites[0]["citation_type"] = "drug_label"
    with patch.dict(CITATION_TOOL_REGISTRY, {
        "drug_label_lookup_skill": lambda **kw: json.dumps({
            "status": "success",
            "label_source": "DailyMed",
            "safety_sections": {"warnings": ["infusion reactions"]},
        })
    }):
        updated, n_v, n_f, _ = verify_citations(cites)
    assert updated[0]["verified"] is True
    assert updated[0]["ebm_level_correctness"] is False
    assert "N/A is reserved" in updated[0]["verification_warning"]
    assert n_v == 1 and n_f == 0


def test_drug_label_replay_failure_uses_preserved_positive_summary():
    cites = [_cite(
        "DailyMed/openFDA drug label: TAGRISSO",
        tool_name="drug_label_lookup_skill",
        tool_args={"drug_name": "osimertinib"},
    )]
    cites[0]["citation_type"] = "drug_label"
    cites[0]["evidence_level"] = "Drug label"
    cites[0]["source_core_summary"] = (
        "Osimertinib label warns about QTc prolongation, cardiomyopathy, and ILD/pneumonitis; "
        "monitor ECG/QTc and pulmonary symptoms."
    )
    with patch.dict(CITATION_TOOL_REGISTRY, {
        "drug_label_lookup_skill": lambda **kw: json.dumps({"status": "error", "reason": "api_failure"})
    }):
        updated, n_v, n_f, _ = verify_citations(cites)

    assert updated[0]["verified"] is True
    assert "original tool result was preserved" in updated[0]["verification_warning"]
    assert n_v == 1 and n_f == 0


def test_oncokb_replay_failure_uses_preserved_positive_summary():
    cites = [_cite(
        "OncoKB EGFR exon 19 deletion Level 1",
        tool_name="oncokb_query_skill",
        tool_args={"gene": "EGFR", "alteration": "exon 19 deletion", "tumor_type": "lung adenocarcinoma"},
    )]
    cites[0]["citation_type"] = "oncokb"
    cites[0]["evidence_level"] = "OncoKB Level 1"
    cites[0]["source_core_summary"] = (
        "OncoKB returned highest_sensitive_level=LEVEL_1 for EGFR exon 19 deletion in NSCLC "
        "with matched therapy options."
    )
    with patch.dict(CITATION_TOOL_REGISTRY, {
        "oncokb_query_skill": lambda **kw: json.dumps({"status": "error", "reason": "api_failure"})
    }):
        updated, n_v, n_f, _ = verify_citations(cites)

    assert updated[0]["verified"] is True
    assert "original tool result was preserved" in updated[0]["verification_warning"]
    assert n_v == 1 and n_f == 0
