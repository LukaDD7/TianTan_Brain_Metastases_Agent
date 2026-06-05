import json

from core.v9_orchestrator_graph import (
    _audit_quality_metrics,
    _latest_sa_outputs,
    _merge_report_citations,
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

    assert "no OncoKB tool call" in signals[0]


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

    assert "testing-recommendation evidence" in signals[0]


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
