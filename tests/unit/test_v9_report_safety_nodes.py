import json

from core.v9_orchestrator_graph import (
    _apply_mandatory_brain_met_routing,
    _apply_triage_safety_overrides,
    _audit_quality_metrics,
    _build_report_metadata,
    _downgrade_actionable_language_for_missing_data,
    _latest_sa_outputs,
    _merge_report_citations,
    _report_actionability_warnings,
    _scan_sa_evidence_coverage,
    node_inline_citation_audit,
    node_sa_completion_gate,
)


def test_sa_completion_gate_blocks_failed_required_sa():
    state = {
        "stage_1_agents": ["imaging-specialist"],
        "stage_2_agents": ["radiation-oncology-specialist"],
        "sa_outputs": [
            {
                "agent": "imaging-specialist",
                "status": "success",
                "extraction_method": "structured_response",
                "output": {},
            },
            {
                "agent": "radiation-oncology-specialist",
                "status": "failed",
                "extraction_method": "error",
                "error_type": "RateLimitError",
                "output": {"_error": "429"},
            },
        ],
        "messages": [],
    }

    out = node_sa_completion_gate(state)

    assert out["sa_completion_passed"] is False
    assert "radiation-oncology-specialist" in out["sa_completion_errors"][0]
    assert out["sa_revision_requests"][0]["agent"] == "radiation-oncology-specialist"


def test_contract_failure_feeds_exact_validation_error_into_targeted_revision():
    from core.v9_orchestrator_graph import dispatch_sa_revisions
    error = (
        "1 validation error for PrimaryOncologyOutputV2\n"
        "systemic_assessment.treatment_history.1\n"
        "  Value error, Explain that the last-recorded administration is not a confirmed permanent stop"
    )
    state = {
        "patient_input": "synthetic",
        "stage_1_agents": ["primary-oncology-specialist"],
        "stage_2_agents": [],
        "sa_outputs": [{
            "agent": "primary-oncology-specialist", "status": "degraded",
            "extraction_method": "tool_calls", "error_type": "SystemicContractValidationError",
            "error_message": error, "output": {}, "source_revision": 1,
        }],
        "messages": [],
    }
    out = node_sa_completion_gate(state)
    request = out["sa_revision_requests"][0]
    assert out["sa_completion_passed"] is False
    assert error in request["reason"]
    assert "systemic_assessment.treatment_history.1" in request["instruction"]
    assert "do not restart evidence searches" in request["instruction"]
    reason = dispatch_sa_revisions({**state, **out})[0].arg["revision_reason"]
    assert "last-recorded administration is not a confirmed permanent stop" in reason
    assert "do not restart evidence searches" in reason
    assert "systemic_assessment.treatment_history.1" in reason
    assert '"finding_id": "repair_' in reason


def test_sa_completion_gate_turns_tool_loop_into_targeted_revision_request():
    state = {
        "stage_1_agents": [],
        "stage_2_agents": ["primary-oncology-specialist"],
        "sa_outputs": [
            {
                "agent": "primary-oncology-specialist",
                "status": "degraded",
                "extraction_method": "raw_text",
                "error_type": "tool_call_loop",
                "error_message": "SA aborted: duplicate tool_call(s) detected",
                "loop_diagnostics": {
                    "duplicate_tool_calls": [
                        "drug_label_lookup_skill({'drug_name': 'osimertinib'})",
                        "cns_drug_db_skill({'drug_name': 'osimertinib'})",
                    ]
                },
                "output": {"raw_text": ""},
            }
        ],
        "messages": [],
    }

    out = node_sa_completion_gate(state)

    assert out["sa_completion_passed"] is False
    request = out["sa_revision_requests"][0]
    assert request["agent"] == "primary-oncology-specialist"
    assert request["severity"] == "hard"
    assert "Do NOT repeat the same tool calls" in request["instruction"]
    assert "drug_label_lookup_skill" in request["instruction"]


def test_audit_quality_metrics_recomputes_scr_from_findings_and_overrides_inconsistent_veto():
    audit = {
        "evidence_grounding_rate": 1.0,
        "support_consistency_rate": 1.0,
        "pass_threshold": False,
        "detected_violations": [],
        "audit_findings": [
            {"support_consistency": True},
            {"support_consistency": True},
            {"support_consistency": False},
            {"support_consistency": True},
        ],
    }

    metrics = _audit_quality_metrics(audit)

    assert metrics["support_consistency_rate"] == 0.75
    assert metrics["support_passed"] is False
    assert metrics["passed"] is False

    audit["audit_findings"] = [{"support_consistency": True} for _ in range(16)] + [
        {"support_consistency": False}
    ]
    metrics = _audit_quality_metrics(audit)

    assert round(metrics["support_consistency_rate"], 3) == 0.941
    assert metrics["auditor_passed"] is True
    assert metrics["passed"] is True


def test_audit_quality_metrics_keeps_detected_violations_as_veto():
    metrics = _audit_quality_metrics({
        "evidence_grounding_rate": 1.0,
        "support_consistency_rate": 1.0,
        "pass_threshold": False,
        "detected_violations": [{"rule_id": "SI-001"}],
        "audit_findings": [{"support_consistency": True}],
    })

    assert metrics["has_detected_violations"] is True
    assert metrics["auditor_passed"] is False
    assert metrics["passed"] is False


def test_sa_evidence_density_gate_flags_explicit_biomarker_without_oncokb():
    state = {
        "patient_input": "结直肠癌，组织NGS提示 KRAS G12V。",
        "stage_1_agents": ["molecular-pathology-specialist"],
        "stage_2_agents": [],
        "sa_outputs": [
            {
                "agent": "molecular-pathology-specialist",
                "status": "success",
                "extraction_method": "structured_response",
                "tool_calls_made": [],
                "output": {"molecular_citations": []},
            }
        ],
        "messages": [],
    }

    signals = _scan_sa_evidence_coverage(state)

    assert any("no OncoKB tool call" in signal for signal in signals)


def test_sa_evidence_density_gate_flags_missing_testing_evidence_without_biomarker():
    state = {
        "patient_input": "结直肠癌脑转移，未提供分子检测结果。",
        "stage_1_agents": ["molecular-pathology-specialist"],
        "stage_2_agents": [],
        "sa_outputs": [
            {
                "agent": "molecular-pathology-specialist",
                "status": "success",
                "extraction_method": "structured_response",
                "tool_calls_made": [],
                "output": {
                    "further_testing_required": True,
                    "testing_priority": "建议完善分子检测",
                    "molecular_citations": [],
                },
            }
        ],
        "messages": [],
    }

    signals = _scan_sa_evidence_coverage(state)

    assert any("testing-recommendation evidence" in signal for signal in signals)


def test_triage_overrides_force_broad_brain_met_mdt_floor():
    patient_text = "肺癌脑转移，多发颅内病灶伴头痛和水肿，NGS提示EGFR突变。"
    flags = _apply_triage_safety_overrides({"has_cns_metastases": False}, patient_text)

    routed = _apply_mandatory_brain_met_routing([], patient_text, flags)

    assert flags["has_cns_metastases"] is True
    assert flags["needs_molecular_testing"] is True
    assert flags["has_mass_effect_or_hydrocephalus"] is True
    assert {
        "imaging-specialist",
        "radiation-oncology-specialist",
        "primary-oncology-specialist",
        "molecular-pathology-specialist",
        "neurosurgery-specialist",
    }.issubset(set(routed))


def test_report_metadata_marks_warning_completion_as_research_use_only():
    metadata = _build_report_metadata({
        "final_report": "{}",
        "gate_1_passed": True,
        "gate_2_passed": True,
        "gate_3_passed": True,
        "inline_citation_audit_passed": True,
        "gate_1_soft_warnings": ["coverage warning"],
        "actionability_warnings": ["KPS/PS缺失"],
    })

    assert metadata["completion_status"] == "completed_with_warnings"
    assert metadata["research_use_only"] is True
    assert "gate_1_soft_warnings" in metadata["warning_reasons"]
    assert "actionability_limited" in metadata["warning_reasons"]


def test_missing_core_facts_downgrade_executable_recommendations():
    report = {
        "patient_summary": {
            "primary_diagnosis": "原发不明脑转移",
            "kps_score": None,
        },
        "imaging_assessment": {
            "lesion_count": None,
            "max_diameter_cm": None,
        },
        "missing_data_that_changes_decision": ["KPS", "病灶数量", "最大径"],
        "mdt_consensus": "首选尽快实施WBRT 30 Gy/10次。",
        "radiation_plan": "建议WBRT 30 Gy/10次。",
        "systemic_therapy_recommendation": "推荐奥希替尼。",
        "surgical_assessment": "暂无手术。",
        "treatment_options": [
            {
                "modality_or_action": "WBRT 30 Gy/10次",
                "risks_or_limitations": "",
            }
        ],
    }

    warnings = _report_actionability_warnings(report)
    _downgrade_actionable_language_for_missing_data(report, warnings)

    assert any("KPS/PS缺失" in warning for warning in warnings)
    assert any("病灶数或最大径缺失" in warning for warning in warnings)
    assert any("原发肿瘤类型未明" in warning for warning in warnings)
    assert any("具体治疗/剂量/药物方向" in warning for warning in warnings)
    assert report["mdt_consensus"].startswith("【资料完整性限制】")
    assert "条件性MDT讨论" in report["treatment_options"][0]["risks_or_limitations"]


def test_actionability_warns_when_primary_histology_is_unconfirmed():
    report = {
        "patient_summary": {
            "primary_diagnosis": "脑转移瘤术后复发，疑肺源性，但原发癌种及组织学类型均需原发病理确认。",
            "kps_score": 80,
        },
        "imaging_assessment": {
            "lesion_count": 1,
            "max_diameter_cm": 2.0,
        },
        "missing_data_that_changes_decision": ["原发肿瘤病理类型与组织学分型未明确"],
        "mdt_consensus": "建议局部治疗。",
        "radiation_plan": "建议SRS。",
        "systemic_therapy_recommendation": "系统治疗待定。",
        "surgical_assessment": "暂无急诊手术。",
    }

    warnings = _report_actionability_warnings(report)

    assert any("原发肿瘤类型未明" in warning for warning in warnings)


def test_latest_sa_outputs_keeps_newest_revision_per_agent():
    outputs = [
        {"agent": "radiation-oncology-specialist", "output": {"version": 1}},
        {"agent": "primary-oncology-specialist", "output": {"version": 1}},
        {"agent": "radiation-oncology-specialist", "output": {"version": 2}},
    ]

    latest = _latest_sa_outputs(outputs)

    assert latest == [
        {"agent": "radiation-oncology-specialist", "output": {"version": 2}},
        {"agent": "primary-oncology-specialist", "output": {"version": 1}},
    ]


def test_inline_citation_audit_requires_structured_match():
    report = {
        "radiation_plan": "推荐WBRT 30 Gy/10次。[Local: search_evidence, Section: dose]",
        "claim_citations": [],
    }

    out = node_inline_citation_audit({
        "final_report": json.dumps(report, ensure_ascii=False),
        "messages": [],
    })

    assert out["inline_citation_audit_passed"] is False
    assert "inline tool reference" in out["inline_citation_audit_errors"][0]


def test_inline_citation_audit_passes_when_claim_citation_matches():
    report = {
        "radiation_plan": "推荐WBRT 30 Gy/10次。[NCCN CNS 2024]",
        "claim_citations": [
            {
                "claim": "WBRT standard dose",
                "citation": "NCCN CNS 2024",
                "evidence_level": "Level 4",
                "source_agent": "radiation-oncology-specialist",
                "verified": True,
                "tool_name": "fetch_evidence_passage",
                "tool_args_json": "{\"corpus_id\":\"nccn_cns\",\"start_line\":1742,\"end_line\":1748}",
            }
        ],
    }

    out = node_inline_citation_audit({
        "final_report": json.dumps(report, ensure_ascii=False),
        "messages": [],
    })

    assert out["inline_citation_audit_passed"] is True


def test_inline_citation_audit_ignores_explicit_evidence_gap_placeholder():
    report = {
        "follow_up_protocol": "随访间隔未获可审计证据。[Reference: 需临床医师补充关键文献]",
        "claim_citations": [],
    }

    out = node_inline_citation_audit({
        "final_report": json.dumps(report, ensure_ascii=False),
        "messages": [],
    })

    assert out["inline_citation_audit_passed"] is True


def test_merge_report_citations_appends_dropped_sa_citation():
    source = [
        {
            "claim": "WBRT dose",
            "citation": "NCCN CNS 2024",
            "evidence_level": "Level 4",
            "source_agent": "radiation-oncology-specialist",
            "verified": False,
            "tool_name": "fetch_evidence_passage",
            "tool_args_json": "{\"corpus_id\":\"nccn_cns\",\"start_line\":1742,\"end_line\":1748}",
            "source_core_summary": "wbrt: STANDARD DOSES INCLUDE 30 gY IN 10 FRACTIONS",
        }
    ]

    merged = _merge_report_citations([], source)

    assert merged == source


def test_merge_report_citations_drops_incompatible_llm_citation_instead_of_grafting_source():
    source = [
        {
            "claim": "Most common multi-fraction SRS dose schedules include 27 Gy in 3 fractions.",
            "citation": "NCCN CNS 2026 BMET-A",
            "evidence_level": "Category 2A",
            "source_agent": "radiation-oncology-specialist",
            "verified": True,
            "tool_name": "search_evidence",
            "tool_args_json": "{\"query\":\"fractionated SRS\"}",
            "source_core_summary": "MOST COMMON MULTI-FRACTION SRS DOSES INCLUDE 27 GY IN 3 FRACTIONS.",
        }
    ]
    llm = [
        {
            "claim": "WBRT standard doses include 30 Gy in 10 fractions and 20 Gy in 5 fractions.",
            "citation": "NCCN CNS 2026 BMET-A",
            "evidence_level": "Category 2A",
            "source_agent": "radiation-oncology-specialist",
            "verified": True,
            "tool_name": "search_evidence",
            "tool_args_json": "{\"query\":\"fractionated SRS\"}",
        }
    ]

    merged = _merge_report_citations(llm, source)

    assert merged == source
