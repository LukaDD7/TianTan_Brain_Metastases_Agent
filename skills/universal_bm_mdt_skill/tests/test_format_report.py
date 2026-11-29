import json
from datetime import date
import pytest
from skills.universal_bm_mdt_skill.scripts.format_report import (
    generate_html_report as _generate_html_report,
    generate_markdown_report as _generate_markdown_report,
)


def _execution_identity(index):
    return {
        "status": "success", "extraction_method": "structured_response",
        "output_id": f"test/source/{index}", "source_revision": 0,
    }


def generate_markdown_report(**kwargs):
    """Legacy formatting fixtures model the receipts produced by call_specialist."""
    outputs = kwargs.get("sa_outputs")
    if outputs is not None:
        kwargs["sa_outputs"] = [_execution_identity(index) | row
                                for index, row in enumerate(outputs)]
    return _generate_markdown_report(**kwargs)


def generate_html_report(**kwargs):
    outputs = kwargs.get("sa_outputs")
    if outputs is not None:
        kwargs["sa_outputs"] = [_execution_identity(index) | row
                                for index, row in enumerate(outputs)]
    return _generate_html_report(**kwargs)


def test_unexecuted_safety_gate_and_missing_agreement_stay_unavailable():
    report_dict = {
        "overall_confidence": "中",
        "mdt_consensus": "研究复核，未执行后续安全门。",
        "patient_summary": {
            "patient_demographics": "N/A",
            "primary_diagnosis": "N/A",
            "kps_score": "N/A",
        },
        "imaging_assessment": {},
        "claim_citations": [],
    }
    kwargs = dict(
        report_dict=report_dict,
        thread_id="test_gate_not_executed",
        gate_3_passed=None,
        safety_audit=None,
        sa_outputs=[],
        conflict_records=[],
        kendall_w=None,
        pairwise_kappa=None,
        gate_1_passed=False,
    )
    markdown = generate_markdown_report(**kwargs)
    html = generate_html_report(**kwargs)

    assert "Gate 3 Critical Safety Invariants | ⚠️ 未执行" in markdown
    assert "Gate 3 Critical Safety Invariants | ❌ 未通过" not in markdown
    assert "Major warnings | 未评估" in markdown
    assert "| **Kendall's W 一致率近似值** | N/A |" in markdown
    assert "| **平均配对 Cohen's Kappa** | N/A |" in markdown
    assert "| 0.600 |" not in markdown
    assert "| 0.389 |" not in markdown
    assert "未执行 (NOT RUN)" in html
    assert "阻断 (Safety Violation)" not in html
    assert "Major warnings 未评估" in html
    assert "未生成结构化冲突记录；一致性统计未提供" in markdown
    assert "**外部证据扎根率 (EGR)**: `N/A`" in markdown
    assert "**证据扎根率 (EGR)**: `0.000`" not in markdown


def test_generate_markdown_report():
    report_dict = {
        "overall_confidence": "High",
        "mdt_consensus": "建议采用奥西替尼+SRS放疗方案",
        "patient_summary": {
            "patient_id": "DEMO_PATIENT_002",
            "patient_visit_label": "V1",
            "patient_source_file": "patient_input/demo_set_a/patient_demo_002_input.txt",
            "patient_demographics": "54岁女性，既往肺癌脑转移开颅术后",
            "primary_diagnosis": "NSCLC，肺腺癌",
            "kps_score": 80
        },
        "imaging_assessment": {
            "key_imaging_findings": "右侧桥小脑角可见不规则强化影",
            "lesion_count": 1,
            "max_diameter_cm": 2.5,
            "mass_effect": "mild"
        },
        "primary_tumor_assessment": "肺部原发灶稳定，无系统性进展。",
        "molecular_profile": "EGFR 19del 阳性，T790M 待检。",
        "surgical_assessment": "患者目前无紧急手术减压指征，SRS优先。",
        "radiation_plan": "推荐局部行 fSRT 27Gy/3fx 治疗。",
        "systemic_therapy_recommendation": "继续奥西替尼 80mg QD 作为系统治疗。",
        "follow_up_protocol": "建议每2-3个月复查头部MRI增强。",
        "claim_citations": [
            {
                "source_agent": "radiation-oncology-specialist",
                "citation": "PMID: 31586411",
                "evidence_level": "Level 1",
                "claim": "fSRT 27Gy/3fx has high local control.",
                "verified": True
            }
        ]
    }

    markdown = generate_markdown_report(
        report_dict=report_dict,
        thread_id="test_thread_12345",
        gate_3_passed=True,
        safety_audit={"minor_violations": []},
        sa_outputs=[],
        conflict_records=[],
        kendall_w=0.85,
        pairwise_kappa=0.62,
        conflicts_detected=1
    )

    assert "# MDT 多学科综合诊疗报告" in markdown
    assert "Module 0: 患者信息与病例摘要" in markdown
    assert "DEMO_PATIENT_002" in markdown
    assert "patient_input/demo_set_a/patient_demo_002_input.txt" in markdown
    assert "fSRT 27Gy/3fx" in markdown
    assert "分子检测与证据补全" in markdown
    assert "分子重检计划（最高优先级）" not in markdown
    # Check that citation is woven into radiation text
    assert "[PubMed: PMID 31586411]" in report_dict["radiation_plan"]
    print("✅ test_generate_markdown_report passed successfully!")


def test_generate_html_report_escapes_bracketed_drug_labels_without_truncation():
    report_dict = {
        "overall_confidence": "中",
        "mdt_consensus": "继续评估。",
        "patient_summary": {
            "patient_id": "605525",
            "patient_demographics": "61岁男性",
            "primary_diagnosis": "结肠癌",
            "kps_score": None,
        },
        "imaging_assessment": {},
        "primary_tumor_assessment": "系统治疗证据需结合局部治疗。",
        "claim_citations": [
            {
                "source_agent": "primary-oncology-specialist",
                "citation": "DailyMed: TEMOZOLOMIDE CAPSULE [OPKO PHARMACEUTICALS, LLC]",
                "evidence_level": "Drug label",
                "claim": "Temozolomide label lookup succeeded.",
                "verified": True,
                "tool_name": "drug_label_lookup_skill",
                "tool_args_json": '{"drug_name":"temozolomide"}',
            }
        ],
    }

    html = generate_html_report(
        report_dict=report_dict,
        thread_id="test_html",
        gate_3_passed=True,
        safety_audit={},
        sa_outputs=[],
        conflict_records=[],
        gate_1_passed=True,
        audit_result={"evidence_grounding_rate": 1.0, "support_consistency_rate": 1.0},
    )

    assert "<!doctype html>" in html
    assert "DailyMed: TEMOZOLOMIDE CAPSULE [OPKO PHARMACEUTICALS, LLC]" in html
    assert "OPKO PHARMACEUTICALS, LLC..." not in html
    assert "&quot;drug_name&quot;" in html


def test_generate_html_report_renders_research_status_banner():
    report_dict = {
        "overall_confidence": "中",
        "mdt_consensus": "建议作为研究样本复核。",
        "patient_summary": {
            "patient_demographics": "N/A",
            "primary_diagnosis": "N/A",
            "kps_score": "N/A",
        },
        "imaging_assessment": {},
        "claim_citations": [],
        "report_metadata": {
            "completion_status": "completed_with_warnings",
            "gate_1_passed": True,
            "gate_2_passed": True,
            "gate_3_passed": True,
            "inline_citation_audit_passed": False,
            "warning_reasons": ["inline_citation_audit_unresolved"],
            "inline_citation_audit_errors": ["systemic_therapy_recommendation: citation format issue"],
        },
    }

    html = generate_html_report(
        report_dict=report_dict,
        thread_id="test_status_banner",
        gate_3_passed=True,
        safety_audit={},
        sa_outputs=[],
        conflict_records=[],
    )

    assert "研究运行状态" in html
    assert "已生成报告，含研究审阅警告" in html
    assert "Inline citation: FAIL" in html
    assert "systemic_therapy_recommendation: citation format issue" in html
    assert "会诊状态: <span class=\"unknown\">带警告完成 (REVIEW REQUIRED)</span>" in html
    assert "会诊状态: <span class=\"passed\"" not in html


def test_markdown_uses_metadata_status_instead_of_gate3_safety_violation_label():
    report_dict = {
        "overall_confidence": "中",
        "mdt_consensus": "建议带警告复核。",
        "patient_summary": {
            "patient_demographics": "N/A",
            "primary_diagnosis": "N/A",
            "kps_score": "N/A",
        },
        "imaging_assessment": {},
        "claim_citations": [],
        "report_metadata": {
            "completion_status": "completed_with_warnings",
            "research_use_only": True,
        },
    }

    markdown = generate_markdown_report(
        report_dict=report_dict,
        thread_id="test_metadata_status",
        gate_3_passed=False,
        safety_audit={},
        sa_outputs=[],
        conflict_records=[],
    )

    assert "**会诊状态**: ⚠️ 带警告完成 (REVIEW REQUIRED)" in markdown
    assert "Safety Violation" not in markdown


def test_failed_audit_is_not_described_as_warning_admission():
    report_dict = {
        "overall_confidence": "中",
        "mdt_consensus": "仅供研究复核。",
        "patient_summary": {
            "patient_demographics": "N/A",
            "primary_diagnosis": "N/A",
            "kps_score": "N/A",
        },
        "imaging_assessment": {},
        "claim_citations": [],
        "report_metadata": {
            "completion_status": "research_report_saved_with_unresolved_gates",
            "gate_1_passed": False,
            "gate_2_passed": None,
            "gate_3_passed": True,
            "failure_arbitration_warning": "",
        },
    }
    kwargs = dict(
        report_dict=report_dict,
        thread_id="test_failed_audit_status",
        gate_3_passed=True,
        safety_audit={},
        sa_outputs=[],
        conflict_records=[],
        gate_1_passed=False,
        gate_1_metrics={"egr": 1.0, "support_consistency_rate": 0.7, "passed": False},
    )

    markdown = generate_markdown_report(**kwargs)
    html = generate_html_report(**kwargs)

    assert "质量门未全部通过" in markdown
    assert "未获临床批准" in markdown
    assert "仲裁后带警示放行" not in markdown
    assert "仲裁后带警示放行" not in html
    assert "已生成研究报告，质量门未全通过" in html
    assert "会诊状态: <span class=\"failed\">研究报告，质量门未全通过</span>" in html
    assert "会诊状态: <span class=\"passed\"" not in html


def test_html_status_banner_renders_actionability_warnings():
    report_dict = {
        "overall_confidence": "中",
        "mdt_consensus": "仅作条件性MDT讨论。",
        "patient_summary": {
            "patient_demographics": "N/A",
            "primary_diagnosis": "N/A",
            "kps_score": "N/A",
        },
        "imaging_assessment": {},
        "claim_citations": [],
        "report_metadata": {
            "completion_status": "completed_with_warnings",
            "gate_1_passed": True,
            "gate_2_passed": True,
            "gate_3_passed": True,
            "inline_citation_audit_passed": True,
            "warning_reasons": ["actionability_limited"],
            "actionability_warnings": ["KPS/PS缺失：治疗强度不可执行化。"],
        },
    }

    html = generate_html_report(
        report_dict=report_dict,
        thread_id="test_actionability_banner",
        gate_3_passed=True,
        safety_audit={},
        sa_outputs=[],
        conflict_records=[],
    )

    assert "actionability_limited" in html
    assert "KPS/PS缺失：治疗强度不可执行化。" in html


def test_formatter_prefers_final_gate_1_metrics_over_stale_audit_result():
    report_dict = {
        "overall_confidence": "中",
        "mdt_consensus": "证据经修订后通过。",
        "patient_summary": {
            "patient_demographics": "N/A",
            "primary_diagnosis": "N/A",
            "kps_score": "N/A",
        },
        "imaging_assessment": {},
        "claim_citations": [],
    }

    markdown = generate_markdown_report(
        report_dict=report_dict,
        thread_id="test_gate_metrics",
        gate_3_passed=True,
        safety_audit={},
        sa_outputs=[],
        conflict_records=[],
        audit_result={
            "evidence_grounding_rate": 0.5,
            "support_consistency_rate": 0.5,
            "pass_threshold": False,
        },
        gate_1_passed=True,
        gate_1_metrics={
            "egr": 1.0,
            "support_consistency_rate": 1.0,
            "passed": True,
        },
    )
    html = generate_html_report(
        report_dict=report_dict,
        thread_id="test_gate_metrics",
        gate_3_passed=True,
        safety_audit={},
        sa_outputs=[],
        conflict_records=[],
        audit_result={
            "evidence_grounding_rate": 0.5,
            "support_consistency_rate": 0.5,
            "pass_threshold": False,
        },
        gate_1_passed=True,
        gate_1_metrics={
            "egr": 1.0,
            "support_consistency_rate": 1.0,
            "passed": True,
        },
    )

    assert "**外部证据扎根率 (EGR)**: `1.000`" in markdown
    assert "**支持一致率 (SCR)**: `1.000`" in markdown
    assert "AUDIT PASSED" in markdown
    assert "<td>1.000</td>" in html
    assert "<td>审计通过</td>" in html


def test_html_formatter_uses_current_treatment_option_and_kdp_field_names():
    report_dict = {
        "overall_confidence": "中",
        "mdt_consensus": "建议综合治疗。",
        "patient_summary": {
            "patient_demographics": "N/A",
            "primary_diagnosis": "N/A",
            "kps_score": "N/A",
        },
        "imaging_assessment": {},
        "treatment_options": [
            {
                "option_id": "option_a",
                "domain": "local_therapy",
                "modality_or_action": "WBRT 30 Gy/10次",
                "when_to_choose": "多发病灶且SRS条件不足。",
                "risks_or_limitations": "需核对既往剂量分布。",
                "confidence": 0.74,
            }
        ],
        "claim_citations": [],
    }
    sa_outputs = [
        {
            "agent": "radiation-oncology-specialist",
            "output": {
                "kdp_votes": [
                    {
                        "kdp_id": "local_therapy_modality",
                        "chosen_option": "WBRT",
                        "confidence": 0.55,
                        "evidence_level": "Level 4",
                        "rationale_summary": "多发且涉及脑干；SRS阈值参数不足。",
                    }
                ]
            },
        }
    ]

    html = generate_html_report(
        report_dict=report_dict,
        thread_id="test_html_fields",
        gate_3_passed=True,
        safety_audit={},
        sa_outputs=sa_outputs,
        conflict_records=[],
    )

    assert "WBRT 30 Gy/10次" in html
    assert "需核对既往剂量分布" in html
    assert "多发且涉及脑干；SRS阈值参数不足。" in html
    assert (
        "<th>KDP</th><th>选择</th><th>置信度</th><th>证据级别</th><th>理由</th>"
        "</tr></thead><tbody><tr><td>local_therapy_modality</td><td>WBRT</td>"
        "<td>0.55</td><td>Level 4</td><td>多发且涉及脑干；SRS阈值参数不足。</td>"
        in html
    )


def test_formatter_does_not_render_failed_label_lookup_as_physical_citation():
    report_dict = {
        "overall_confidence": "中",
        "mdt_consensus": "建议补齐安全证据后再实施。",
        "patient_summary": {
            "patient_demographics": "N/A",
            "primary_diagnosis": "N/A",
            "kps_score": "N/A",
        },
        "imaging_assessment": {},
        "claim_citations": [],
    }
    sa_outputs = [
        {
            "agent": "primary-oncology-specialist",
            "output": {
                "systemic_control_status": "unknown",
                "recommended_systemic_drug": "mechanism conversion",
                "oncology_citations": [
                    {
                        "claim": "Amivantamab label lookup failed.",
                        "citation": "DailyMed/openFDA label lookup error 404",
                        "evidence_level": "Drug label",
                        "tool_name": "drug_label_lookup_skill",
                    },
                    {
                        "claim": "Patient-specific timeline.",
                        "citation": "Patient record timeline",
                        "evidence_level": "N/A",
                        "tool_name": "patient_record",
                    },
                ],
            },
        }
    ]

    markdown = generate_markdown_report(
        report_dict=report_dict,
        thread_id="test_failed_label_gap",
        gate_3_passed=True,
        safety_audit={},
        sa_outputs=sa_outputs,
        conflict_records=[],
    )
    html = generate_html_report(
        report_dict=report_dict,
        thread_id="test_failed_label_gap",
        gate_3_passed=True,
        safety_audit={},
        sa_outputs=sa_outputs,
        conflict_records=[],
    )

    assert "DailyMed/openFDA label lookup error 404" not in markdown
    assert "DailyMed/openFDA label lookup error 404" not in html
    assert "Patient record timeline" in markdown
    assert "Patient record timeline" in html


def test_html_formatter_collapses_adjacent_duplicate_inline_citations():
    report_dict = {
        "overall_confidence": "中",
        "mdt_consensus": "建议综合治疗[OncoKB EGFR L858R Level 1][OncoKB EGFR L858R Level 1]。",
        "patient_summary": {
            "patient_demographics": "N/A",
            "primary_diagnosis": "肺腺癌[OncoKB EGFR L858R Level 1][OncoKB EGFR L858R Level 1]",
            "kps_score": "N/A",
        },
        "imaging_assessment": {},
        "molecular_profile": "EGFR L858R阳性[OncoKB EGFR L858R Level 1][OncoKB EGFR L858R Level 1]。",
        "claim_citations": [
            {
                "source_agent": "molecular-pathology-specialist",
                "citation": "OncoKB EGFR L858R Level 1",
                "evidence_level": "Level 1",
                "claim": "EGFR L858R is actionable.",
                "verified": True,
                "tool_name": "oncokb_query_skill",
            }
        ],
    }

    html = generate_html_report(
        report_dict=report_dict,
        thread_id="test_duplicate_inline_citations",
        gate_3_passed=True,
        safety_audit={},
        sa_outputs=[],
        conflict_records=[],
    )

    duplicate = "[OncoKB EGFR L858R Level 1][OncoKB EGFR L858R Level 1]"
    assert duplicate not in html
    assert html.count("[OncoKB EGFR L858R Level 1]") == 3


def test_formatter_replaces_empty_orchestrator_placeholder_slots():
    report_dict = {
        "overall_confidence": "中",
        "mdt_consensus": "建议多学科复核。",
        "patient_summary": {
            "patient_demographics": "N/A",
            "primary_diagnosis": "N/A",
            "kps_score": "N/A",
        },
        "imaging_assessment": {},
        "surgical_assessment": "本报告不得擅自填写固定天数，故统一说明为：。若后续证实颅压风险升高，需再评估。",
        "claim_citations": [],
    }

    markdown = generate_markdown_report(
        report_dict=report_dict,
        thread_id="test_empty_placeholder",
        gate_3_passed=True,
        safety_audit={},
        sa_outputs=[],
        conflict_records=[],
    )
    html = generate_html_report(
        report_dict=report_dict,
        thread_id="test_empty_placeholder",
        gate_3_passed=True,
        safety_audit={},
        sa_outputs=[],
        conflict_records=[],
    )

    assert "故统一说明为：。" not in markdown
    assert "具体剂量/参数未在检索证据中明确" in markdown
    assert "故统一说明为：。" not in html
    assert "具体剂量/参数未在检索证据中明确" in html


def test_academic_formatter_collapses_adjacent_duplicate_citations():
    report_dict = {
        "overall_confidence": "High",
        "mdt_consensus": "推荐 fSRT[NCCN CNS 2026 BMET-A][NCCN CNS 2026 BMET-A]。",
        "patient_summary": {
            "patient_demographics": "N/A",
            "primary_diagnosis": "N/A",
            "kps_score": "N/A",
        },
        "imaging_assessment": {},
        "claim_citations": [
            {
                "source_agent": "radiation-oncology-specialist",
                "citation": "NCCN CNS 2026 BMET-A",
                "evidence_level": "Category 2A",
                "claim": "SRS/fSRT dose support.",
                "verified": True,
            }
        ],
    }

    markdown = generate_markdown_report(
        report_dict=report_dict,
        thread_id="test_thread_duplicate_citations",
        gate_3_passed=True,
        safety_audit={},
        sa_outputs=[],
        conflict_records=[],
    )

    assert "[1][1]" not in markdown
    assert "推荐 fSRT[1]。" in markdown


def test_formatter_renders_unknown_imaging_measurements_without_none_units():
    report_dict = {
        "overall_confidence": "低",
        "mdt_consensus": "需补充薄层增强MRI后再定局部方案。",
        "patient_summary": {
            "patient_demographics": "N/A",
            "primary_diagnosis": "N/A",
            "kps_score": None,
        },
        "imaging_assessment": {
            "lesion_count": None,
            "max_diameter_cm": None,
            "mass_effect": "none",
            "key_imaging_findings": "MRI未提供可审计病灶数和最大径。",
        },
        "primary_tumor_assessment": "N/A",
        "claim_citations": [],
    }

    markdown = generate_markdown_report(
        report_dict=report_dict,
        thread_id="test_unknown_imaging",
        gate_3_passed=True,
        safety_audit={},
        sa_outputs=[],
        conflict_records=[],
    )

    assert "None 个" not in markdown
    assert "None cm" not in markdown
    assert "| **活动性病灶数量 (Lesions)** | 未提供 |" in markdown
    assert "| **最大径 (Max Diameter)** | 未提供 |" in markdown


def test_academic_formatter_removes_extra_bracket_after_numbered_citations():
    report_dict = {
        "overall_confidence": "High",
        "mdt_consensus": "桥接治疗需监测骨髓抑制[openFDA drug label]][NCCN_CNS]。",
        "patient_summary": {
            "patient_demographics": "N/A",
            "primary_diagnosis": "N/A",
            "kps_score": "N/A",
        },
        "imaging_assessment": {},
        "claim_citations": [],
    }

    markdown = generate_markdown_report(
        report_dict=report_dict,
        thread_id="test_thread_extra_bracket",
        gate_3_passed=True,
        safety_audit={},
        sa_outputs=[],
        conflict_records=[],
    )

    assert "骨髓抑制[1][2]。" in markdown
    assert "[1]]" not in markdown


def test_formatter_processes_overall_confidence_citations():
    report_dict = {
        "overall_confidence": "系统治疗依据不足[ESMO NSCLC][ESMO NSCLC]。",
        "mdt_consensus": "建议补充分子检测。",
        "patient_summary": {
            "patient_demographics": "N/A",
            "primary_diagnosis": "N/A",
            "kps_score": "N/A",
        },
        "imaging_assessment": {},
        "claim_citations": [
            {
                "source_agent": "primary-oncology-specialist",
                "citation": "ESMO NSCLC",
                "evidence_level": "Category 1",
                "claim": "ESMO supports molecular testing.",
                "verified": True,
            }
        ],
    }

    markdown = generate_markdown_report(
        report_dict=report_dict,
        thread_id="test_thread_overall_confidence",
        gate_3_passed=True,
        safety_audit={},
        sa_outputs=[],
        conflict_records=[],
    )

    assert "系统治疗依据不足[1]。" in markdown
    assert "[ESMO NSCLC][ESMO NSCLC]" not in markdown


def test_formatter_omits_internal_evidence_gap_citations_from_sa_module():
    report_dict = {
        "overall_confidence": "中等",
        "mdt_consensus": "建议补充分子检测。",
        "patient_summary": {
            "patient_demographics": "N/A",
            "primary_diagnosis": "N/A",
            "kps_score": "N/A",
        },
        "imaging_assessment": {},
        "claim_citations": [],
    }
    sa_outputs = [
        {
            "agent": "molecular-pathology-specialist",
            "output": {
                "variant_details": [],
                "further_testing_required": True,
                "therapy_options": [],
                "molecular_citations": [
                    {
                        "citation": "PubMed:（需在本会话进一步执行pubmed_search_skill以获得具体PMID；当前未调用工具检索，故此条为证据缺口占位，不应视为已验证）",
                        "evidence_level": "Level 2",
                    },
                    {
                        "citation": "ESMO NSCLC molecular testing section",
                        "evidence_level": "Category 1",
                    },
                ],
            },
        }
    ]

    markdown = generate_markdown_report(
        report_dict=report_dict,
        thread_id="test_thread_gap_citations",
        gate_3_passed=True,
        safety_audit={},
        sa_outputs=sa_outputs,
        conflict_records=[],
    )

    assert "证据缺口占位" not in markdown
    assert "当前未调用工具检索" not in markdown
    assert "ESMO NSCLC molecular testing section" in markdown


def test_formatter_converts_inline_evidence_gap_placeholder_to_clinical_note_not_reference():
    report_dict = {
        "overall_confidence": "中等",
        "mdt_consensus": (
            "依沃西单抗 CNS 穿透证据不足"
            "[Evidence gap (no successful CNS penetrance/guideline hits for 依沃西单抗 regimen in this session)]。"
        ),
        "patient_summary": {
            "patient_demographics": "61岁男性",
            "primary_diagnosis": "结直肠癌脑转移",
            "kps_score": 60,
        },
        "imaging_assessment": {},
        "claim_citations": [
            {
                "source_agent": "orchestrator",
                "citation": "Evidence gap (no successful CNS penetrance/guideline hits for 依沃西单抗 regimen in this session)",
                "evidence_level": "N/A",
                "claim": "本会话未获得依沃西单抗 CNS 证据。",
                "verified": False,
                "tool_name": None,
            }
        ],
    }

    markdown = generate_markdown_report(
        report_dict=report_dict,
        thread_id="test_thread_evidence_gap_inline",
        gate_3_passed=True,
        safety_audit={},
        sa_outputs=[],
        conflict_records=[],
    )

    assert "[Evidence gap" not in markdown
    assert "证据缺口：本会话未检索到可审计物理证据" in markdown
    assert "`evidence_gap`" in markdown


def test_formatter_does_not_autoweave_positive_citations_into_evidence_gap_text():
    report_dict = {
        "overall_confidence": "中等",
        "primary_tumor_assessment": (
            "当前方案卡培他滨的CNS穿透证据缺口，"
            "本轮未提供可审计的CNS药代证据，不能据此推断颅内药物学优势。"
        ),
        "mdt_consensus": "建议局部治疗优先。",
        "patient_summary": {
            "patient_demographics": "61岁男性",
            "primary_diagnosis": "结直肠癌脑转移",
            "kps_score": 60,
        },
        "imaging_assessment": {},
        "claim_citations": [
            {
                "source_agent": "primary-oncology-specialist",
                "citation": "DailyMed capecitabine label (queried via drug_label_lookup_skill)",
                "evidence_level": "Drug label",
                "claim": "Capecitabine requires toxicity monitoring.",
                "verified": True,
                "tool_name": "drug_label_lookup_skill",
            }
        ],
    }

    markdown = generate_markdown_report(
        report_dict=report_dict,
        thread_id="test_thread_no_gap_autoweave",
        gate_3_passed=True,
        safety_audit={},
        sa_outputs=[],
        conflict_records=[],
    )

    assert "CNS穿透证据缺口" in markdown
    assert "CNS穿透证据缺口，" in markdown
    assert "CNS穿透证据缺口[1]" not in markdown
    assert "药品说明书/标签数据库证据" not in markdown


def test_formatter_uses_current_date_and_normalises_null_tool_name():
    report_dict = {
        "overall_confidence": "中等",
        "mdt_consensus": "影像事实来自患者记录[Patient MRI observation]。",
        "patient_summary": {
            "patient_demographics": "61岁男性",
            "primary_diagnosis": "结直肠癌脑转移",
            "kps_score": 60,
        },
        "imaging_assessment": {},
        "claim_citations": [
            {
                "source_agent": "neurosurgery-specialist",
                "citation": "Patient MRI observation",
                "evidence_level": "N/A",
                "claim": "最大病灶约2.2cm。",
                "verified": True,
                "tool_name": "null",
            }
        ],
    }

    markdown = generate_markdown_report(
        report_dict=report_dict,
        thread_id="test_thread_date_null_tool",
        gate_3_passed=True,
        safety_audit={},
        sa_outputs=[],
        conflict_records=[],
    )

    today = date.today().isoformat()
    assert f"**生成时间**: {today}" in markdown
    assert f"*报告自动生成时间: {today}*" in markdown
    assert "2026-05-24" not in markdown
    assert "`patient_record`" in markdown
    assert "`null`" not in markdown


def test_formatter_numbers_local_cns_penetration_citations_and_dedupes_sa_list():
    report_dict = {
        "overall_confidence": "若证实EGFR敏感突变，奥希替尼有CNS穿透依据[local_cns_penetration_db][local_cns_penetration_db]。",
        "mdt_consensus": "建议补充分子检测。",
        "patient_summary": {
            "patient_demographics": "N/A",
            "primary_diagnosis": "N/A",
            "kps_score": "N/A",
        },
        "imaging_assessment": {},
        "claim_citations": [],
    }
    sa_outputs = [
        {
            "agent": "radiation-oncology-specialist",
            "output": {
                "radiation_citations": [
                    {"citation": "NCCN_CNS", "evidence_level": "Category 2A"},
                    {"citation": "NCCN_CNS", "evidence_level": "Category 2A"},
                ],
            },
        }
    ]

    markdown = generate_markdown_report(
        report_dict=report_dict,
        thread_id="test_thread_local_cns",
        gate_3_passed=True,
        safety_audit={},
        sa_outputs=sa_outputs,
        conflict_records=[],
    )

    assert "奥希替尼有CNS穿透依据[1]。" in markdown
    assert "[local_cns_penetration_db]" not in markdown
    assert markdown.count("*NCCN_CNS* (Category 2A)") == 1


def test_formatter_renders_real_treatment_options_and_no_hardcoded_module4_rows():
    report_dict = {
        "overall_confidence": "中等",
        "mdt_consensus": "首选SRS，系统治疗待分子检测。",
        "patient_summary": {
            "patient_demographics": "N/A",
            "primary_diagnosis": "N/A",
            "kps_score": "N/A",
        },
        "imaging_assessment": {},
        "treatment_options": [
            {
                "option_id": "local_srs",
                "domain": "local_therapy",
                "modality_or_action": "SRS 18 Gy/1次",
                "rationale": "有限脑转移优先局部控制[NCCN_CNS]。",
                "when_to_choose": "病灶数有限且无急诊手术指征。",
                "risks_or_limitations": "需评估水肿和危及器官约束。",
                "evidence_citation_ids": ["NCCN_CNS"],
                "confidence": 0.76,
            },
            {
                "option_id": "molecular_retest",
                "domain": "molecular_testing",
                "modality_or_action": "组织/血浆NGS复检",
                "rationale": "明确EGFR耐药机制。",
                "when_to_choose": "既往靶向治疗后进展。",
                "risks_or_limitations": "取材失败会限制系统治疗排序。",
                "evidence_citation_ids": [],
                "confidence": 0.82,
            },
        ],
        "claim_citations": [],
    }
    sa_outputs = [
        {
            "agent": "radiation-oncology-specialist",
            "output": {
                "kdp_votes": [
                    {
                        "kdp_id": "local_therapy_modality",
                        "chosen_option": "SRS",
                        "confidence": 0.76,
                        "evidence_level": "Category 2A",
                        "rationale_summary": "有限脑转移。",
                    }
                ]
            },
        }
    ]

    markdown = generate_markdown_report(
        report_dict=report_dict,
        thread_id="test_thread_treatment_options",
        gate_3_passed=True,
        safety_audit={},
        sa_outputs=sa_outputs,
        conflict_records=[],
    )

    assert "Orchestrator 多方案综合路径" in markdown
    assert "local_srs" in markdown
    assert "SRS 18 Gy/1次" in markdown
    assert "molecular_retest" in markdown
    assert "专科 KDP 投票摘要" in markdown
    assert "local_therapy_modality" in markdown
    assert "结节约 1.2 cm" not in markdown
    assert "**靶向治疗优先 (EGFR-TKI)**" not in markdown


def test_formatter_does_not_render_hardcoded_prognostic_values():
    report_dict = {
        "overall_confidence": "中等",
        "mdt_consensus": "局部治疗以症状控制为目标。",
        "patient_summary": {
            "patient_id": "DEMO_PATIENT_006",
            "patient_visit_label": "V1",
            "patient_source_file": "patient_input/demo_set_a/patient_demo_006_input.txt",
            "patient_demographics": "57岁男性，KPS 60分，多线治疗后。",
            "primary_diagnosis": "胃/贲门腺癌，肺、肝及脑转移。",
            "kps_score": 60,
        },
        "imaging_assessment": {
            "lesion_count": 2,
            "max_diameter_cm": 3.4,
            "mass_effect": "moderate",
        },
        "primary_tumor_assessment": "肺、肝转移，多线治疗后，系统控制状态unknown。",
        "treatment_options": [
            {
                "option_id": "local_fsrt",
                "domain": "local_therapy",
                "modality_or_action": "fSRT用于局部控制/症状缓解",
                "rationale": "大病灶分次照射。",
                "when_to_choose": "不适合手术。",
                "risks_or_limitations": "多线治疗背景，获益需谨慎。",
                "confidence": 0.6,
            }
        ],
        "claim_citations": [],
    }

    markdown = generate_markdown_report(
        report_dict=report_dict,
        thread_id="test_thread_prognosis",
        gate_3_passed=True,
        safety_audit={},
        sa_outputs=[],
        conflict_records=[],
    )

    assert "Orchestrator 未提供结构化 prognostic_assessment" in markdown
    assert "**年龄**: 57 岁" not in markdown
    assert "**KPS 评分**: 60" not in markdown
    assert "**脑转移病灶数**: 2 个" not in markdown
    assert "治疗意图校准" not in markdown
    assert "多线治疗及颅外转移背景" not in markdown
    assert "54 岁" not in markdown
    assert "假定 80" not in markdown
    assert "单发 1 个" not in markdown
    assert "12 - 18个月" not in markdown


def test_formatter_renders_orchestrator_prognostic_assessment_only_when_supplied():
    report_dict = {
        "overall_confidence": "中等",
        "mdt_consensus": "综合评估。",
        "prognostic_assessment": "Orchestrator 判断：因KPS未明且当前MRI病灶数不完整，暂不计算DS-GPA[NCCN_CNS]。",
        "patient_summary": {
            "patient_demographics": "57岁男性",
            "primary_diagnosis": "胃癌脑转移",
            "kps_score": 60,
        },
        "imaging_assessment": {},
        "claim_citations": [
            {
                "source_agent": "radiation-oncology-specialist",
                "citation": "NCCN_CNS",
                "evidence_level": "Category 2A",
                "claim": "Brain metastasis guideline reference.",
                "verified": True,
            }
        ],
    }

    markdown = generate_markdown_report(
        report_dict=report_dict,
        thread_id="test_thread_prognosis_supplied",
        gate_3_passed=True,
        safety_audit={},
        sa_outputs=[],
        conflict_records=[],
    )

    assert "Orchestrator 判断：因KPS未明且当前MRI病灶数不完整，暂不计算DS-GPA[1]。" in markdown
    assert "Orchestrator 未提供结构化 prognostic_assessment" not in markdown


def test_formatter_uses_module2_numbering_and_readable_specialist_fields():
    report_dict = {
        "overall_confidence": "中等",
        "mdt_consensus": "综合评估。",
        "patient_summary": {
            "patient_demographics": "57岁男性",
            "primary_diagnosis": "胃癌脑转移",
            "kps_score": 60,
        },
        "imaging_assessment": {},
        "claim_citations": [],
    }
    sa_outputs = [
        {
            "agent": "imaging-specialist",
            "output": {
                "lesion_count": 2,
                "max_diameter_cm": 3.4,
                "mass_effect_level": "moderate",
                "reasoning": "左CPA和右顶枕病灶。",
                "kdp_votes": [],
            },
        },
        {
            "agent": "primary-oncology-specialist",
            "output": {
                "systemic_control_status": "unknown",
                "treatment_line": None,
                "treatment_line_certainty": "ambiguous",
                "treatment_line_summary": "既往接受多种方案，缺少清晰疗效节点，不能可靠区分维持、再挑战与新线治疗。",
                "kps_score": None,
                "cns_penetrance_level": "none",
                "recommended_systemic_drug": None,
                "reasoning": "治疗史复杂，保留不确定性。",
                "kdp_votes": [],
            },
        },
        {
            "agent": "molecular-pathology-specialist",
            "output": {
                "variant_details": ["HER2 IHC 1+；不能直接按HER2阳性处理。"],
                "further_testing_required": True,
                "testing_priority": ["HER2 ISH/FISH", "PD-L1", "CLDN18.2"],
                "therapy_options": [],
                "kdp_votes": [],
            },
        },
    ]

    markdown = generate_markdown_report(
        report_dict=report_dict,
        thread_id="test_thread_module2",
        gate_3_passed=True,
        safety_audit={},
        sa_outputs=sa_outputs,
        conflict_records=[],
    )

    assert "### 2.1 影像专科" in markdown
    assert "### 2.2 原发肿瘤专科" in markdown
    assert "### 2.3 分子病理专科" in markdown
    assert "### 3.1 影像专科" not in markdown
    assert "治疗线数：未能精确判定（ambiguous）" in markdown
    assert "治疗线摘要" in markdown
    assert "分子结果与解释" in markdown
    assert "HER2 IHC 1+" in markdown


def test_formatter_hides_treatment_line_number_when_certainty_is_unknown():
    report_dict = {
        "overall_confidence": "中等",
        "mdt_consensus": "综合评估。",
        "patient_summary": {
            "patient_demographics": "57岁男性",
            "primary_diagnosis": "胃癌脑转移",
            "kps_score": 60,
        },
        "imaging_assessment": {},
        "claim_citations": [],
    }
    sa_outputs = [
        {
            "agent": "primary-oncology-specialist",
            "output": {
                "systemic_control_status": "unknown",
                "treatment_line": 5,
                "treatment_line_certainty": "unknown",
                "kps_score": 60,
                "cns_penetrance_level": "none",
                "recommended_systemic_drug": None,
                "reasoning": "治疗线数不能从复杂病史可靠计算。",
                "kdp_votes": [],
            },
        }
    ]

    markdown = generate_markdown_report(
        report_dict=report_dict,
        thread_id="test_thread_ambiguous_line",
        gate_3_passed=True,
        safety_audit={},
        sa_outputs=sa_outputs,
        conflict_records=[],
    )

    assert "治疗线数：未能精确判定（unknown）" in markdown
    assert "治疗线数：5 线" not in markdown


def test_formatter_displays_missing_kps_as_chinese_not_python_none():
    report_dict = {
        "overall_confidence": "中等",
        "mdt_consensus": "综合评估。",
        "patient_summary": {
            "patient_demographics": "61岁男性",
            "primary_diagnosis": "结直肠癌脑转移",
            "kps_score": None,
        },
        "imaging_assessment": {},
        "claim_citations": [],
    }

    markdown = generate_markdown_report(
        report_dict=report_dict,
        thread_id="test_thread_missing_kps",
        gate_3_passed=True,
        safety_audit={},
        sa_outputs=[],
        conflict_records=[],
    )

    assert "| **KPS 评分 (KPS Score)** | 未提供 |" in markdown
    assert "| **KPS 评分 (KPS Score)** | None |" not in markdown


def test_formatter_warns_when_agreement_metrics_are_low_without_conflict_records():
    report_dict = {
        "overall_confidence": "中等",
        "mdt_consensus": "神外与放疗路径需仲裁。",
        "patient_summary": {
            "patient_demographics": "57岁男性",
            "primary_diagnosis": "胃癌脑转移",
            "kps_score": 60,
        },
        "imaging_assessment": {},
        "claim_citations": [],
    }

    markdown = generate_markdown_report(
        report_dict=report_dict,
        thread_id="test_thread_low_agreement",
        gate_3_passed=True,
        safety_audit={},
        sa_outputs=[],
        conflict_records=[],
        kendall_w=0.38,
        pairwise_kappa=0.03,
    )

    assert "一致性统计偏低" in markdown
    assert "一致性良好" not in markdown


def test_formatter_does_not_render_static_unrelated_safety_rule_examples():
    report_dict = {
        "overall_confidence": "中等",
        "mdt_consensus": "胃癌脑转移。",
        "patient_summary": {
            "patient_demographics": "57岁男性",
            "primary_diagnosis": "胃癌脑转移",
            "kps_score": 60,
        },
        "imaging_assessment": {},
        "claim_citations": [],
    }

    markdown = generate_markdown_report(
        report_dict=report_dict,
        thread_id="test_thread_safety_static",
        gate_3_passed=True,
        safety_audit={"critical_violations": []},
        sa_outputs=[],
        conflict_records=[],
    )

    assert "肺癌 KRAS" not in markdown
    assert "EGFR 一代耐药" not in markdown
    assert "实际运行摘要" in markdown


def test_formatter_renders_only_latest_specialist_revision():
    report_dict = {
        "overall_confidence": "中等",
        "mdt_consensus": "综合评估。",
        "patient_summary": {
            "patient_demographics": "61岁男性",
            "primary_diagnosis": "结直肠癌脑转移",
            "kps_score": None,
        },
        "imaging_assessment": {},
        "claim_citations": [],
    }
    sa_outputs = [
        {
            "agent": "primary-oncology-specialist",
            "output": {
                "raw_text": "",
                "_note": "structured extraction failed",
                "_loop_diagnostics": {"duplicate_tool_call_count": 3},
            },
        },
        {
            "agent": "primary-oncology-specialist",
            "output": {
                "systemic_control_status": "unknown",
                "treatment_line_certainty": "unknown",
                "cns_penetrance_level": "none",
                "recommended_systemic_drug": None,
                "treatment_line_summary": "当前方案 CNS 穿透证据缺口。",
                "kdp_votes": [
                    {
                        "kdp_id": "systemic_therapy_class",
                        "chosen_option": "Avoid_anti-EGFR_mAbs_for_KRAS_G12V_mCRC",
                    }
                ],
            },
        },
    ]

    markdown = generate_markdown_report(
        report_dict=report_dict,
        thread_id="test_thread_latest_revision",
        gate_3_passed=True,
        safety_audit={},
        sa_outputs=sa_outputs,
        conflict_records=[],
    )

    assert markdown.count("原发肿瘤专科") == 1
    assert "第2次/修订输出" not in markdown
    assert "structured extraction failed" not in markdown
    assert "当前方案 CNS 穿透证据缺口" in markdown


def test_formatter_hides_raw_reasoning_and_python_repr_in_module2():
    report_dict = {
        "overall_confidence": "中等",
        "mdt_consensus": "综合评估。",
        "patient_summary": {
            "patient_demographics": "61岁男性",
            "primary_diagnosis": "结直肠癌脑转移",
            "kps_score": None,
        },
        "imaging_assessment": {},
        "claim_citations": [],
    }
    sa_outputs = [
        {
            "agent": "radiation-oncology-specialist",
            "output": {
                "radiation_modality": "HA-WBRT",
                "dose_fractionation": "20-30 Gy / 5-10 fractions",
                "radionecrosis_risk_score": 0.55,
                "reasoning": "Step1: patient geometry. Step2: modality selection.",
                "kdp_votes": [],
            },
        },
        {
            "agent": "neurosurgery-specialist",
            "output": {
                "surgical_goal": "decompression",
                "surgical_urgency": "elective",
                "anesthesia_risk_asa": 3,
                "bleeding_risk_concern": False,
                "medication_holding": [
                    "ivonescimab: holding_days_before=unknown",
                    "capecitabine: holding_days_before=unknown",
                    "regorafenib: holding_days_before=unknown (no local periop DB hit); restart_days_after=unknown (no local periop DB hit)",
                ],
                "surgical_rationale": [
                    {
                        "claim": "优势症状病灶可考虑减压。",
                        "citation": "Patient MRI observation",
                    }
                ],
                "kdp_votes": [],
            },
        },
        {
            "agent": "imaging-specialist",
            "output": {
                "lesion_count": None,
                "max_diameter_cm": 2.2,
                "mass_effect_level": "moderate",
                "location_details": "头部MRI：多发强化灶，伴周围重度水肿及中线结构右移。",
                "reasoning": "Step1: raw imaging scratchpad.",
                "kdp_votes": [],
            },
        },
        {
            "agent": "primary-oncology-specialist",
            "output": {
                "systemic_control_status": "unknown",
                "treatment_line_certainty": "unknown",
                "cns_penetrance_level": "none",
                "recommended_systemic_drug": None,
                "reasoning": "Revision focus (evidence carriage only): preserve prior systemic stance.",
                "kdp_votes": [],
            },
        },
    ]

    markdown = generate_markdown_report(
        report_dict=report_dict,
        thread_id="test_thread_no_raw_reasoning",
        gate_3_passed=True,
        safety_audit={},
        sa_outputs=sa_outputs,
        conflict_records=[],
    )

    assert "Step1" not in markdown
    assert "Revision focus" not in markdown
    assert "{'claim':" not in markdown
    assert "['ivonescimab" not in markdown
    assert "优势症状病灶可考虑减压" in markdown
    assert "ivonescimab: holding_days_before=unknown" in markdown
    assert "regorafenib: 停复药窗口未获本地围术期证据" in markdown
    assert "头部MRI：多发强化灶" in markdown

if __name__ == "__main__":
    test_generate_markdown_report()
