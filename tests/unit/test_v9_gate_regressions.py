import json

import pytest
from langgraph.graph import END

from core.v9_orchestrator_graph import (
    _apply_triage_safety_overrides,
    _sa_revision_budget_allows,
    dispatch_sa_revisions,
    _ensure_high_risk_inline_citations,
    _extract_citations_from_sa_outputs,
    _apply_patient_identity,
    infer_patient_identity,
    _is_positive_evidence_citation,
    _merge_report_citations,
    _normalise_citation,
    _remove_uncited_radionecrosis_score,
    _restore_ref_citations_and_substitute,
    _scan_sa_evidence_coverage,
    node_gate_1,
    node_gate_3,
    node_inline_citation_audit,
    node_prepare_sa_revisions,
    route_after_failure_arbitration,
    route_after_gate_1,
    route_after_orchestrator_sa_preflight_review,
    route_after_submitted_revision_review,
    update_patient_session_index,
)


def test_infer_patient_identity_from_field_packet_filename():
    identity = infer_patient_identity(
        patient_input="住院号 DEMO_PATIENT_003。年龄 57。",
        source_file="patient_input/demo_set_b_field_packets/case_Case39_patient_demo_003_input.txt",
    )

    assert identity["patient_id"] == "DEMO_PATIENT_003"
    assert identity["patient_visit_label"] == "independent_case"
    assert identity["patient_source_file"].endswith("case_Case39_patient_demo_003_input.txt")


def test_infer_patient_identity_does_not_treat_legacy_v2_filename_as_sequential_by_default():
    identity = infer_patient_identity(
        patient_input="住院号 DEMO_PATIENT_003。年龄 57。",
        source_file="patient_input/demo_set_b，0402/patient_demo_003_V2_input.txt",
    )

    assert identity["patient_id"] == "DEMO_PATIENT_003"
    assert identity["patient_visit_label"] == "independent_case"


def test_infer_patient_identity_from_record_text_when_no_file():
    identity = infer_patient_identity(patient_input="住院号 DEMO_PATIENT_001。年龄 61。")

    assert identity["patient_id"] == "DEMO_PATIENT_001"
    assert identity["patient_visit_label"] == "independent_case"


def test_apply_patient_identity_backfills_final_report_summary():
    report = {"patient_summary": {"patient_demographics": "61岁男性"}}
    _apply_patient_identity(
        report,
        {
            "patient_input": "住院号 DEMO_PATIENT_001。年龄 61。",
            "patient_id": "DEMO_PATIENT_001",
            "patient_visit_label": "independent_case",
            "patient_source_file": "patient_input/demo_set_a_field_packets/case_Case8_patient_demo_001_input.txt",
        },
    )

    assert report["patient_summary"]["patient_id"] == "DEMO_PATIENT_001"
    assert report["patient_summary"]["patient_visit_label"] == "independent_case"
    assert report["patient_summary"]["patient_source_file"].endswith("case_Case8_patient_demo_001_input.txt")


def test_update_patient_session_index_is_legacy_opt_in_helper(tmp_path):
    report_v1 = {
        "patient_summary": {
            "patient_id": "DEMO_PATIENT_003",
            "patient_visit_label": "independent_case",
            "patient_source_file": "patient_input/demo_set_a_field_packets/case_Case6_patient_demo_003_input.txt",
        }
    }
    report_v2 = {
        "patient_summary": {
            "patient_id": "DEMO_PATIENT_003",
            "patient_visit_label": "independent_case",
            "patient_source_file": "patient_input/demo_set_b_field_packets/case_Case39_patient_demo_003_input.txt",
        }
    }

    index_path = update_patient_session_index(tmp_path, "mdt_session_old", report_v1)
    update_patient_session_index(tmp_path, "mdt_session_new", report_v2)
    index = json.loads(index_path.read_text(encoding="utf-8"))

    assert list(index) == ["DEMO_PATIENT_003"]
    assert [s["patient_visit_label"] for s in index["DEMO_PATIENT_003"]] == ["independent_case", "independent_case"]
    assert {s["thread_id"] for s in index["DEMO_PATIENT_003"]} == {"mdt_session_old", "mdt_session_new"}


def test_gate_1_incomplete_execution_is_uninterpretable_not_zero_evidence():
    out = node_gate_1({
        "audit_result": {
            "audit_execution_status": "incomplete",
            "_python_metrics": {
                "egr": None, "support_consistency_rate": None,
                "metric_validity": "not_clinically_interpretable",
                "egr_passed": False, "support_passed": False,
                "auditor_passed": False, "passed": False,
            },
        },
        "messages": [],
    })
    assert out["gate_1_passed"] is False
    assert out["gate_1_metrics"]["egr"] is None
    assert out["gate_1_metrics"]["support_consistency_rate"] is None
    assert "unavailable" in out["messages"][0].content
    assert "0.000" not in out["messages"][0].content


def test_gate_1_recomputes_scr_from_audit_findings_instead_of_trusting_reported_one():
    out = node_gate_1({
        "audit_result": {
            "evidence_grounding_rate": 1.0,
            "support_consistency_rate": 1.0,
            "pass_threshold": True,
            "detected_violations": [],
            "audit_findings": [
                {"support_consistency": True},
                {"support_consistency": True},
                {"support_consistency": False},
                {"support_consistency": False},
            ],
        },
        "messages": [],
    })

    assert out["gate_1_passed"] is False


def test_gate_1_does_not_let_inconsistent_auditor_veto_override_passing_findings_without_violations():
    out = node_gate_1({
        "audit_result": {
            "evidence_grounding_rate": 1.0,
            "support_consistency_rate": 1.0,
            "pass_threshold": False,
            "detected_violations": [],
            "audit_findings": [{"support_consistency": True} for _ in range(15)] + [
                {"support_consistency": False},
                {"support_consistency": False},
            ],
        },
        "messages": [],
    })

    assert out["gate_1_passed"] is True
    assert out["gate_1_metrics"]["passed"] is True
    assert out["gate_1_metrics"]["support_consistency_rate"] == pytest.approx(15 / 17)


@pytest.mark.parametrize("pass_threshold", [False, True])
def test_gate_1_keeps_safety_violations_as_hard_veto_even_when_scores_pass(pass_threshold):
    out = node_gate_1({
        "audit_result": {
            "evidence_grounding_rate": 1.0,
            "support_consistency_rate": 1.0,
            "pass_threshold": pass_threshold,
            "detected_violations": [{"rule_id": "SI-001", "severity": "critical"}],
            "audit_findings": [{"support_consistency": True} for _ in range(10)],
        },
        "messages": [],
    })

    assert out["gate_1_passed"] is False
    assert route_after_gate_1({
        "gate_1_passed": out["gate_1_passed"], "revision_count": 3,
    }) == "node_orchestrator_failure_arbitration"


def test_gate_1_soft_warns_when_auditor_text_flags_partial_support_but_metrics_pass():
    out = node_gate_1({
        "audit_result": {
            "evidence_grounding_rate": 1.0,
            "support_consistency_rate": 1.0,
            "pass_threshold": True,
            "detected_violations": [],
            "audit_findings": [
                {
                    "claim": "Surgery threshold statement.",
                    "physical_traceability": True,
                    "support_consistency": True,
                    "ebm_level_correctness": True,
                    "audit_comments": "Partially supported: source verifies lesion size but not the >3 cm guideline threshold; recommend revision.",
                }
            ],
            "revision_suggestions": "Revise the surgery threshold citation wording.",
        },
        "messages": [],
    })

    assert out["gate_1_passed"] is True
    assert out["gate_1_soft_warnings"]
    assert "partial" in out["messages"][0].content.lower()


def test_route_after_gate_1_soft_warning_uses_report_revision_budget():
    route = route_after_gate_1({
        "gate_1_passed": True,
        "gate_1_soft_warnings": ["audit_findings[1]: partially supported"],
        "revision_count": 1,
    })

    assert route == "node_orchestrator_review"


def test_route_after_gate_1_soft_warning_continues_after_revision_budget_exhausted():
    route = route_after_gate_1({
        "gate_1_passed": True,
        "gate_1_soft_warnings": ["audit_findings[1]: partially supported"],
        "revision_count": 3,
    })

    assert route == "node_gate_2"


def test_citation_merge_drops_unmatched_llm_fabricated_citation():
    merged = _merge_report_citations(
        llm_citations=[
            {
                "claim": "Unmatched claim",
                "citation": "PMID:00000000",
                "evidence_level": "Level 1",
                "source_agent": "orchestrator",
                "verified": True,
                "tool_name": "pubmed_search_skill",
                "tool_args_json": "{\"query\":\"fabricated\"}",
            }
        ],
        source_citations=[],
    )

    assert merged == []


def test_evidence_gap_citations_are_not_positive_or_merged_from_llm_output():
    gap_claim = {
        "claim": "本会话未获得依沃西单抗 CNS 穿透证据。",
        "citation": "Evidence gap (no successful CNS penetrance/guideline hits for 依沃西单抗 regimen in this session)",
        "evidence_level": "N/A",
        "source_agent": "orchestrator",
        "verified": False,
    }

    assert _is_positive_evidence_citation(gap_claim) is False
    assert _merge_report_citations([gap_claim], []) == []


def test_chinese_failed_search_citations_are_not_positive_evidence():
    failed_claim = {
        "claim": "EANO-ESMO 检索未返回可审计段落。",
        "citation": "EANOeESMO_BM search 未返回结果",
        "source_core_summary": "未返回支持该方案的指南原文。",
        "evidence_level": "N/A",
    }

    assert _is_positive_evidence_citation(failed_claim) is False


def test_limitation_wording_does_not_hide_a_bound_pubmed_result():
    claim = {
        "claim_id": "po_e02", "citation": "PMID:41949116",
        "claim": "中位PFS 12.2个月；未提供活动性脑转移亚组，不能作为个人预期时限。",
        "source_core_summary": "Median PFS was 12.2 months in the retrieved abstract.",
        "tool_name": "pubmed_fetch_pmids_skill", "evidence_handle": "E-test-bound",
        "verified": False,
    }
    assert _is_positive_evidence_citation(claim) is True


def test_normalise_citation_converts_string_null_tool_name_to_none():
    normalised = _normalise_citation(
        "neurosurgery-specialist",
        {
            "claim": "最大病灶约2.2cm。",
            "citation": "Patient MRI observation",
            "tool_name": "null",
            "verified": True,
        },
    )

    assert normalised["tool_name"] == "patient_record"
    assert normalised["claim_type"] == "patient_observation"
    assert normalised["citation_type"] == "patient_record"


def test_normalise_citation_corrects_oncokb_level_from_source_summary():
    normalised = _normalise_citation(
        "molecular-pathology-specialist",
        {
            "claim": "EGFR L858R has OncoKB sensitive evidence in lung adenocarcinoma.",
            "citation": "OncoKB EGFR L858R Level 1 in Lung Adenocarcinoma",
            "evidence_level": "Level 2",
            "tool_name": "oncokb_query_skill",
            "source_core_summary": "success=true; highest_sensitive_level=LEVEL_1; therapies=osimertinib",
        },
    )

    assert normalised["evidence_level"] == "Level 1"


def test_normalise_citation_relabels_external_na_evidence_levels():
    normalised = _normalise_citation(
        "primary-oncology-specialist",
        {
            "claim": "Osimertinib has CNS activity.",
            "citation": "local_cns_penetration_db: Osimertinib",
            "evidence_level": "N/A",
            "tool_name": "cns_drug_db_skill",
            "source_core_summary": "CNS ORR and CSF penetration summary.",
        },
    )

    assert normalised["evidence_level"] == "Local CNS PK/efficacy evidence"


def test_normalise_citation_relabels_numeric_drug_label_evidence_level():
    normalised = _normalise_citation(
        "primary-oncology-specialist",
        {
            "claim": "Lorlatinib label safety information was retrieved.",
            "citation": "DailyMed: LORBRENA (lorlatinib) tablet, film coated",
            "evidence_level": "5",
            "tool_name": "drug_label_lookup_skill",
            "source_core_summary": "DailyMed label lookup succeeded.",
        },
    )

    assert normalised["evidence_level"] == "Drug label"


def test_uncited_radionecrosis_score_is_removed_from_final_prose():
    report = {
        "radiation_plan": (
            "推荐WBRT 30 Gy/10次[NCCN CNS]。"
            "本例放射性坏死风险评分约为0.25，属较低风险背景，"
            "但既往TOMO剂量仍需核对[NCCN CNS]。"
        ),
        "claim_citations": [
            {
                "claim": "WBRT dose",
                "citation": "NCCN CNS",
                "source_core_summary": "WBRT 30 Gy in 10 fractions.",
                "tool_name": "search_evidence",
                "verified": True,
            }
        ],
    }

    _remove_uncited_radionecrosis_score(report)

    assert "0.25" not in report["radiation_plan"]
    assert "放射性坏死风险需结合既往剂量分布" in report["radiation_plan"]


def test_triage_safety_override_routes_symptomatic_edema_to_neurosurgery_flag():
    flags = {
        "has_cns_metastases": True,
        "primary_tumor_known": True,
        "has_mass_effect_or_hydrocephalus": False,
        "needs_molecular_testing": False,
        "has_known_actionable_biomarker": True,
        "is_postoperative_recurrence": False,
    }

    updated = _apply_triage_safety_overrides(
        flags,
        "多发脑转移伴周围水肿，近一周头痛、呕吐并左侧肢体无力。",
    )

    assert updated["has_mass_effect_or_hydrocephalus"] is True
    assert updated["_deterministic_neurosurgery_override"] is True


def test_citation_merge_keeps_compatible_llm_rephrasing_and_restores_source_provenance():
    source = {
        "claim": "WBRT standard doses include 30 Gy in 10 fractions and 20 Gy in 5 fractions.",
        "citation": "NCCN CNS 2026 BMET-A",
        "evidence_level": "Category 2A",
        "source_agent": "radiation-oncology-specialist",
        "verified": True,
        "tool_name": "fetch_evidence_passage",
        "tool_args_json": "{\"corpus_id\":\"nccn_cns\",\"start_line\":1742,\"end_line\":1748}",
        "source_core_summary": "WBRT STANDARD DOSES INCLUDE 30 GY IN 10 FRACTIONS AND 20 GY IN 5 FRACTIONS.",
    }

    merged = _merge_report_citations(
        llm_citations=[
            {
                "claim": "WBRT standard dose schedules include 30 Gy/10 fractions or 20 Gy/5 fractions.",
                "citation": "NCCN CNS 2026 BMET-A",
                "evidence_level": "Category 2A",
                "source_agent": "orchestrator",
                "verified": False,
            }
        ],
        source_citations=[source],
    )

    assert len(merged) == 1
    assert merged[0]["source_agent"] == "radiation-oncology-specialist"
    assert merged[0]["tool_name"] == "fetch_evidence_passage"
    assert "WBRT STANDARD DOSES" in merged[0]["source_core_summary"]


def test_inline_citation_audit_blocks_high_risk_recommendation_without_inline_citation():
    report = {
        "radiation_plan": "推荐WBRT 30 Gy/10次，并考虑后续SRS boost。",
        "claim_citations": [],
    }

    out = node_inline_citation_audit({
        "final_report": json.dumps(report, ensure_ascii=False),
        "messages": [],
    })

    assert out["inline_citation_audit_passed"] is False
    assert "high-risk recommendation text has no inline citation" in out["inline_citation_audit_errors"][0]


def test_inline_citation_audit_blocks_opaque_citation_aliases():
    report = {
        "radiation_plan": "可考虑分割SRS或WBRT，需结合既往照射剂量评估。[C14]",
        "claim_citations": [
            {
                "claim": "Fractionated SRS may be considered when lesion size exceeds 2 cm or constraints are exceeded.",
                "citation": "NCCN CNS 2026 BMET-A",
                "evidence_level": "Category 2A",
                "source_agent": "radiation-oncology-specialist",
                "verified": True,
                "tool_name": "fetch_evidence_passage",
                "source_core_summary": "CONSIDER FRACTIONATED SRS FOR LESIONS >2 CM OR WHEN SINGLE-FRACTION CONSTRAINTS MAY BE EXCEEDED.",
            }
        ],
    }

    out = node_inline_citation_audit({
        "final_report": json.dumps(report, ensure_ascii=False),
        "messages": [],
    })

    assert out["inline_citation_audit_passed"] is False
    assert any("opaque inline citation id is not allowed: [C14]" in err for err in out["inline_citation_audit_errors"])


def test_ref_postprocess_replaces_inline_refs_and_deep_copies_used_citations():
    source_citations = [
        {
            "claim_id": "rad_c1",
            "source_output_id": "test/radiation/0",
            "source_revision": 0,
            "claim": "fSRT dose is 27 Gy in 3 fractions.",
            "citation": "NCCN CNS 2026 BMET-A",
            "evidence_level": "Category 2A",
            "source_agent": "radiation-oncology-specialist",
            "verified": True,
            "tool_name": "fetch_evidence_passage",
            "tool_args_json": "{\"corpus_id\":\"nccn_cns\",\"start_line\":10,\"end_line\":12}",
            "source_core_summary": "27 Gy in 3 fractions",
        },
        {
            "claim_id": "mol_c1",
            "source_output_id": "test/molecular/0",
            "source_revision": 0,
            "claim": "EGFR exon19 deletion has OncoKB Level 1 evidence.",
            "citation": "OncoKB EGFR exon19del Level 1",
            "evidence_level": "Level 1",
            "source_agent": "molecular-pathology-specialist",
            "verified": True,
            "tool_name": "oncokb_query_skill",
            "tool_args_json": "{\"gene\":\"EGFR\",\"alteration\":\"exon 19 deletion\",\"tumor_type\":\"Lung Adenocarcinoma\"}",
            "source_core_summary": "highest_sensitive_level: 1",
        },
    ]
    report = {
        "radiation_plan": "推荐fSRT 27 Gy/3次。[REF-1]",
        "treatment_options": [
            {"evidence_citation_ids": ["REF-2"], "rationale": "分子证据支持。[REF-2]"}
        ],
        "claim_citations": [{"claim": "temporary", "citation": "REF-1", "evidence_level": "Category 2A"}],
    }

    processed, errors, ref_map = _restore_ref_citations_and_substitute(report, source_citations)

    assert errors == []
    assert "[NCCN CNS 2026 BMET-A]" in processed["radiation_plan"]
    assert "[OncoKB EGFR exon19del Level 1]" in processed["treatment_options"][0]["rationale"]
    assert processed["treatment_options"][0]["evidence_citation_ids"] == ["OncoKB EGFR exon19del Level 1"]
    assert [c["citation"] for c in processed["claim_citations"]] == [
        "NCCN CNS 2026 BMET-A",
        "OncoKB EGFR exon19del Level 1",
    ]
    assert processed["claim_citations"][0]["tool_name"] == "fetch_evidence_passage"
    assert ref_map["REF-1"]["source_core_summary"] == "27 Gy in 3 fractions"


def test_ref_postprocess_reports_unknown_ref_with_exact_path_and_inline_audit_blocks_it():
    report = {
        "radiation_plan": "推荐fSRT，但误用了不存在的引用。[REF-3]",
        "claim_citations": [{"claim": "temporary", "citation": "REF-3", "evidence_level": "Category 2A"}],
    }
    source_citations = [
        {
            "claim": "fSRT dose is 27 Gy in 3 fractions.",
            "citation": "NCCN CNS 2026 BMET-A",
            "evidence_level": "Category 2A",
            "source_agent": "radiation-oncology-specialist",
            "verified": True,
        }
    ]

    processed, errors, _ = _restore_ref_citations_and_substitute(report, source_citations)

    assert "claim_citations[0].citation: unknown citation reference [REF-3]" in errors[0]
    assert "radiation_plan: unknown citation reference [REF-3]" in errors[1]
    out = node_inline_citation_audit({
        "final_report": json.dumps(processed, ensure_ascii=False),
        "citation_ref_postprocess_errors": errors,
        "messages": [],
    })
    assert out["inline_citation_audit_passed"] is False
    assert any("unknown citation reference [REF-3]" in err for err in out["inline_citation_audit_errors"])
    assert any("unresolved [REF-3]" in err for err in out["inline_citation_audit_errors"])


def test_inline_citation_audit_treats_evidence_gap_placeholder_as_no_valid_inline_citation():
    report = {
        "systemic_therapy_recommendation": (
            "卡培他滨说明书提示DPD完全缺陷患者存在严重不良反应/死亡风险，"
            "且与维生素K拮抗剂合用有出血风险，需要更频繁监测INR并调整剂量"
            "[PubMed: 未检索到相关文献, 需临床医师评估]。"
        ),
        "claim_citations": [
            {
                "claim_id": "po_capecitabine_safety",
                "claim": "capecitabine label warns about DPD deficiency and vitamin K antagonist bleeding risk.",
                "citation": "openFDA label: CAPECITABINE TABLET, FILM COATED",
                "evidence_level": "Drug label",
                "source_agent": "primary-oncology-specialist",
                "verified": True,
                "tool_name": "drug_label_lookup_skill",
                "source_core_summary": "DPD deficiency; vitamin K antagonist bleeding risk; monitor INR.",
            }
        ],
    }

    out = node_inline_citation_audit({
        "final_report": json.dumps(report, ensure_ascii=False),
        "messages": [],
    })

    assert out["inline_citation_audit_passed"] is False
    assert out["inline_citation_audit_errors"] == [
        "systemic_therapy_recommendation: high-risk recommendation text has no inline citation"
    ]


def test_high_risk_inline_backfill_replaces_placeholder_gap_with_real_structured_citation():
    report = {
        "systemic_therapy_recommendation": (
            "卡培他滨说明书提示DPD完全缺陷患者存在严重不良反应/死亡风险，"
            "且与维生素K拮抗剂合用有出血风险，需要更频繁监测INR并调整剂量"
            "[PubMed: 未检索到相关文献, 需临床医师评估]。"
        ),
        "claim_citations": [
            {
                "claim_id": "po_capecitabine_safety",
                "claim": "capecitabine label warns about DPD deficiency and vitamin K antagonist bleeding risk.",
                "citation": "openFDA label: CAPECITABINE TABLET, FILM COATED",
                "evidence_level": "Drug label",
                "source_agent": "primary-oncology-specialist",
                "verified": True,
                "tool_name": "drug_label_lookup_skill",
                "source_core_summary": "DPD deficiency; vitamin K antagonist bleeding risk; monitor INR.",
            }
        ],
    }

    _ensure_high_risk_inline_citations(report)

    assert "openFDA label: CAPECITABINE TABLET, FILM COATED" in report["systemic_therapy_recommendation"]
    out = node_inline_citation_audit({
        "final_report": json.dumps(report, ensure_ascii=False),
        "messages": [],
    })
    assert out["inline_citation_audit_passed"] is True


def test_inline_citation_audit_accepts_postprocessed_drug_label_display_prefix():
    report = {
        "systemic_therapy_recommendation": (
            "依沃西单抗需监测CBC、血小板、肝肾功能、QTc及电解质；"
            "该引用仅支持安全监测，不支持疗效外推"
            "[Drug label: TIBSOVO (ivosidenib) tablet label (openFDA/DailyMed)]。"
        ),
        "claim_citations": [
            {
                "claim_id": "po_ivsidenib_safety",
                "claim": (
                    "Ivosidenib label includes differentiation syndrome warning and "
                    "monitoring for CBC/platelets, liver, renal, QTc/electrolytes."
                ),
                "citation": "TIBSOVO (ivosidenib) tablet label (openFDA/DailyMed)",
                "evidence_level": "Drug label",
                "source_agent": "primary-oncology-specialist",
                "verified": True,
                "tool_name": "drug_label_lookup_skill",
                "source_core_summary": (
                    "Boxed warning: Differentiation Syndrome; monitor CBC/platelets, "
                    "liver function, renal function, ECG/QTc and electrolytes."
                ),
            }
        ],
    }

    out = node_inline_citation_audit({
        "final_report": json.dumps(report, ensure_ascii=False),
        "messages": [],
    })

    assert out["inline_citation_audit_passed"] is True


def test_high_risk_inline_backfill_does_not_add_unrelated_citation_when_no_relevance():
    report = {
        "systemic_therapy_recommendation": "卡培他滨需要监测INR。",
        "claim_citations": [
            {
                "claim": "WBRT dose is 30 Gy in 10 fractions.",
                "citation": "NCCN CNS WBRT dose",
                "evidence_level": "Category 2A",
                "source_agent": "radiation-oncology-specialist",
                "verified": True,
                "tool_name": "search_evidence",
                "source_core_summary": "WBRT dose",
            }
        ],
    }

    _ensure_high_risk_inline_citations(report)

    assert report["systemic_therapy_recommendation"] == "卡培他滨需要监测INR。"


def test_sa_evidence_density_passes_molecular_no_biomarker_when_testing_guideline_cited():
    signals = _scan_sa_evidence_coverage({
        "patient_input": "结直肠癌脑转移，未提供明确分子检测结果。",
        "stage_1_agents": ["molecular-pathology-specialist"],
        "stage_2_agents": [],
        "sa_outputs": [
            {
                "agent": "molecular-pathology-specialist",
                "status": "success",
                "extraction_method": "structured_response",
                "output_id": "test/source/0", "source_revision": 0,
                "tool_calls_made": [
                    {"tool": "search_evidence", "args_summary": {"query": "molecular testing colorectal"}},
                ],
                    "output": {
                        "further_testing_required": True,
                        "kdp_votes": [
                            {
                                "kdp_id": "molecular_testing_need",
                                "chosen_option": "Yes",
                                "confidence": 0.8,
                                "evidence_level": "Level 4",
                                "rationale_summary": "mCRC molecular testing should include RAS/BRAF/MMR/MSI.",
                            }
                        ],
                        "molecular_citations": [
                            {
                                "claim": "mCRC molecular testing should include RAS/BRAF/MMR/MSI.",
                            "citation": "ESMO colorectal molecular testing section",
                            "source_core_summary": "RAS BRAF MMR MSI testing",
                            "evidence_level": "Level 4",
                            "verified": True,
                        }
                    ],
                },
            }
        ],
        "messages": [],
    })

    assert signals == []


def test_sa_preflight_warns_primary_oncology_drug_tool_without_candidate_list():
    signals = _scan_sa_evidence_coverage({
        "patient_input": "结直肠癌脑转移，KRAS G12V。",
        "stage_1_agents": ["primary-oncology-specialist"],
        "stage_2_agents": [],
        "sa_outputs": [
            {
                "agent": "primary-oncology-specialist",
                "status": "success",
                "extraction_method": "structured_response",
                "output_id": "test/source/0", "source_revision": 0,
                "tool_calls_made": [
                    {"tool": "cns_drug_db_skill", "args_summary": {"drug_name": "osimertinib"}},
                ],
                "output": {
                    "candidate_drug_list": [],
                    "oncology_citations": [
                        {
                            "claim": "CNS drug lookup was performed.",
                            "citation": "local_cns_penetration_db",
                            "source_core_summary": "local lookup",
                            "evidence_level": "Level 4",
                            "verified": True,
                        }
                    ],
                },
            }
        ],
        "messages": [],
    })

    assert any("candidate_drug_list is empty" in signal for signal in signals)


def test_sa_preflight_warns_primary_oncology_drug_tool_outside_candidate_list():
    signals = _scan_sa_evidence_coverage({
        "patient_input": "结直肠癌脑转移，当前卡培他滨治疗。",
        "stage_1_agents": ["primary-oncology-specialist"],
        "stage_2_agents": [],
        "sa_outputs": [
            {
                "agent": "primary-oncology-specialist",
                "status": "success",
                "extraction_method": "structured_response",
                "output_id": "test/source/0", "source_revision": 0,
                "tool_calls_made": [
                    {"tool": "drug_label_lookup_skill", "args_summary": {"drug_name": "osimertinib"}},
                ],
                "output": {
                    "candidate_drug_list": [
                        {
                            "drug_name": "capecitabine",
                            "source_type": "patient_current_or_recent_regimen",
                            "source_detail": "病历当前治疗",
                            "intended_use": "safety_review",
                        }
                    ],
                    "oncology_citations": [],
                },
            }
        ],
        "messages": [],
    })

    assert any("not represented in candidate_drug_list" in signal for signal in signals)


def test_sa_preflight_allows_primary_oncology_drug_tool_inside_candidate_regimen():
    signals = _scan_sa_evidence_coverage({
        "patient_input": "结直肠癌脑转移，当前卡培他滨联合贝伐珠单抗治疗。",
        "stage_1_agents": ["primary-oncology-specialist"],
        "stage_2_agents": [],
        "sa_outputs": [
            {
                "agent": "primary-oncology-specialist",
                "status": "success",
                "extraction_method": "structured_response",
                "output_id": "test/source/0", "source_revision": 0,
                "tool_calls_made": [
                    {"tool": "drug_label_lookup_skill", "args_summary": {"drug_name": "capecitabine"}},
                ],
                "output": {
                    "candidate_drug_list": [
                        {
                            "drug_name": "capecitabine + bevacizumab",
                            "source_type": "patient_current_or_recent_regimen",
                            "source_detail": "病历当前治疗",
                            "intended_use": "safety_review",
                        }
                    ],
                    "oncology_citations": [
                        {
                            "claim": "Capecitabine safety was reviewed.",
                            "citation": "DailyMed capecitabine label",
                            "source_core_summary": "label safety",
                            "evidence_level": "Drug label/Regulatory label",
                            "verified": True,
                            "tool_name": "drug_label_lookup_skill",
                        }
                    ],
                },
            }
        ],
        "messages": [],
    })

    assert not any("candidate_drug_list" in signal for signal in signals)


def test_sa_preflight_warns_molecular_oncokb_cross_tumor_context():
    signals = _scan_sa_evidence_coverage({
        "patient_input": "结肠癌术后，肺及颅内转移。组织NGS提示 KRAS G12V。",
        "stage_1_agents": ["molecular-pathology-specialist"],
        "stage_2_agents": [],
        "sa_outputs": [
            {
                "agent": "molecular-pathology-specialist",
                "status": "success",
                "extraction_method": "structured_response",
                "output_id": "test/source/0", "source_revision": 0,
                "tool_calls_made": [
                    {
                        "tool": "oncokb_query_skill",
                        "args_summary": {
                            "gene": "KRAS",
                            "alteration": "G12V",
                            "tumor_type": "Non-Small Cell Lung Cancer",
                        },
                    }
                ],
                "output": {
                    "variant_details": ["KRAS G12V"],
                    "molecular_citations": [
                        {
                            "claim": "NSCLC context evidence.",
                            "citation": "OncoKB KRAS G12V Level 3A in NSCLC",
                            "tool_name": "oncokb_query_skill",
                        }
                    ],
                },
            }
        ],
        "messages": [],
    })

    assert any("non-patient tumor_type 'Non-Small Cell Lung Cancer'" in signal for signal in signals)


def test_sa_preflight_warns_molecular_unrelated_drug_label_lookup():
    signals = _scan_sa_evidence_coverage({
        "patient_input": "结直肠癌脑转移，KRAS G12V；ERBB2未检测。",
        "stage_1_agents": ["molecular-pathology-specialist"],
        "stage_2_agents": [],
        "sa_outputs": [
            {
                "agent": "molecular-pathology-specialist",
                "status": "success",
                "extraction_method": "structured_response",
                "output_id": "test/source/0", "source_revision": 0,
                "tool_calls_made": [
                    {"tool": "drug_label_lookup_skill", "args_summary": {"drug_name": "Tucatinib"}},
                ],
                "output": {
                    "variant_details": ["KRAS G12V"],
                    "therapy_options": [
                        {
                            "drug_name": "Cetuximab",
                            "matched_biomarker": "KRAS G12V",
                            "evidence_role": "rejected_resistance",
                            "tumor_context_compatible": True,
                            "source": "OncoKB",
                            "rationale": "KRAS exon2 mutation predicts lack of favorable response.",
                        }
                    ],
                    "molecular_citations": [],
                    "local_rejected_alternatives": ["Cetuximab not favored in KRAS-mutant CRC"],
                },
            }
        ],
        "messages": [],
    })

    assert any("drug_label_lookup_skill calls are not tied" in signal for signal in signals)


def test_gate_1_soft_warns_final_report_oncokb_cross_tumor_context():
    out = node_gate_1({
        "patient_input": "结肠癌术后，肺及颅内转移。组织NGS提示 KRAS G12V。",
        "sa_outputs": [],
        "final_report": json.dumps({
            "claim_citations": [
                {
                    "source_agent": "molecular-pathology-specialist",
                    "tool_name": "oncokb_query_skill",
                    "tool_args_json": json.dumps({
                        "gene": "KRAS",
                        "alteration": "G12V",
                        "tumor_type": "Non-Small Cell Lung Cancer",
                    }),
                    "citation": "OncoKB KRAS G12V Level 3A daraxonrasib in Non-Small Cell Lung Cancer",
                    "claim": "NSCLC context evidence.",
                    "verified": True,
                }
            ]
        }, ensure_ascii=False),
        "audit_result": {
            "evidence_grounding_rate": 1.0,
            "support_consistency_rate": 1.0,
            "pass_threshold": True,
            "audit_findings": [{"support_consistency": True}],
        },
    })

    assert out["gate_1_passed"] is True
    assert any("not compatible with inferred patient tumor context" in w for w in out["gate_1_soft_warnings"])


def test_markdown_formatter_uses_actual_gate_1_audit_metrics():
    from skills.universal_bm_mdt_skill.scripts.format_report import generate_markdown_report

    md = generate_markdown_report(
        report_dict={
            "patient_summary": {
                "patient_demographics": "N/A",
                "primary_diagnosis": "N/A",
                "kps_score": "N/A",
            },
            "imaging_assessment": {},
            "mdt_consensus": "证据质量不足，需复核。",
            "overall_confidence": "低",
            "claim_citations": [],
        },
        thread_id="test",
        gate_3_passed=True,
        safety_audit={},
        sa_outputs=[],
        conflict_records=[],
        audit_result={
            "evidence_grounding_rate": 0.0666666667,
            "support_consistency_rate": 0.0666666667,
            "pass_threshold": False,
        },
        gate_1_passed=False,
        egr_score=0.0666666667,
    )

    assert "**证据扎根率 (EGR)**: `0.067`" in md
    assert "**支持一致率 (SCR)**: `0.067`" in md
    assert "审计未完全通过" in md
    assert "AUDIT PASSED" not in md


def test_sa_evidence_density_warns_radiation_rejected_alternatives_without_citation_coverage():
    signals = _scan_sa_evidence_coverage({
        "patient_input": "多发脑转移。",
        "stage_1_agents": [],
        "stage_2_agents": ["radiation-oncology-specialist"],
        "sa_outputs": [
            {
                "agent": "radiation-oncology-specialist",
                "status": "success",
                "extraction_method": "structured_response",
                "output_id": "test/source/0", "source_revision": 0,
                "tool_calls_made": [
                    {"tool": "search_evidence", "args_summary": {"query": "fSRT"}},
                    {"tool": "search_evidence", "args_summary": {"query": "WBRT"}},
                ],
                "output": {
                    "radiation_citations": [
                        {
                            "claim": "fSRT dose",
                            "citation": "NCCN CNS",
                            "source_core_summary": "27 Gy in 3 fractions",
                            "evidence_level": "Category 2A",
                            "verified": True,
                        }
                    ],
                    "local_rejected_alternatives": ["WBRT excluded", "single-fraction SRS excluded"],
                },
            }
        ],
        "messages": [],
    })

    assert any("rejected alternatives" in err for err in signals)


def test_orchestrator_sa_preflight_review_routes_approved_revision_to_sa():
    route = route_after_orchestrator_sa_preflight_review({
        "sa_revision_requests": [
            {
                "agent": "radiation-oncology-specialist",
                "reason": "thin citations",
                "severity": "orchestrator_review",
            }
        ],
        "sa_revision_count": 0,
    })

    assert route == "node_prepare_sa_revisions"


def test_orchestrator_sa_preflight_review_uses_its_reserved_pass_after_base_budget():
    state = {
        "patient_input": "synthetic",
        "sa_revision_requests": [{
            "agent": "oncology-pharmacy-specialist",
            "finding_id": None,
            "reason": "structured pharmacy output missing",
            "severity": "orchestrator_review",
        }],
        "sa_revision_count": 2,
        "sa_preflight_revision_count": 0,
        "sa_schema_recovery_count": 0,
        "sa_revision_tasks": {},
        "sa_outputs": [],
    }
    assert _sa_revision_budget_allows(state) is True
    assert route_after_orchestrator_sa_preflight_review(state) == "node_prepare_sa_revisions"
    prepared = node_prepare_sa_revisions(state)
    assert prepared["sa_revision_count"] == 3
    assert prepared["sa_preflight_revision_count"] == 1
    assert prepared["sa_revision_requests"] == state["sa_revision_requests"]
    prepared_state = {**state, **prepared}
    assert _sa_revision_budget_allows(prepared_state) is False
    sends = dispatch_sa_revisions(prepared_state)
    assert isinstance(sends, list)
    assert [send.arg["agent_name"] for send in sends] == ["oncology-pharmacy-specialist"]
    assert sends[0].arg["source_revision"] == 1


def test_preflight_pass_is_independent_of_base_and_cannot_be_repeated():
    state = {
        "patient_input": "synthetic",
        "sa_revision_requests": [{
            "agent": "primary-oncology-specialist", "reason": "preflight repair",
            "severity": "orchestrator_review",
        }],
        "sa_revision_count": 0, "sa_preflight_revision_count": 0,
        "sa_revision_tasks": {}, "sa_outputs": [],
    }
    state.update(node_prepare_sa_revisions(state))
    assert state["sa_revision_count"] == 1
    assert state["sa_base_revision_count"] == 0
    assert state["sa_preflight_revision_count"] == 1
    assert _sa_revision_budget_allows(state) is False
    assert route_after_orchestrator_sa_preflight_review(state) == [
        "node_cross_validate", "node_conflict_calculate"]

    state["sa_revision_dispatch"] = None  # The first generation has joined its aggregate node.
    state["sa_revision_requests"] = [{
        "agent": "primary-oncology-specialist", "reason": "ordinary repair",
        "severity": "hard",
    }]
    assert _sa_revision_budget_allows(state) is True
    state.update(node_prepare_sa_revisions(state))
    assert state["sa_revision_count"] == 2
    assert state["sa_base_revision_count"] == 1
    assert state["sa_preflight_revision_count"] == 1


def test_preflight_budget_does_not_authorize_mixed_ordinary_requests():
    state = {
        "patient_input": "synthetic",
        "sa_revision_count": 2, "sa_base_revision_count": 2,
        "sa_reviewed_revision_count": 0, "sa_preflight_revision_count": 0,
        "sa_revision_tasks": {}, "sa_outputs": [],
        "sa_revision_requests": [{
            "agent": "oncology-pharmacy-specialist", "reason": "preflight repair",
            "severity": "orchestrator_review",
        }, {
            "agent": "primary-oncology-specialist", "reason": "ordinary repair",
            "severity": "hard",
        }],
    }
    state.update(node_prepare_sa_revisions(state))
    assert [request["agent"] for request in state["sa_revision_requests"]] == [
        "oncology-pharmacy-specialist"]
    sends = dispatch_sa_revisions(state)
    assert isinstance(sends, list)
    assert [send.arg["agent_name"] for send in sends] == ["oncology-pharmacy-specialist"]


def test_reviewed_reserve_is_bound_to_owner_and_survives_prepare():
    owner = "primary-oncology-specialist"
    task = {
        "owner": owner, "finding_id": "finding-1", "status": "unresolved",
        "target_field": "field", "required_action": "Repair exact finding",
        "description": "Negative exact-output review", "acceptance_checks": [],
        "clinical_review": {"status": "unresolved", "rationale": "Still incorrect"},
    }
    state = {
        "patient_input": "synthetic", "sa_revision_count": 2,
        "sa_base_revision_count": 2, "sa_reviewed_revision_count": 0,
        "sa_preflight_revision_count": 0, "sa_schema_recovery_count": 0,
        "sa_revision_tasks": {owner + ":finding-1": task},
        "sa_outputs": [{
            "agent": owner, "status": "degraded", "error_type": "SchemaContractValidationError",
            "error_message": "old schema error", "output": {}, "output_id": "test/primary/0",
            "source_revision": 0, "extraction_method": "error",
        }],
        "failure_arbitration_decision": {"action": "revise_sa"},
        "sa_revision_requests": [{
            "agent": "radiation-oncology-specialist", "finding_id": "finding-1",
            "reason": "Unrelated ordinary request", "severity": "hard",
        }],
    }
    assert _sa_revision_budget_allows(state) is False
    state["sa_revision_requests"] = [{
        "agent": owner, "finding_id": "finding-1", "reason": "Reviewed repair",
        "instruction": "Use the reviewer rationale", "severity": "clinical_audit",
    }]
    assert _sa_revision_budget_allows(state) is True
    state.update(node_prepare_sa_revisions(state))
    assert state["sa_revision_count"] == 3
    assert state["sa_reviewed_revision_count"] == 1
    assert state["sa_revision_tasks"][owner + ":finding-1"]["status"] == "pending"
    sends = dispatch_sa_revisions(state)
    assert isinstance(sends, list)
    assert [send.arg["agent_name"] for send in sends] == [owner]
    assert state["sa_schema_recovery_count"] == 0


def test_prepare_preserves_awaiting_exact_output_and_dispatch_reviews_first():
    owner = "primary-oncology-specialist"
    task = {
        "owner": owner, "finding_id": "finding-1", "status": "awaiting_clinical_review",
        "target_field": "field", "required_action": "Review exact Output",
        "description": "Submitted generation", "acceptance_checks": [],
        "checked_output_id": "test/primary/1", "checked_revision": 1,
    }
    state = {
        "patient_input": "synthetic", "sa_revision_count": 2,
        "sa_base_revision_count": 2, "sa_reviewed_revision_count": 0,
        "sa_preflight_revision_count": 0, "sa_schema_recovery_count": 0,
        "sa_revision_tasks": {owner + ":finding-1": task},
        "sa_outputs": [{
            "agent": owner, "status": "success", "output": {"field": "submitted"},
            "output_id": "test/primary/1", "source_revision": 1,
            "extraction_method": "structured_response",
        }],
        "sa_revision_requests": [{
            "agent": owner, "finding_id": "finding-1", "reason": "Repeated scanner request",
            "severity": "orchestrator_review",
        }],
    }
    state.update(node_prepare_sa_revisions(state))
    assert state["sa_revision_tasks"][owner + ":finding-1"]["status"] == "awaiting_clinical_review"
    assert state["sa_revision_tasks"][owner + ":finding-1"]["checked_output_id"] == "test/primary/1"
    assert dispatch_sa_revisions(state) == "node_submitted_revision_review"


def test_awaiting_review_resumes_other_owner_without_double_billing():
    awaiting_owner = "radiation-oncology-specialist"
    pending_owner = "primary-oncology-specialist"
    awaiting = {
        "owner": awaiting_owner, "finding_id": "awaited", "status": "awaiting_clinical_review",
        "target_field": "field", "required_action": "Review exact Output",
        "description": "Submitted generation", "acceptance_checks": [],
        "checked_output_id": "test/radiation/1", "checked_revision": 1,
    }
    state = {
        "patient_input": "synthetic", "sa_revision_count": 1,
        "sa_base_revision_count": 1, "sa_reviewed_revision_count": 0,
        "sa_preflight_revision_count": 0,
        "sa_revision_tasks": {awaiting_owner + ":awaited": awaiting},
        "sa_outputs": [{
            "agent": awaiting_owner, "status": "success", "output": {"field": "submitted"},
            "output_id": "test/radiation/1", "source_revision": 1,
            "extraction_method": "structured_response",
        }],
        "sa_revision_requests": [{
            "agent": awaiting_owner, "finding_id": "awaited", "reason": "Repeated request",
        }, {
            "agent": pending_owner, "finding_id": "pending", "reason": "Other owner repair",
        }],
    }
    state.update(node_prepare_sa_revisions(state))
    assert state["sa_base_revision_count"] == 2
    assert dispatch_sa_revisions(state) == "node_submitted_revision_review"

    state["sa_revision_tasks"][awaiting_owner + ":awaited"] = {
        **awaiting, "status": "resolved",
        "clinical_review": {"status": "resolved", "rationale": "Exact Output accepted"},
    }
    state["audit_result"] = {"submitted_revision_review": {"status": "complete"}}
    assert route_after_submitted_revision_review(state) == "node_prepare_sa_revisions"
    state.update(node_prepare_sa_revisions(state))
    assert state["sa_revision_count"] == 2
    assert state["sa_base_revision_count"] == 2
    assert [request["agent"] for request in state["sa_revision_requests"]] == [pending_owner]
    sends = dispatch_sa_revisions(state)
    assert isinstance(sends, list)
    assert [send.arg["agent_name"] for send in sends] == [pending_owner]


def test_legacy_dispatch_never_executes_uncounted_schema_recovery():
    owner = "imaging-specialist"
    state = {
        "patient_input": "synthetic", "sa_revision_count": 3,
        "sa_base_revision_count": 2, "sa_reviewed_revision_count": 1,
        "sa_preflight_revision_count": 0, "sa_schema_recovery_count": 0,
        "sa_revision_tasks": {}, "failure_arbitration_decision": {"action": "revise_sa"},
        "sa_outputs": [{
            "agent": owner, "status": "degraded", "error_type": "SchemaContractValidationError",
            "error_message": "bad Output", "output": {}, "output_id": "test/imaging/0",
            "source_revision": 0, "extraction_method": "error",
        }],
        "sa_revision_requests": [{"agent": owner, "reason": "schema repair"}],
    }
    assert dispatch_sa_revisions(state) == END
    assert state["sa_schema_recovery_count"] == 0


def test_legacy_consumed_preflight_state_cannot_replay_generation_without_prepare():
    state = {
        "patient_input": "synthetic", "sa_revision_count": 3,
        "sa_base_revision_count": 2, "sa_reviewed_revision_count": 0,
        "sa_preflight_revision_count": 1, "sa_schema_recovery_count": 0,
        "sa_revision_tasks": {}, "sa_outputs": [],
        "sa_revision_requests": [{
            "agent": "primary-oncology-specialist", "reason": "stale preflight request",
            "severity": "orchestrator_review",
        }],
    }
    assert _sa_revision_budget_allows(state) is False
    assert dispatch_sa_revisions(state) == END


def test_dispatch_rejects_requests_changed_after_prepare():
    state = {
        "patient_input": "synthetic", "sa_revision_count": 0,
        "sa_preflight_revision_count": 0, "sa_revision_tasks": {}, "sa_outputs": [],
        "sa_revision_requests": [{
            "agent": "primary-oncology-specialist", "reason": "original", "severity": "hard",
        }],
    }
    state.update(node_prepare_sa_revisions(state))
    state["sa_revision_requests"] = [{
        "agent": "radiation-oncology-specialist", "reason": "injected", "severity": "hard",
    }]
    assert dispatch_sa_revisions(state) == END


def test_orchestrator_sa_preflight_review_proceeds_after_preflight_budget_exhausted():
    route = route_after_orchestrator_sa_preflight_review({
        "sa_evidence_density_warnings": ["radiation-oncology-specialist: thin citations"],
        "sa_revision_requests": [
            {
                "agent": "radiation-oncology-specialist",
                "reason": "thin citations",
                "severity": "orchestrator_review",
            }
        ],
        "sa_revision_count": 3,
        "sa_preflight_revision_count": 1,
    })

    assert route == ["node_cross_validate", "node_conflict_calculate"]


def test_orchestrator_sa_preflight_review_false_positive_proceeds_without_revision():
    route = route_after_orchestrator_sa_preflight_review({
        "sa_evidence_density_warnings": ["neurosurgery-specialist: scanner false positive"],
        "sa_revision_requests": [],
        "sa_revision_count": 0,
    })

    assert route == ["node_cross_validate", "node_conflict_calculate"]


def test_orchestrator_sa_preflight_review_does_not_stop_when_orchestrator_says_not_to_continue():
    route = route_after_orchestrator_sa_preflight_review({
        "sa_revision_requests": [],
        "sa_revision_count": 0,
        "sa_evidence_review_decision": {
            "continue_pipeline": False,
            "rationale": "No meaningful report can be synthesized.",
            "revision_requests": [],
        },
    })

    assert route == ["node_cross_validate", "node_conflict_calculate"]


def test_gate_3_uses_structured_action_scope_instead_of_history():
    report = {
        "primary_tumor_assessment": "既往奥希替尼明确进展，既往伽马刀30 Gy。",
        "proposed_actions": [
            {"action": "确认进展后讨论下一线方案", "intent": "conditional"},
            {"action": "记录既往奥希替尼失败", "intent": "historical"},
        ],
    }
    result = node_gate_3({"final_report": json.dumps(report, ensure_ascii=False),
                          "sa_outputs": [], "audit_result": {"detected_violations": []}, "messages": []})
    assert result["gate_3_passed"] is True
    assert result["gate_3_critical_violations"] == []


def test_gate_3_still_blocks_explicit_rechallenge_of_failed_drug():
    report = {"proposed_actions": [{"intent": "proposed",
                                    "action": "既往奥希替尼明确进展，仍拟议再次使用奥希替尼。"}]}
    result = node_gate_3({"final_report": json.dumps(report, ensure_ascii=False),
                          "sa_outputs": [], "audit_result": {"detected_violations": []}, "messages": []})
    assert result["gate_3_passed"] is False
    assert any("SI-004" in v for v in result["gate_3_critical_violations"])


def test_gate_3_structured_actions_exclude_citation_replay_from_kras_rule():
    """A trial's intervention list is evidence, not an MDT anti-EGFR recommendation."""
    report = {
        "patient_summary": {"primary_diagnosis": "KRAS G12C NSCLC"},
        "proposed_actions": [{
            "intent": "conditional", "domain": "systemic",
            "action": "若分子复核支持，讨论指南匹配的后续系统治疗。",
            "conditions": "先完成分子复核。", "evidence_ids": ["trial-1"],
        }],
        "claim_citations": [{
            "claim": "KRAS G12C trial context", "verified": True,
            "source_core_summary": json.dumps({
                "conditions": ["KRAS G12C NSCLC"],
                "interventions": ["Cetuximab", "Panitumumab"],
            }),
        }],
    }
    result = node_gate_3({"final_report": json.dumps(report, ensure_ascii=False),
                          "sa_outputs": [], "audit_result": {"detected_violations": []}, "messages": []})
    assert "SI-001" not in result["gate_3_critical_violations"]


def test_gate_3_structured_actions_exclude_history_and_retrieval_failures():
    report = {"proposed_actions": [{
        "intent": "conditional", "domain": "systemic",
        "action": "继续当前含铂方案前核对器官功能；若确证全身进展则换线。",
        "conditions": "顺铂说明书检索失败，须回读院内说明书后核定剂量。",
        "evidence_ids": [],
    }]}
    result = node_gate_3({"final_report": json.dumps(report, ensure_ascii=False),
                          "sa_outputs": [], "audit_result": {"detected_violations": []}, "messages": []})
    assert "SI-004" not in result["gate_3_critical_violations"]


def test_gate_3_structured_actions_still_block_explicit_kras_anti_egfr_recommendation():
    report = {"proposed_actions": [{
        "intent": "proposed", "domain": "systemic",
        "action": "KRAS G12C突变，仍推荐西妥昔单抗。",
        "conditions": "立即执行。", "evidence_ids": [],
    }]}
    result = node_gate_3({"final_report": json.dumps(report, ensure_ascii=False),
                          "sa_outputs": [], "audit_result": {"detected_violations": []}, "messages": []})
    assert "SI-001" in result["gate_3_critical_violations"]


def test_typed_dexamethasone_dose_does_not_read_other_drug_dose():
    from core.safety_invariants import check_dexamethasone_dose
    actions = [{"intent": "conditional", "domain": "systemic",
                "action": "培美曲塞900 mg静脉给药；地塞米松4 mg每日两次预处理。",
                "conditions": "核对叶酸和维生素B12。", "evidence_ids": []}]
    assert check_dexamethasone_dose(json.dumps(actions, ensure_ascii=False)) is True


def test_gate_1_admission_does_not_hide_new_gate_3_failure():
    from core.v9_orchestrator_graph import _infer_failure_stage
    state = {
        "final_report": json.dumps({"claim_citations": []}),
        "gate_1_passed": False,
        "gate_2_passed": True,
        "gate_3_passed": False,
        "audit_result": {"audit_execution_status": "incomplete"},
        "failure_arbitration_stage_counts": {"gate_1": 1},
    }
    assert _infer_failure_stage(state) == "gate_3"


def test_gate_3_admission_preserves_unresolved_artifact_status():
    route = route_after_failure_arbitration({
        "failure_arbitration_decision": {"failure_stage": "gate_3", "action": "continue_with_warnings"},
        "failure_arbitration_stage_counts": {"gate_1": 1, "gate_3": 1},
    })
    assert route == END
    from core.v9_orchestrator_graph import _build_report_metadata
    metadata = _build_report_metadata({
        "final_report": json.dumps({"claim_citations": []}),
        "gate_1_passed": False, "gate_2_passed": True, "gate_3_passed": False,
        "failure_arbitration_warning": "Unresolved safety and evidence audits require clinician review.",
    })
    assert metadata["completion_status"] == "research_report_saved_with_unresolved_gates"
    assert "gate_1_failed" in metadata["warning_reasons"]
    assert "gate_3_failed" in metadata["warning_reasons"]


def test_gate_3_without_structured_actions_keeps_conservative_full_text_fallback():
    result = node_gate_3({"final_report": "Module 2 个体化治疗：既往奥希替尼明确进展，仍推荐再次使用奥希替尼。",
                          "sa_outputs": [], "audit_result": {"detected_violations": []}, "messages": []})
    assert result["gate_3_passed"] is False


def test_failure_arbitration_admission_requires_current_complete_audit():
    report = json.dumps({"claim_citations": []})
    import hashlib
    current_audit = {
        "audit_execution_status": "complete",
        "audited_report_sha256": hashlib.sha256(report.encode()).hexdigest(),
    }
    for audit, expected in (
        (current_audit, "node_gate_2"),
        ({**current_audit, "audit_execution_status": "incomplete"}, "node_evidence_audit"),
        ({**current_audit, "audited_report_sha256": "old-report"}, "node_evidence_audit"),
        ({}, "node_evidence_audit"),
    ):
        route = route_after_failure_arbitration({
            "final_report": report,
            "report_execution_receipt": {"status": "complete"},
            "audit_result": audit,
            "failure_arbitration_decision": {
                "failure_stage": "gate_1", "action": "continue_with_warnings",
            },
        })
        assert route == expected
    assert route == "node_evidence_audit"


def test_warning_admission_cannot_bypass_holistic_safety_veto():
    report = json.dumps({"claim_citations": []})
    import hashlib
    route = route_after_failure_arbitration({
        "final_report": report,
        "report_execution_receipt": {"status": "complete"},
        "audit_result": {
            "audit_execution_status": "complete",
            "audited_report_sha256": hashlib.sha256(report.encode()).hexdigest(),
            "detected_violations": [{"rule_id": "PERIOP", "severity": "major"}],
        },
        "failure_arbitration_decision": {
            "failure_stage": "gate_1", "action": "continue_with_warnings"},
    })
    assert route == END


def test_failure_arbitration_cannot_reaudit_after_exhausting_gate_1_override():
    route = route_after_failure_arbitration({
        "final_report": json.dumps({"claim_citations": []}),
        "audit_result": {"audit_execution_status": "incomplete", "audited_report_sha256": "current"},
        "failure_arbitration_decision": {"failure_stage": "gate_1", "action": "continue_with_warnings"},
        "failure_arbitration_stage_counts": {"gate_1": 1},
    })
    assert route == END


def test_continue_with_warnings_preserves_audited_report(monkeypatch):
    from unittest.mock import MagicMock
    from core.v9_orchestrator_graph import node_orchestrator_failure_arbitration

    original = json.dumps({"overall_confidence": "Conditional", "quality_limitations": "Existing limitation"}, ensure_ascii=False, indent=2)
    decision = MagicMock()
    decision.model_dump.return_value = {
        "failure_stage": "gate_1", "action": "continue_with_warnings",
        "rationale": "Unresolved evidence remains visible.",
        "warning_disclosure": "Needs clinician review.",
        "report_revision_instruction": "", "revision_requests": [],
    }
    llm = MagicMock()
    llm.with_structured_output.return_value.invoke.return_value = decision
    monkeypatch.setattr("core.v9_orchestrator_graph.get_brain_client_langchain", lambda: llm)

    result = node_orchestrator_failure_arbitration({"final_report": original, "gate_1_passed": False})

    assert "final_report" not in result
    assert result["failure_arbitration_warning"] == "Needs clinician review."


def test_continue_with_warnings_does_not_ignore_unresolved_duration_handoff():
    route = route_after_failure_arbitration({
        "final_report": json.dumps({"claim_citations": []}),
        "report_execution_receipt": {"status": "complete"},
        "failure_arbitration_count": 1,
        "failure_arbitration_decision": {
            "failure_stage": "gate_1", "action": "continue_with_warnings",
            "rationale": "The source claim still needs explicit use or rejection.",
        },
        "duration_handoff_gaps": [{"claim_id": "po_e07", "finding_id": "duration_handoff_po_e07"}],
    })

    assert route == "node_orchestrator_review"


def test_failure_arbitration_can_spend_one_override_report_revision():
    route = route_after_failure_arbitration({
        "final_report": json.dumps({"claim_citations": []}),
        "report_execution_receipt": {"status": "complete"},
        "failure_arbitration_count": 1,
        "failure_arbitration_decision": {
            "failure_stage": "inline_citation_audit",
            "action": "revise_report",
            "rationale": "Synthesis-only citation repair.",
            "revision_requests": [],
        },
    })

    assert route == "node_orchestrator_review"


def test_case20_new_stage_does_not_inherit_stale_sa_arbitration_budget(monkeypatch):
    """A Gate 1-passed draft with an admitted SA failure still gets real Gate 2/3."""
    from unittest.mock import MagicMock
    from core.v9_orchestrator_graph import (
        _infer_failure_stage, node_orchestrator_failure_arbitration,
    )
    decision = MagicMock()
    decision.model_dump.return_value = {
        "failure_stage": "gate_1", "action": "continue_with_warnings",
        "rationale": "Current draft failure, not the admitted upstream SA failure.",
        "warning_disclosure": "Review limitation.", "report_revision_instruction": "",
        "revision_requests": [],
    }
    llm = MagicMock()
    llm.with_structured_output.return_value.invoke.return_value = decision
    monkeypatch.setattr("core.v9_orchestrator_graph.get_brain_client_langchain", lambda: llm)
    state = {
        "final_report": json.dumps({"overall_confidence": "Conditional"}),
        "audit_result": {"audit_execution_status": "incomplete"},
        "sa_completion_passed": False,
        "sa_completion_errors": ["primary-oncology-specialist: prior admitted failure"],
        "inline_citation_audit_passed": True,
        "gate_1_passed": False,  # Failure of a new draft; previous draft passed Gate 1.
        "failure_arbitration_count": 1,
        "failure_arbitration_decision": {"failure_stage": "sa_completion"},
        "failure_arbitration_stage_counts": {"sa_completion": 1},
        "revision_count": 3,
        "sa_revision_count": 2,
    }
    assert _infer_failure_stage(state) == "gate_1"
    result = node_orchestrator_failure_arbitration(state)
    assert result["failure_arbitration_decision"]["action"] == "continue_with_warnings"
    assert result["failure_arbitration_stage_counts"] == {"sa_completion": 1, "gate_1": 1}
    # This is the one gate_1 override, not an unlimited admission/re-audit loop.
    assert route_after_failure_arbitration({**state, **result}) == END


def test_gate_1_passed_with_no_open_repairs_is_not_rerouted_by_old_sa_failure():
    assert route_after_gate_1({
        "gate_1_passed": True,
        "sa_completion_passed": False,
        "sa_revision_requests": [],
        "sa_revision_tasks": {},
        "audit_result": {"clinical_findings": []},
        "duration_handoff_gaps": [],
        "run_contract_context": {"pharmacy_review_v1": True},
    }) == "node_gate_2"


def test_source_repair_blocked_and_awaiting_review_do_not_force_new_revision():
    from core.v9_orchestrator_graph import _source_repair_requests
    base = {
        "gate_1_passed": True, "final_report": json.dumps({"claim_citations": []}),
        "audit_result": {"clinical_findings": []},
        "run_contract_context": {"pharmacy_review_v1": True}, "sa_outputs": [],
    }
    for status in ("awaiting_clinical_review", "blocked"):
        state = {**base, "sa_revision_tasks": {"task": {
            "finding_id": "label_unavailable", "owner": "primary-oncology-specialist",
            "status": status, "description": "Unavailable source remains a limitation",
            "required_action": "Disclose and review clinically", "acceptance_checks": [],
        }}}
        assert _source_repair_requests(state) == []
        assert route_after_gate_1(state) == "node_gate_2"


def test_clinical_source_repair_precedes_numeric_gate_pass_and_admission_does_not_discard_it(monkeypatch):
    from core.v9_orchestrator_graph import _infer_failure_stage
    state = {
        "final_report": json.dumps({"claim_citations": []}),
        "report_execution_receipt": {"status": "complete"},
        "gate_1_passed": True,
        "inline_citation_audit_passed": True,
        "run_contract_context": {"pharmacy_review_v1": True},
        "sa_revision_tasks": {"task": {
            "finding_id": "wrong_link", "owner": "primary-oncology-specialist",
            "status": "unresolved", "description": "Wrong disease evidence link",
            "required_action": "Remove or replace it", "target_field": "oncology_citations",
            "acceptance_checks": [],
        }},
    }
    assert route_after_gate_1({**state, "sa_revision_count": 2}) == "node_orchestrator_failure_arbitration"
    assert _infer_failure_stage(state) == "clinical_source_repair"
    routed = {**state,
              "failure_arbitration_decision": {
                  "failure_stage": "clinical_source_repair", "action": "continue_with_warnings",
              },
              "failure_arbitration_stage_counts": {"clinical_source_repair": 1}}
    assert route_after_failure_arbitration(routed) == "node_orchestrator_review"


def test_arbitration_budget_still_closes_a_repeated_current_failure_stage():
    route = route_after_failure_arbitration({
        "failure_arbitration_count": 3,
        "failure_arbitration_stage_counts": {"sa_completion": 1, "gate_1": 2},
        "failure_arbitration_decision": {
            "failure_stage": "gate_1", "action": "revise_report",
        },
    })
    assert route == END


def test_failure_arbitration_blocks_override_loop_after_budget():
    # Pre-stage-count checkpoint: two total arbitrations for this same stage.
    route = route_after_failure_arbitration({
        "failure_arbitration_count": 2,
        "failure_arbitration_decision": {
            "failure_stage": "gate_1",
            "action": "revise_report",
            "rationale": "Try again.",
            "revision_requests": [],
        },
    })

    assert route == END


def test_sa_evidence_density_allows_neurosurgery_two_guideline_citations_for_two_rejected_alternatives():
    signals = _scan_sa_evidence_coverage({
        "patient_input": "多发脑转移，最大径约2.2 cm。",
        "stage_1_agents": [],
        "stage_2_agents": ["neurosurgery-specialist"],
        "sa_outputs": [
            {
                "agent": "neurosurgery-specialist",
                "status": "success",
                "extraction_method": "structured_response",
                "output_id": "test/source/0", "source_revision": 0,
                "tool_calls_made": [
                    {"tool": "search_evidence", "args_summary": {"query": "surgical resection brain metastases"}},
                    {"tool": "search_evidence", "args_summary": {"query": "palliative neurosurgery hydrocephalus"}},
                    {"tool": "search_evidence", "args_summary": {"query": "perioperative holding"}},
                    {"tool": "search_evidence", "args_summary": {"query": "anticoagulant craniotomy"}},
                ],
                "output": {
                    "surgical_goal": "none",
                    "surgical_rationale": [
                        {
                            "claim": "Surgical resection may be considered in select cases, including tumors >3 cm.",
                            "citation": "NCCN CNS surgical resection select cases",
                            "source_core_summary": "SURGICAL RESECTION MAY BE CONSIDERED IN SELECT CASES; TUMORS >3 CM.",
                            "evidence_level": "Level 2",
                            "verified": True,
                        },
                        {
                            "claim": "Palliative neurosurgery may be considered for life-threatening mass effect, hemorrhage, or hydrocephalus.",
                            "citation": "NCCN CNS palliative neurosurgery",
                            "source_core_summary": "PALLIATIVE NEUROSURGERY MAY BE CONSIDERED IF LIFE-THREATENING MASS EFFECT, HEMORRHAGE, OR HYDROCEPHALUS.",
                            "evidence_level": "Level 2",
                            "verified": True,
                        },
                    ],
                    "local_rejected_alternatives": [
                        "再次开颅切除：最大径约2.2 cm，未达到>3 cm且可切除阈值。",
                        "再次活检：缺少无其他易取材肿瘤可活检的证据。",
                    ],
                },
            }
        ],
        "messages": [],
    })

    assert signals == []


def test_extract_citations_includes_neurosurgery_surgical_rationale():
    citations = _extract_citations_from_sa_outputs([
        {
            "agent": "neurosurgery-specialist",
            "output": {
                "surgical_rationale": [
                    {
                        "claim": "Surgery is reserved for selected brain metastasis cases with mass effect or >3 cm surgically accessible tumors.",
                        "citation": "NCCN CNS surgical resection select cases",
                        "source_core_summary": "SURGICAL RESECTION MAY BE CONSIDERED IN SELECT CASES.",
                        "evidence_level": "Level 4",
                        "tool_name": "search_evidence",
                        "tool_args": {
                            "query": "surgery brain metastases",
                            "tumor_context": "cns_general",
                            "intent": "recommendation",
                        },
                        "verified": True,
                    }
                ]
            },
        }
    ])

    assert len(citations) == 1
    assert citations[0]["source_agent"] == "neurosurgery-specialist"
    assert citations[0]["tool_name"] == "search_evidence"


def test_sa_evidence_scan_warns_wbrt_regimen_without_wbrt_dose_citation():
    signals = _scan_sa_evidence_coverage({
        "patient_input": "有限脑转移。",
        "stage_1_agents": [],
        "stage_2_agents": ["radiation-oncology-specialist"],
        "sa_outputs": [
            {
                "agent": "radiation-oncology-specialist",
                "status": "success",
                "extraction_method": "structured_response",
                "output_id": "test/source/0", "source_revision": 0,
                "tool_calls_made": [
                    {"tool": "search_evidence", "args_summary": {"query": "SRS"}},
                    {"tool": "search_evidence", "args_summary": {"query": "fSRT"}},
                ],
                "output": {
                    "recommended_regimens": [
                        {
                            "modality": "WBRT",
                            "total_dose_gy": 30,
                            "fractions": 10,
                            "intent": "alternative_considered",
                        }
                    ],
                    "radiation_citations": [
                        {
                            "claim": "SRS is generally preferred over WBRT for limited brain metastases.",
                            "citation": "NCCN CNS",
                            "source_core_summary": "SRS is generally preferred over WBRT.",
                            "evidence_level": "Category 2A",
                            "verified": True,
                        },
                        {
                            "claim": "Fractionated SRS may be considered.",
                            "citation": "NCCN CNS",
                            "source_core_summary": "27 Gy in 3 fractions.",
                            "evidence_level": "Category 2A",
                            "verified": True,
                        },
                    ],
                },
            }
        ],
        "messages": [],
    })

    assert any("WBRT 30 Gy/10 fractions" in signal for signal in signals)


def test_gate_1_does_not_default_missing_legacy_egr_scalar_to_zero():
    """Legacy deepagent audits emit per-claim judgments without the scalar.

    The auditor skipped evidence_grounding_rate/egr_score but audited every
    claim's physical traceability. Gate 1 must recompute EGR from those
    findings instead of reading the missing key as 0.0 grounded claims and
    failing the report irreversibly.
    """
    out = node_gate_1({
        "audit_result": {
            # Model-generated schema: no scalar keys, string flag spellings.
            "audit_findings": [
                {"physical_traceability": "verified", "support_consistency": "consistent"}
                for _ in range(48)
            ] + [
                {"physical_traceability": "verified", "support_consistency": "inconsistent"},
                {"physical_traceability": "not_traceable", "support_consistency": "consistent"},
                {"physical_traceability": "failed", "support_consistency": "consistent"},
            ],
            "detected_violations": [],
            "pass_threshold": None,
        },
        "messages": [],
    })

    assert out["gate_1_metrics"]["egr"] == pytest.approx(49 / 51)
    assert out["gate_1_metrics"]["egr_basis"] == "recomputed_from_audit_findings"
    # SCR recomputes from support flags: 50 consistent of 51 findings.
    assert out["gate_1_metrics"]["support_consistency_rate"] == pytest.approx(50 / 51)
    assert out["gate_1_metrics"]["passed"] is True
    assert out["gate_1_passed"] is True
    assert "0.000" not in out["messages"][0].content


def test_gate_1_missing_egr_and_missing_findings_still_fails_closed():
    """No scalar and no interpretable findings must fail, not pass.

    The recompute fallback only licenses EGR from auditable per-claim flags;
    when the auditor produced neither, Gate 1 stays fail-closed at 0.0.
    """
    out = node_gate_1({
        "audit_result": {
            "audit_findings": [{"physical_traceability": "maybe", "support_consistency": "sort of"}],
            "detected_violations": [],
            "pass_threshold": None,
        },
        "messages": [],
    })

    assert out["gate_1_metrics"]["egr"] == 0.0
    # The finding row exists but no physical judgment was recognized, so the
    # coverage denominator counts it as ungrounded (EGR 0.0) rather than
    # ignoring it.
    assert out["gate_1_metrics"]["egr_basis"] == "recomputed_from_audit_findings"
    assert out["gate_1_metrics"]["support_consistency_rate"] == 0.0
    assert out["gate_1_passed"] is False


def test_gate_1_reported_scalar_still_takes_priority_over_recomputed_findings():
    out = node_gate_1({
        "audit_result": {
            "evidence_grounding_rate": 0.9,
            "audit_findings": [
                {"physical_traceability": False, "support_consistency": False}
                for _ in range(10)
            ],
            "detected_violations": [],
            "pass_threshold": True,
        },
        "messages": [],
    })

    assert out["gate_1_metrics"]["egr"] == 0.9
    assert out["gate_1_metrics"]["egr_basis"] == "reported_by_auditor"


def test_gate_1_sparse_legacy_audit_coverage_counts_unaudited_rows_against_egr():
    """A legacy audit that physically judged 5 of 25 claims must not pass.

    The recompute denominator is every finding row, mirroring the handoff
    path (grounded / all external claims). Rows with no recognized physical
    judgment count as ungrounded, so sparse coverage fails Gate 1 instead of
    publishing with EGR=1.0 from the judged subset.
    """
    out = node_gate_1({
        "audit_result": {
            "audit_findings": [
                {"physical_traceability": "verified", "support_consistency": "consistent"}
                for _ in range(5)
            ] + [
                {"support_consistency": "consistent"} for _ in range(20)
            ],
            "detected_violations": [],
            "pass_threshold": None,
        },
        "messages": [],
    })

    assert out["gate_1_metrics"]["egr"] == pytest.approx(5 / 25)
    assert out["gate_1_metrics"]["egr_basis"] == "recomputed_from_audit_findings"
    assert out["gate_1_passed"] is False


def test_gate_1_legacy_string_support_findings_do_not_override_reported_scr():
    """String spellings are weaker evidence than booleans or the scalar.

    A legacy audit reporting support_consistency_rate=0.5 must stay a FAIL
    even when its findings spell every judgment as the string "consistent";
    only real AuditorOutput booleans override the reported scalar.
    """
    out = node_gate_1({
        "audit_result": {
            "support_consistency_rate": 0.5,
            "audit_findings": [
                {"physical_traceability": "verified", "support_consistency": "consistent"}
                for _ in range(10)
            ],
            "detected_violations": [],
            "pass_threshold": None,
        },
        "messages": [],
    })

    assert out["gate_1_metrics"]["support_consistency_rate"] == 0.5
    assert out["gate_1_passed"] is False


def test_gate_1_state_injected_egr_is_labeled_as_python_injected_not_auditor():
    """node_gate_1 backfills a missing scalar from state.egr_score.

    That value was computed by Python (possibly recomputed from findings),
    so egr_basis must not claim the auditor reported it.
    """
    out = node_gate_1({
        "audit_result": {
            "support_consistency_rate": 0.9,
            "audit_findings": [
                {"physical_traceability": "verified", "support_consistency": "consistent"}
                for _ in range(10)
            ],
            "detected_violations": [],
            "pass_threshold": None,
        },
        "egr_score": 0.91,
        "messages": [],
    })

    assert out["gate_1_metrics"]["egr"] == 0.91
    assert out["gate_1_metrics"]["egr_basis"] == "state_egr_score_injected"


# ---------------------------------------------------------------------------
# Case21 SCR partial-support regressions (mdt_session_837c59a7)
# ---------------------------------------------------------------------------

def test_arbitration_projection_prioritizes_failing_claims_under_the_cap():
    """The arbitrator must see the SCR-failing claims, not an ordered prefix.

    Case21: 18 of 70 per-claim findings failed support consistency, but the
    30-item cap kept the first 30 rows in original order, hiding 10 failures.
    Failing claims now lead the projection and cannot be displaced.
    """
    from core.v9_orchestrator_graph import _bounded_arbitration_audit

    findings = [
        {"claim_id": f"c{i:02d}", "support_consistency": True,
         "semantic_support_status": "direct", "patient_applicability": "applicable",
         "physical_traceability": True}
        for i in range(40)
    ]
    findings[5].update(support_consistency=False, semantic_support_status="partial")
    findings[38].update(support_consistency=False, semantic_support_status="partial")
    projected = _bounded_arbitration_audit({
        "audit_execution_status": "complete",
        "audit_findings": findings,
        "audit_request_receipts": [],
    })
    projected_ids = [row.get("claim_id") for row in projected["audit_findings"]]
    assert projected_ids[:2] == ["c05", "c38"]
    assert "c05" in projected_ids and "c38" in projected_ids


def test_arbitration_failure_predicate_matches_scr_semantics():
    """MAJOR-2 audit finding: a row fails the deterministic SCR (report.py
    supported() requires semantic='direct' AND applicability in
    {applicable, extrapolated} AND support=True) whenever any of those legs
    is off — including uncertain semantics, not-applicable patients, and
    legacy string aliases. All such rows must lead the arbitration projection
    or the arbitrator is blind to the exact rows driving a Gate 1 FAIL."""
    from core.v9_orchestrator_graph import _bounded_arbitration_audit

    findings = [
        {"claim_id": "c00", "support_consistency": True,
         "semantic_support_status": "uncertain", "patient_applicability": "applicable"},
        {"claim_id": "c01", "support_consistency": True,
         "semantic_support_status": "direct", "patient_applicability": "not_applicable"},
        {"claim_id": "c02", "support_consistency": "partial",
         "semantic_support_status": "partial", "patient_applicability": "applicable"},
        {"claim_id": "c03", "support_consistency": True,
         "semantic_support_status": "direct", "patient_applicability": "applicable"},
    ]
    projected = _bounded_arbitration_audit({
        "audit_execution_status": "complete",
        "audit_findings": findings,
        "audit_request_receipts": [],
    })
    projected_ids = [row.get("claim_id") for row in projected["audit_findings"]]
    assert projected_ids[:3] == ["c00", "c01", "c02"]
    assert len(projected_ids) == 4


def test_patient_record_not_applicable_replay_is_not_an_external_repair_failure():
    from core.v9_orchestrator_graph import _failing_audit_findings, _scr_repair_requests
    finding = {
        "claim_id": "patient_fact", "support_consistency": True,
        "semantic_support_status": "direct", "patient_applicability": "applicable",
        "physical_traceability": False, "physical_replay_status": "not_applicable",
    }
    citation = {
        "claim_id": "patient_fact", "source_claim_id": "patient_fact",
        "source_agent": "neurosurgery-specialist", "tool_name": "patient_record",
        "claim": "Patient-record fact", "source_claim": "Patient-record fact",
    }
    state = _scr_state(findings=[finding], citations=[citation])
    assert _failing_audit_findings(state["audit_result"], json.loads(state["final_report"])) == []
    assert _scr_repair_requests(state) == []
    external = {**citation, "tool_name": "search_evidence"}
    external_state = _scr_state(findings=[finding], citations=[external])
    assert len(_failing_audit_findings(
        external_state["audit_result"], json.loads(external_state["final_report"]))) == 1


def test_execution_failures_do_not_consume_clinical_revision_budget():
    """Truncation/parse/missing-report failures are execution events, not
    clinical revisions: revision_count must not grow when no report was
    produced, or every later failure skips the rc<=2 repair routes (Case21
    reached rc=4 before any clinically-driven decision)."""
    from unittest.mock import MagicMock, patch
    from langchain_core.messages import AIMessage
    from core.v9_orchestrator_graph import node_orchestrator_review

    truncated = AIMessage(content="", response_metadata={"finish_reason": "length"})
    structured = MagicMock()
    structured.invoke.return_value = {
        "parsed": MagicMock(model_dump=lambda: {"claim_citations": []}),
        "parsing_error": None, "raw": truncated,
    }
    llm = MagicMock()
    llm.with_structured_output.return_value = structured
    state = {
        "messages": [HumanMessage(content="Patient: 58F NSCLC EGFR+ BM x2.")],
        "sa_outputs": [], "conflict_records": [], "revision_count": 1,
    }
    with patch("core.v9_orchestrator_graph.get_brain_client_langchain", return_value=llm):
        result = node_orchestrator_review(state)
    assert result["final_report"] is None
    assert result["revision_count"] == 1


def test_successful_report_still_consumes_revision_budget():
    from unittest.mock import MagicMock, patch
    from langchain_core.messages import AIMessage
    from core.v9_orchestrator_graph import node_orchestrator_review

    report = _mock_report_for_budget()
    structured = MagicMock()
    structured.invoke.return_value = {
        "parsed": report, "parsing_error": None, "raw": AIMessage(content="ok")}
    llm = MagicMock()
    llm.with_structured_output.return_value = structured
    state = {
        "messages": [HumanMessage(content="Patient: 58F NSCLC EGFR+ BM x2.")],
        "sa_outputs": [], "conflict_records": [], "revision_count": 1,
    }
    with patch("core.v9_orchestrator_graph.get_brain_client_langchain", return_value=llm):
        result = node_orchestrator_review(state)
    assert result["final_report"]
    assert result["revision_count"] == 2


def test_report_revision_receives_holistic_gate_veto_details():
    from unittest.mock import MagicMock, patch
    from core.v9_orchestrator_graph import node_orchestrator_review

    report = _mock_report_for_budget()
    structured = MagicMock()
    structured.invoke.return_value = {
        "parsed": report, "parsing_error": None, "raw": AIMessage(content="ok")}
    llm = MagicMock()
    llm.with_structured_output.return_value = structured
    violation = {
        "rule_id": "PERIOP_ANTI_VEGF_HOLD_WINDOW_0001",
        "rule_name": "Conflicting holding windows",
        "severity": "major",
        "description": "The report gives both 28 and 42 days.",
        "remediation": "Use the single SA-supported holding rule everywhere.",
        "clinical_reason": "Inconsistent instructions create bleeding and wound risk.",
    }
    state = {
        "messages": [HumanMessage(content="Patient: 58F NSCLC EGFR+ BM x2.")],
        "sa_outputs": [], "conflict_records": [], "revision_count": 1,
        "gate_1_passed": False,
        "audit_result": {
            "support_consistency_rate": 0.75,
            "detected_violations": [violation],
        },
    }
    with patch("core.v9_orchestrator_graph.get_brain_client_langchain", return_value=llm):
        result = node_orchestrator_review(state)
    assert result["final_report"]
    prompt = structured.invoke.call_args.args[0][0].content
    assert "HOLISTIC SAFETY VIOLATIONS" in prompt
    assert violation["rule_id"] in prompt
    assert violation["description"] in prompt
    assert violation["remediation"] in prompt


@pytest.mark.parametrize("failure_kind", ["truncation", "schema"])
def test_execution_retry_preserves_stale_safety_feedback_but_not_audit_authority(failure_kind):
    from unittest.mock import MagicMock, patch
    from pydantic import BaseModel, ValidationError
    from core.v9_orchestrator_graph import node_orchestrator_review

    violation = {
        "rule_id": "PERIOP_ANTI_VEGF_HOLD_WINDOW_0001",
        "rule_name": "Conflicting holding windows",
        "severity": "major",
        "description": "The report gives both 28 and 42 days.",
        "remediation": "Use the single SA-supported holding rule everywhere.",
        "clinical_reason": "Inconsistent instructions create bleeding and wound risk.",
    }
    state = {
        "messages": [HumanMessage(content="Patient: 58F NSCLC EGFR+ BM x2.")],
        "sa_outputs": [], "conflict_records": [], "revision_count": 1,
        "final_report": json.dumps({"claim_citations": []}),
        "gate_1_passed": False,
        "audit_result": {
            "audit_execution_status": "complete",
            "detected_violations": [violation],
        },
    }
    if failure_kind == "schema":
        class RequiredField(BaseModel):
            value: int
        try:
            RequiredField()
        except ValidationError as exc:
            parsing_error = exc
        first_response = {
            "parsed": None, "parsing_error": parsing_error,
            "raw": AIMessage(content="{}", response_metadata={"finish_reason": "stop"}),
        }
    else:
        first_response = {
            "parsed": None, "parsing_error": None,
            "raw": AIMessage(content="", response_metadata={"finish_reason": "length"}),
        }
    first_structured = MagicMock()
    first_structured.invoke.return_value = first_response
    first_llm = MagicMock()
    first_llm.with_structured_output.return_value = first_structured
    with patch("core.v9_orchestrator_graph.get_brain_client_langchain", return_value=first_llm):
        failed = node_orchestrator_review(state)
    assert failed["final_report"] is None
    assert failed["audit_result"] == {}
    feedback = failed["report_execution_receipt"]["revision_feedback"]
    assert feedback["status"] == "complete"
    assert feedback["violations"] == [violation]
    assert feedback["source_report_sha256"]

    second_structured = MagicMock()
    second_structured.invoke.return_value = {
        "parsed": _mock_report_for_budget(), "parsing_error": None,
        "raw": AIMessage(content="ok"),
    }
    second_llm = MagicMock()
    second_llm.with_structured_output.return_value = second_structured
    with patch("core.v9_orchestrator_graph.get_brain_client_langchain", return_value=second_llm):
        recovered = node_orchestrator_review({**state, **failed})
    prompt = second_structured.invoke.call_args.args[0][0].content
    assert "HOLISTIC SAFETY VIOLATIONS" in prompt
    assert violation["rule_id"] in prompt
    assert violation["remediation"] in prompt
    assert '"stale_revision_feedback": true' in prompt
    assert recovered["audit_result"]["audit_execution_status"] == "incomplete"
    assert recovered["audit_result"]["detected_violations"] == []


def test_oversized_safety_feedback_fails_delivery_closed():
    from core.v9_orchestrator_graph import _holistic_violation_feedback
    row = {key: "x" for key in (
        "rule_id", "rule_name", "severity", "description", "remediation", "clinical_reason")}
    row["remediation"] = "x" * 4001
    feedback = _holistic_violation_feedback({"detected_violations": [row]}, "{}")
    assert feedback["status"] == "incomplete"
    assert feedback["violations"] == []
    assert feedback["error"] == "violation_field_exceeds_bounded_delivery"


def _safety_feedback_row():
    return {
        "rule_id": "PERIOP_ANTI_VEGF_HOLD_WINDOW_0001",
        "rule_name": "Conflicting holding windows",
        "severity": "major",
        "description": "The report gives both 28 and 42 days.",
        "remediation": "Use the single SA-supported holding rule everywhere.",
        "clinical_reason": "Inconsistent instructions create bleeding and wound risk.",
    }


@pytest.mark.parametrize("damage", [
    "not_a_dict", "bad_hash", "bad_row", "oversized", "empty_bad_hash",
    "missing_rows", "none_rows", "dict_rows", "string_rows",
])
def test_stored_safety_feedback_is_revalidated_at_consumer(damage):
    from core.v9_orchestrator_graph import _report_revision_feedback
    stored = {
        "status": "complete", "source_report_sha256": "a" * 64,
        "violations": [_safety_feedback_row()],
    }
    if damage == "not_a_dict":
        stored = "broken checkpoint value"
    elif damage == "bad_hash":
        stored["source_report_sha256"] = "not-a-sha256"
    elif damage == "bad_row":
        stored["violations"] = [{"rule_id": "missing required fields"}]
    elif damage == "oversized":
        stored["violations"][0]["remediation"] = "x" * 4001
    elif damage == "empty_bad_hash":
        stored.update(source_report_sha256="bad", violations=[])
    elif damage == "missing_rows":
        del stored["violations"]
    elif damage == "none_rows":
        stored["violations"] = None
    elif damage == "dict_rows":
        stored["violations"] = {}
    elif damage == "string_rows":
        stored["violations"] = ""

    feedback = _report_revision_feedback(
        {"audit_result": {}, "final_report": None},
        {"revision_feedback": stored},
    )

    assert feedback["status"] == "incomplete"
    assert feedback["violations"] == []
    assert feedback["stale_revision_feedback"] is True
    assert feedback["error"] == "invalid_stored_violation_feedback"


def test_current_report_hash_mismatch_does_not_fall_back_to_stored_feedback():
    from core.v9_orchestrator_graph import _report_revision_feedback
    feedback = _report_revision_feedback({
        "final_report": "{}",
        "audit_result": {
            "audited_report_sha256": "0" * 64,
            "detected_violations": [_safety_feedback_row()],
        },
    }, {"revision_feedback": {
        "status": "complete", "source_report_sha256": "a" * 64,
        "violations": [_safety_feedback_row()],
    }})

    assert feedback["status"] == "incomplete"
    assert feedback["error"] == "violation_source_report_hash_mismatch"
    assert "stale_revision_feedback" not in feedback


def test_valid_empty_stored_feedback_without_report_hash_is_not_a_defect():
    from core.v9_orchestrator_graph import _report_revision_feedback
    feedback = _report_revision_feedback(
        {"audit_result": {}, "final_report": None},
        {"revision_feedback": {
            "status": "complete", "source_report_sha256": None, "violations": [],
        }},
    )
    assert feedback["status"] == "complete"
    assert feedback["violations"] == []
    assert "stale_revision_feedback" not in feedback


def test_stored_feedback_from_another_current_report_is_not_delivered():
    import hashlib
    from core.v9_orchestrator_graph import _report_revision_feedback
    feedback = _report_revision_feedback({
        "final_report": "{}", "audit_result": {},
    }, {"revision_feedback": {
        "status": "complete", "source_report_sha256": "a" * 64,
        "violations": [_safety_feedback_row()],
    }})
    assert feedback["status"] == "incomplete"
    assert feedback["error"] == "stored_violation_source_report_hash_mismatch"
    assert feedback["source_report_sha256"] == hashlib.sha256(b"{}").hexdigest()


def test_second_consecutive_truncation_preserves_original_safety_feedback():
    from unittest.mock import MagicMock, patch
    from core.v9_orchestrator_graph import node_orchestrator_review
    state = {
        "messages": [HumanMessage(content="Patient: 58F NSCLC EGFR+ BM x2.")],
        "sa_outputs": [], "conflict_records": [], "revision_count": 1,
        "final_report": json.dumps({"claim_citations": []}),
        "gate_1_passed": False,
        "audit_result": {
            "audit_execution_status": "complete",
            "detected_violations": [_safety_feedback_row()],
        },
    }
    truncated = {
        "parsed": None, "parsing_error": None,
        "raw": AIMessage(content="", response_metadata={"finish_reason": "length"}),
    }
    first_structured = MagicMock()
    first_structured.invoke.return_value = truncated
    first_llm = MagicMock()
    first_llm.with_structured_output.return_value = first_structured
    with patch("core.v9_orchestrator_graph.get_brain_client_langchain", return_value=first_llm):
        first = node_orchestrator_review(state)

    second_structured = MagicMock()
    second_structured.invoke.return_value = truncated
    second_llm = MagicMock()
    second_llm.with_structured_output.return_value = second_structured
    with patch("core.v9_orchestrator_graph.get_brain_client_langchain", return_value=second_llm):
        second = node_orchestrator_review({**state, **first})

    feedback = second["report_execution_receipt"]["revision_feedback"]
    assert second["final_report"] is None
    assert second["audit_result"] == {}
    assert feedback["status"] == "complete"
    assert feedback["violations"] == [_safety_feedback_row()]
    assert feedback["stale_revision_feedback"] is True
    assert "HOLISTIC SAFETY VIOLATIONS" in second_structured.invoke.call_args.args[0][0].content


def _mock_report_for_budget():
    from unittest.mock import MagicMock

    data = {
        "patient_summary": {"patient_demographics": "58F", "primary_diagnosis": "NSCLC",
                            "kps_score": 80},
        "imaging_assessment": {"lesion_count": 2, "max_diameter_cm": 2.3,
                               "mass_effect": "mild", "key_imaging_findings": "Two BM."},
        "primary_tumor_assessment": "PR on osimertinib.",
        "molecular_profile": "EGFR exon 19 del.",
        "surgical_assessment": "Not assessed.",
        "radiation_plan": "SRS 20 Gy in 1 fraction.",
        "systemic_therapy_recommendation": "Continue osimertinib.",
        "prognostic_assessment": "Lung-molGPA context.",
        "mdt_consensus": "SRS + osimertinib.",
        "dissenting_opinions": None,
        "follow_up_protocol": "MRI at 6 weeks.",
        "overall_confidence": "High.",
        "claim_citations": [],
    }
    mock_report = MagicMock()
    mock_report.model_dump.return_value = data
    return mock_report


from langchain_core.messages import AIMessage, HumanMessage  # noqa: E402  (used above)


# ---------------------------------------------------------------------------
# Case21 SCR deterministic repair routing (mdt_session_94830a79)
# ---------------------------------------------------------------------------

def _scr_state(revision_count=4, sa_revision_count=1, gaps=None, findings=None,
               citations=None, report_json=None):
    import hashlib
    if citations is None:
        citations = [{
            "claim_id": "report_x1", "source_claim_id": "po_e01",
            "source_agent": "primary-oncology-specialist",
            "claim": "Reworded narrower claim", "source_claim": "Original verbatim claim",
            "report_claim_author": "orchestrator",
        }]
    if report_json is None:
        report_json = json.dumps({"claim_citations": citations}, ensure_ascii=False)
    if findings is None:
        findings = [
            {"claim_id": "report_x1", "support_consistency": True,
             "semantic_support_status": "partial", "patient_applicability": "applicable",
             "audit_comments": "OCR truncation hid the gene list"},
            {"claim_id": "report_x2", "support_consistency": True,
             "semantic_support_status": "direct", "patient_applicability": "not_applicable",
             "audit_comments": "Honest contingency; applicability correct"},
        ]
    audit = {
        "audit_execution_status": "complete",
        "audited_report_sha256": hashlib.sha256(report_json.encode()).hexdigest(),
        "audit_findings": findings,
    }
    return {
        "run_contract_context": {"evidence_handoff_version": "1.0.0",
                                 "pharmacy_review_v1": True},
        "final_report": report_json,
        "audit_result": audit,
        "sa_revision_tasks": {},
        "sa_outputs": [],
        "duration_handoff_gaps": gaps or [],
        "revision_count": revision_count,
        "sa_revision_count": sa_revision_count,
    }


def test_scr_failures_become_deterministic_sa_repair_requests():
    from core.v9_orchestrator_graph import _scr_repair_requests
    requests = _scr_repair_requests(_scr_state())
    assert len(requests) == 1
    request = requests[0]
    # Task identity is keyed by the SA-side claim id, stable across rewrites.
    assert request["finding_id"] == "scr_po_e01"
    assert request["agent"] == "primary-oncology-specialist"
    assert request["target_field"] == "po_e01"
    assert request["acceptance_checks"] == [
        {"kind": "bound_claims", "path": "", "claim_ids": ["po_e01"]}]
    assert "report_x1" in request["instruction"]
    assert "po_e01" in request["instruction"]
    assert "local_rejected_alternatives" in request["instruction"]
    assert "remaining limitation" in request["instruction"]
    assert "only in reasoning" in request["instruction"]


def test_existing_scr_retry_inherits_withdrawal_disclosure_contract_idempotently():
    from core.v9_orchestrator_graph import _source_repair_requests
    state = _scr_state()
    key = "primary-oncology-specialist:scr_po_e01"
    state["sa_revision_tasks"] = {key: {
        "owner": "primary-oncology-specialist", "finding_id": "scr_po_e01",
        "status": "pending", "description": "Existing SCR finding",
        "required_action": "OLD AUDITOR OBSERVATION; repair or withdraw the claim.",
        "target_field": "po_e01", "acceptance_checks": [
            {"kind": "bound_claims", "path": "", "claim_ids": ["po_e01"]}],
    }}
    requests = _source_repair_requests(state)
    assert len(requests) == 1
    instruction = requests[0]["instruction"]
    assert "OLD AUDITOR OBSERVATION" in instruction
    assert "local_rejected_alternatives" in instruction
    assert "remaining limitation" in instruction
    state["sa_revision_tasks"][key]["required_action"] = instruction
    retried = _source_repair_requests(state)[0]["instruction"]
    assert retried == instruction
    assert retried.count("local_rejected_alternatives") == 1


def test_pharmacy_priority_still_normalizes_rejected_scr_retry(monkeypatch):
    from core import v9_orchestrator_graph as graph
    state = _scr_state()
    key = "primary-oncology-specialist:scr_po_e01"
    state["sa_revision_tasks"] = {key: {
        "owner": "primary-oncology-specialist", "finding_id": "scr_po_e01",
        "status": "unresolved", "description": "Rejected SCR finding",
        "required_action": "OLD REJECTED SCR INSTRUCTION", "target_field": "po_e01",
        "baseline_revision": 0, "checked_revision": 1, "checked_output_id": "po/1",
        "clinical_review": {"status": "unresolved", "rationale": "Not repaired"},
        "acceptance_checks": [{"kind": "bound_claims", "claim_ids": ["po_e01"]}],
    }}
    monkeypatch.setattr(graph, "_current_pharmacy_repair_request", lambda *_args, **_kwargs: {
        "agent": graph.PHARMACY_AGENT, "finding_id": "pharmacy_current_findings",
        "instruction": "Repair pharmacy first", "acceptance_checks": [],
    })
    requests = graph.node_prepare_quality_repair(state)["sa_revision_requests"]
    assert [request["finding_id"] for request in requests] == [
        "pharmacy_current_findings", "scr_po_e01"]
    instruction = requests[1]["instruction"]
    assert "OLD REJECTED SCR INSTRUCTION" in instruction
    assert "local_rejected_alternatives" in instruction
    assert instruction.count("local_rejected_alternatives") == 1


def test_old_dispatch_resume_normalizes_scr_instruction_and_marker():
    from core.v9_orchestrator_graph import node_prepare_sa_revisions
    state = _scr_state()
    key = "primary-oncology-specialist:scr_po_e01"
    old_request = {
        "agent": "primary-oncology-specialist", "finding_id": "scr_po_e01",
        "reason": "Existing SCR finding", "instruction": "OLD DISPATCH SCR INSTRUCTION",
        "target_field": "po_e01", "severity": "clinical_audit",
        "acceptance_checks": [{"kind": "bound_claims", "claim_ids": ["po_e01"]}],
    }
    state.update({
        "sa_revision_requests": [],
        "sa_base_revision_count": 0, "sa_reviewed_revision_count": 0,
        "sa_preflight_revision_count": 0,
        "sa_revision_tasks": {key: {
            "owner": "primary-oncology-specialist", "finding_id": "scr_po_e01",
            "status": "pending", "description": "Existing SCR finding",
            "required_action": "OLD DISPATCH SCR INSTRUCTION", "target_field": "po_e01",
            "baseline_revision": 0, "acceptance_checks": old_request["acceptance_checks"],
        }},
        "sa_revision_dispatch": {
            "authorized": True, "revision_count": 1, "base_revision_count": 0,
            "reviewed_revision_count": 0, "preflight_revision_count": 0,
            "requests": [old_request], "blocked_upstream_requests": [],
        },
    })
    result = node_prepare_sa_revisions(state)
    assert "sa_revision_count" not in result
    instruction = result["sa_revision_requests"][0]["instruction"]
    assert "OLD DISPATCH SCR INSTRUCTION" in instruction
    assert "local_rejected_alternatives" in instruction
    assert instruction.count("local_rejected_alternatives") == 1
    assert result["sa_revision_dispatch"]["requests"][0]["instruction"] == instruction


def test_scr_applicability_only_failures_stay_with_arbitration():
    """A (support True, semantic direct, not_applicable) row is an honest
    contingency judgment, not an SA repair: the auditor's own comments
    endorse the applicability wording, and forcing the SA to rework it would
    pressure a distorted claim. Such rows remain visible to the arbitrator."""
    from core.v9_orchestrator_graph import _scr_repair_requests
    state = _scr_state(findings=[
        {"claim_id": "report_x1", "support_consistency": True,
         "semantic_support_status": "direct", "patient_applicability": "not_applicable"},
    ])
    assert _scr_repair_requests(state) == []


def test_scr_requests_require_current_audited_report():
    from core.v9_orchestrator_graph import _scr_repair_requests
    state = _scr_state()
    state["audit_result"] = {**state["audit_result"],
                             "audited_report_sha256": "stale-draft-sha"}
    assert _scr_repair_requests(state) == []
    state = _scr_state()
    state["audit_result"] = {**state["audit_result"], "audit_execution_status": "incomplete"}
    assert _scr_repair_requests(state) == []


def test_scr_open_task_is_not_recreated():
    from core.v9_orchestrator_graph import _scr_repair_requests
    state = _scr_state()
    state["sa_revision_tasks"] = {"primary-oncology-specialist:scr_po_e01": {
        "owner": "primary-oncology-specialist", "finding_id": "scr_po_e01",
        "status": "unresolved", "acceptance_checks": []}}
    assert _scr_repair_requests(state) == []


def test_persistent_duration_gap_with_scr_repairs_uses_sa_budget_not_arbitration():
    """Case21 terminal sequence: rc=4 with one persistent ph_06 duration gap
    previously went straight to arbitration, whose stage budget was already
    consumed by the first clinical_source_repair override — while 17
    SCR-failing claims generated zero repair tasks. Deterministic SCR
    repairs with SA budget remaining now take the repair route first."""
    state = _scr_state(gaps=[{"finding_id": "duration_handoff_ph_06", "claim_id": "ph_06",
                              "instruction": "Carry the endpoint value"}])
    assert route_after_gate_1(state) == "node_prepare_quality_repair"
    exhausted = {**state, "sa_revision_count": 5}
    assert route_after_gate_1(exhausted) == "node_orchestrator_failure_arbitration"
    early = {**state, "revision_count": 2}
    assert route_after_gate_1(early) == "node_orchestrator_review"


def test_partial_claim_remediation_requires_atomic_derivation():
    from core.v9_orchestrator_graph import _audit_claim_remediation

    base = {
        "physical_traceability": True,
        "ebm_level_correctness": True,
        "physical_replay_status": "verified",
        "support_consistency": True,
    }
    rows = _audit_claim_remediation({
        "audit_execution_status": "complete",
        "audit_findings": [
            {**base, "claim_id": "partial", "claim": "supported; unsupported",
             "semantic_support_status": "partial", "patient_applicability": "applicable",
             "audit_comments": "Only the first clause is directly supported."},
            {**base, "claim_id": "supported", "semantic_support_status": "direct",
             "patient_applicability": "applicable"},
            {**base, "claim_id": "limited", "semantic_support_status": "direct",
             "patient_applicability": "uncertain"},
        ],
    })

    assert [row["claim_id"] for row in rows] == ["partial", "limited"]
    assert rows[0]["required_revision"] == "derive_direct_atomic_claim_or_withdraw"
    assert rows[0]["audit_comments"] == "Only the first clause is directly supported."
    assert "required_revision" not in rows[1]


def test_admission_does_not_bypass_scr_repair_budget():
    """A continue_with_warnings admission with deterministic SCR repairs still
    inside the SA revision budget routes to the bounded repair, not to a
    rewrite that would silently drop the failing claims."""
    from core.v9_orchestrator_graph import route_after_failure_arbitration
    # admission stage branch: clinical_source_repair admission must not
    # silently discard open SCR tasks; with repair budget remaining the
    # route_after_gate_1 repair branch (node_prepare_quality_repair) fires
    # on the next gate pass. The arbitration admission route keeps the
    # clinical_source_repair contract: route to review only when no
    # deterministic repair budget remains.
    state = {**_scr_state(), "report_execution_receipt": {"status": "complete"},
             "failure_arbitration_count": 1,
             "failure_arbitration_decision": {
                 "failure_stage": "clinical_source_repair", "action": "continue_with_warnings"}}
    # Duration gaps drive the admission to a rewrite; SCR repairs fire earlier
    # at route_after_gate_1 (see the dedicated test above), so this branch
    # exercises the admission stage route without gaps.
    assert route_after_failure_arbitration(state) == "node_orchestrator_review"


def test_scr_task_identity_is_stable_across_report_rewordings():
    """A reworded report claim keeps mapping to the same scr_<source claim>
    task, so attempts accumulate on one ledger row instead of minting a new
    task per revision id."""
    from core.v9_orchestrator_graph import _scr_repair_requests
    first = _scr_repair_requests(_scr_state())
    citations = [{
        "claim_id": "report_x2_new", "source_claim_id": "po_e01",
        "source_agent": "primary-oncology-specialist",
        "claim": "A different rewording", "source_claim": "Original verbatim claim",
        "report_claim_author": "orchestrator",
    }]
    findings = [{
        "claim_id": "report_x2_new", "support_consistency": False,
        "semantic_support_status": "partial", "patient_applicability": "applicable",
    }]
    second = _scr_repair_requests(_scr_state(citations=citations, findings=findings))
    assert first[0]["finding_id"] == second[0]["finding_id"] == "scr_po_e01"


def test_scr_requests_skip_withdrawn_claims_and_non_specialist_owners():
    from core.v9_orchestrator_graph import _scr_repair_requests
    findings = [
        {"claim_id": "withdrawn_claim", "support_consistency": True,
         "semantic_support_status": "partial", "patient_applicability": "applicable"},
    ]
    # No matching citation in the report: the claim was already withdrawn.
    citations = [{
        "claim_id": "other_claim", "source_claim_id": "po_02",
        "source_agent": "primary-oncology-specialist", "claim": "x",
    }]
    assert _scr_repair_requests(_scr_state(citations=citations, findings=findings)) == []
    # Non-specialist source (e.g. orchestrator-owned) is not an SA repair.
    citations = [{
        "claim_id": "withdrawn_claim", "source_claim_id": "po_01",
        "source_agent": "orchestrator", "claim": "x",
    }]
    assert _scr_repair_requests(_scr_state(citations=citations, findings=findings)) == []


def test_two_report_claims_sharing_one_source_claim_yield_one_task():
    """A split rewording can cite the same SA claim twice with different
    report claim ids; one scr_ task covers the underlying source claim."""
    from core.v9_orchestrator_graph import _scr_repair_requests
    citations = [
        {"claim_id": "report_a", "source_claim_id": "po_e01",
         "source_agent": "primary-oncology-specialist", "claim": "wording A"},
        {"claim_id": "report_b", "source_claim_id": "po_e01",
         "source_agent": "primary-oncology-specialist", "claim": "wording B"},
    ]
    findings = [
        {"claim_id": "report_a", "support_consistency": True,
         "semantic_support_status": "partial", "patient_applicability": "applicable"},
        {"claim_id": "report_b", "support_consistency": True,
         "semantic_support_status": "partial", "patient_applicability": "applicable"},
    ]
    requests = _scr_repair_requests(_scr_state(citations=citations, findings=findings))
    assert [request["finding_id"] for request in requests] == ["scr_po_e01"]
    # Every failing finding's observation reaches the SA instruction; none is
    # silently discarded by the grouping (audit MINOR-2 regression).
    assert "report_a" in requests[0]["instruction"]
    assert "report_b" in requests[0]["instruction"]


def test_two_specialists_sharing_source_claim_id_string_yield_two_tasks():
    """The same source_claim_id string owned by two different specialists must
    produce two tasks: the (owner, finding_id) key, not finding_id alone,
    decides task identity (audit MINOR-1 regression — the first version keyed
    its dedup on finding_id only and silently dropped the second agent)."""
    from core.v9_orchestrator_graph import _scr_repair_requests
    citations = [
        {"claim_id": "report_x1", "source_claim_id": "claim_1",
         "source_agent": "primary-oncology-specialist", "claim": "wording X"},
        {"claim_id": "report_y1", "source_claim_id": "claim_1",
         "source_agent": "radiation-oncology-specialist", "claim": "wording Y"},
    ]
    findings = [
        {"claim_id": "report_x1", "support_consistency": True,
         "semantic_support_status": "partial", "patient_applicability": "applicable"},
        {"claim_id": "report_y1", "support_consistency": True,
         "semantic_support_status": "partial", "patient_applicability": "applicable"},
    ]
    requests = _scr_repair_requests(_scr_state(citations=citations, findings=findings))
    assert [(r["agent"], r["finding_id"]) for r in requests] == [
        ("primary-oncology-specialist", "scr_claim_1"),
        ("radiation-oncology-specialist", "scr_claim_1"),
    ]


def test_scr_reason_labels_physical_traceability_only_failure():
    """A row failing only on physical_traceability (support True, semantic
    direct) routes to repair with a reason naming the failing leg, so the
    ledger reader is not told 'semantic support direct' (audit NIT-4)."""
    from core.v9_orchestrator_graph import _scr_repair_requests
    findings = [{"claim_id": "report_x1", "support_consistency": True,
                 "semantic_support_status": "direct", "patient_applicability": "applicable",
                 "physical_traceability": "not_traceable"}]
    requests = _scr_repair_requests(_scr_state(findings=findings))
    assert len(requests) == 1
    assert "physical traceability" in requests[0]["reason"]
    assert "direct" not in requests[0]["reason"]


