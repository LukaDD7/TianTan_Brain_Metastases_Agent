from core.duration_handoff import duration_handoff_gaps
from core.v9_orchestrator_graph import _duration_handoff_requests


def duration_claim(claim_id="po_e02"):
    return {
        "claim_id": claim_id, "source_agent": "primary-oncology-specialist",
        "claim": "既往阿来替尼后劳拉替尼研究：中位PFS 12.2个月（95%CI 6.9-22.1），DOR未达到；CNS亚组ORR 47%。",
        "citation": "PMID:41949116", "source_core_summary": "Median progression-free survival was 12.2 months.",
    }


def alignment(claim_id="po_e02", **kwargs):
    return {
        "claim_id": claim_id, "evidence_ids": [claim_id], "physical_replay_status": "not_checked",
        "semantic_support_status": "direct", "patient_applicability": "extrapolated",
        "population_and_setting": "one prior second-generation ALK TKI", "route_and_combination": "lorlatinib",
        "cns_state_and_endpoint": "总体PFS 12.2个月，不是CNS-PFS或个人控制期。",
        "evidence_type": "systemic_outcome", "limitations_or_extrapolation": "晚于病历；需明确限制。", **kwargs,
    }


def test_case24_type_duration_source_is_returned_for_specific_chair_handoff():
    report = {"systemic_assessment": {"evidence_alignment": [alignment()]},
              "mdt_consensus": "条件讨论后续治疗", "claim_citations": []}
    gaps = duration_handoff_gaps(report, [duration_claim()])
    assert len(gaps) == 1 and gaps[0]["claim_id"] == "po_e02"
    assert "REF-X" in gaps[0]["instruction"]
    requests = _duration_handoff_requests({"sa_outputs": [], "source_evidence_pool": [duration_claim()],
                                           "duration_handoff_gaps": gaps})
    assert requests[0]["agent"] == "orchestrator" and requests[0]["finding_id"] == "duration_handoff_po_e02"


def test_used_duration_source_does_not_require_duplicate_citation():
    report = {"systemic_assessment": {"evidence_alignment": [alignment()]},
              "mdt_consensus": "研究总体PFS 12.2个月，不是个人期限。", "claim_citations": [{"claim_id": "po_e02"}]}
    assert duration_handoff_gaps(report, [duration_claim()]) == []


def test_no_matching_duration_evidence_does_not_create_a_gate_or_fake_value():
    report = {"systemic_assessment": {"evidence_alignment": [alignment(semantic_support_status="uncertain")]},
              "claim_citations": []}
    assert duration_handoff_gaps(report, [duration_claim()]) == []
    assert duration_handoff_gaps(report, []) == []


def test_duration_claim_without_alignment_is_not_silently_lost():
    report = {"systemic_assessment": {"evidence_alignment": []}, "claim_citations": []}
    gaps = duration_handoff_gaps(report, [duration_claim("po_e07")])
    assert [gap["claim_id"] for gap in gaps] == ["po_e07"]


def test_unrelated_month_interval_is_not_an_outcome_value():
    report = {"systemic_assessment": {"evidence_alignment": []}, "claim_citations": []}
    source = {"claim_id": "po_e01", "claim": "该研究纳入既往治疗3个月的患者，评估安全性。"}
    assert duration_handoff_gaps(report, [source]) == []


def test_graph_auditor_rejects_truncated_outcome_source_not_chair_handoff():
    report = {"systemic_assessment": {"evidence_alignment": []}, "claim_citations": []}
    audit = {"clinical_findings": [{
        "finding_id": "audit_po_e07_truncated", "semantic_support": "unsupported",
        "patient_applicability": "uncertain", "evidence_ids": ["po_e07"],
    }]}
    assert duration_handoff_gaps(report, [duration_claim("po_e07")], audit) == []


def test_auditor_partial_or_uncertain_applicability_does_not_hide_duration_gap():
    report = {"systemic_assessment": {"evidence_alignment": []}, "claim_citations": []}
    audit = {"clinical_findings": [{
        "finding_id": "needs_more_support", "semantic_support": "partial",
        "patient_applicability": "uncertain", "evidence_ids": ["po_e07"],
    }]}
    assert duration_handoff_gaps(report, [duration_claim("po_e07")], audit)[0]["claim_id"] == "po_e07"


def test_cited_outcome_value_must_also_appear_in_clinical_text():
    report = {"systemic_assessment": {"evidence_alignment": []},
              "mdt_consensus": "可参考劳拉替尼研究，但人群有限。", "claim_citations": [{"claim_id": "po_e02"}]}
    gaps = duration_handoff_gaps(report, [duration_claim()])
    assert len(gaps) == 1 and gaps[0]["already_cited"] is True
    report["treatment_options"] = [{"rationale": "该人群总体中位PFS 12.2个月；不是CNS-PFS或个人期限。"}]
    assert duration_handoff_gaps(report, [duration_claim()]) == []


def test_duration_rejection_and_cns_boundary_are_explicit_handoff_closure():
    source = duration_claim()
    report = {"systemic_assessment": {"evidence_alignment": []},
              "mdt_consensus": "总体中位PFS 12.2个月来自既往二代ALK-TKI人群，不是CNS-PFS，不能预测本例；不适用当前决策。",
              "claim_citations": [{"claim_id": "po_e02"}]}
    assert duration_handoff_gaps(report, [source]) == []


def test_os_cannot_close_pfs_with_same_numeric_value():
    source = {**duration_claim(), "claim": "该队列中位PFS 12.2个月。"}
    report = {"systemic_assessment": {"evidence_alignment": []},
              "mdt_consensus": "总体OS 12.2个月。", "claim_citations": [{"claim_id": "po_e02"}]}
    assert len(duration_handoff_gaps(report, [source])) == 1


def test_non_proportional_endpoint_expression_is_matched_conservatively():
    source = {**duration_claim(), "claim": "Median progression-free survival was 12.2 months (95% CI 6.9-22.1)."}
    report = {"systemic_assessment": {"evidence_alignment": []},
              "mdt_consensus": "研究总体中位PFS 12.2个月，非个人期限。", "claim_citations": [{"claim_id": "po_e02"}]}
    assert duration_handoff_gaps(report, [source]) == []


def test_exposure_or_adverse_event_onset_is_not_a_treatment_outcome():
    report = {"systemic_assessment": {"evidence_alignment": []}, "claim_citations": []}
    source = {"claim_id": "ph_e01", "claim": "The median time to onset of any CNS effect was 1.4 months."}
    assert duration_handoff_gaps(report, [source]) == []


def test_non_duration_recommendation_is_not_forced_into_duration_handoff():
    report = {"systemic_assessment": {"evidence_alignment": [alignment(cns_state_and_endpoint="未评估")]}, "claim_citations": []}
    assert duration_handoff_gaps(report, [{"claim_id": "po_e02", "claim": "指南推荐劳拉替尼。"}]) == []
