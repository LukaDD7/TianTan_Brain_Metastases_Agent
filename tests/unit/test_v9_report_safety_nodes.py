import json

import pytest

from core.clinical_output_admission import valid_clinical_output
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


def test_stage_2_never_admits_rejected_stage_1_clinical_payload():
    from core.v9_orchestrator_graph import dispatch_stage_2
    sends = dispatch_stage_2({
        "patient_input": "leakage-controlled synthetic input",
        "stage_2_agents": ["radiation-oncology-specialist", "neurosurgery-specialist"],
        "sa_outputs": [{
            "agent": "primary-oncology-specialist", "status": "degraded",
            "extraction_method": "tool_calls", "error_type": "SystemicContractValidationError",
            "output": {"recommended_systemic_drug": "REJECTED_CLINICAL_SENTINEL"},
        }, {
            "agent": "imaging-specialist", "status": "success",
            "extraction_method": "structured_response", "output_id": "test/source/0", "source_revision": 0,
            "output": {"lesion_count": 2, "location_details": "VALID_STRUCTURED_SENTINEL"},
        }],
    })
    assert len(sends) == 2
    for send in sends:
        assert send.arg["patient_input"] == "leakage-controlled synthetic input"
        text = send.arg["clinical_context"]
        assert "REJECTED_CLINICAL_SENTINEL" not in text
        assert "recommended_systemic_drug" not in text
        assert "VALID_STRUCTURED_SENTINEL" in text
        assert "Stage 1 execution unavailable from [primary-oncology-specialist]" in text
        assert "SystemicContractValidationError" in text


def test_stage_2_marks_accepted_but_empty_structured_output_unavailable():
    from core.v9_orchestrator_graph import dispatch_stage_2
    sends = dispatch_stage_2({
        "patient_input": "leakage-controlled synthetic input",
        "stage_2_agents": ["radiation-oncology-specialist"],
        "sa_outputs": [{
            "agent": "imaging-specialist", "status": "success",
            "extraction_method": "structured_response", "output_id": "test/source/0", "source_revision": 0, "output": {},
        }],
    })
    assert sends[0].arg["patient_input"] == "leakage-controlled synthetic input"
    text = sends[0].arg["clinical_context"]
    assert "Stage 1 execution unavailable from [imaging-specialist]" in text
    assert "empty_structured_output" in text
    assert "Diagnostic Assessment from [imaging-specialist]" not in text


def test_stage_2_uses_compact_recoverable_upstream_model_view():
    from core.v9_orchestrator_graph import dispatch_stage_2
    output = {
        "lesion_count": 2,
        "imaging_citations": [{
            "claim": "Keep upstream clinical claim", "evidence_handle": "E-upstream",
            "source_core_summary": "s" * 5000, "tool_args_json": "{\"large\":true}",
        }],
    }
    sends = dispatch_stage_2({
        "patient_input": "raw patient facts",
        "stage_2_agents": ["radiation-oncology-specialist"],
        "run_contract_context": {"pharmacy_review_v1": True},
        "sa_outputs": [{
            "agent": "imaging-specialist", "status": "success", "output": output,
            "extraction_method": "structured_response", "output_id": "test/source/0",
            "source_revision": 0,
        }],
    })
    assert sends[0].arg["patient_input"] == "raw patient facts"
    context = sends[0].arg["clinical_context"]
    assert "Keep upstream clinical claim" in context
    assert "E-upstream" in context
    assert "source_core_summary_projection" in context
    assert "tool_args_json" not in context
    assert "previews, not complete passages" in context
    assert len(output["imaging_citations"][0]["source_core_summary"]) == 5000


def test_rejected_clinical_payload_never_reaches_downstream_review_or_safety():
    from core.revision_context import revision_source_context
    from core.v9_orchestrator_graph import _reconcile_systemic_source, node_gate_3
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import source_context
    rejected = {
        "agent": "primary-oncology-specialist", "status": "degraded",
        "extraction_method": "tool_calls", "error_type": "SystemicContractValidationError",
        "output": {
            "systemic_assessment": {"systemic_options": [{"title": "REJECTED_CLINICAL_SENTINEL"}]},
            "oncology_citations": [{"claim": "REJECTED_CLINICAL_SENTINEL"}],
        },
    }
    assert not valid_clinical_output(rejected)
    assert "REJECTED_CLINICAL_SENTINEL" not in json.dumps(source_context([rejected]))
    assert "REJECTED_CLINICAL_SENTINEL" not in revision_source_context([rejected], "imaging-specialist")
    report = {"systemic_assessment": rejected["output"]["systemic_assessment"],
              "cns_exposure_assessment": {}, "treatment_options": []}
    warnings = _reconcile_systemic_source(report, [rejected])
    assert report["systemic_assessment"] is None
    assert report["cns_exposure_assessment"] is None
    assert "REJECTED_CLINICAL_SENTINEL" not in json.dumps(report)
    assert any("No valid primary-oncology" in warning for warning in warnings)


def test_pharmacy_rejects_empty_payload_even_when_status_is_success():
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import (
        current_review, validate_review,
    )
    record = {
        "agent": "oncology-pharmacy-specialist", "status": "success",
        "extraction_method": "structured_response", "output": {},
    }
    assert current_review([record], "") is None
    result = validate_review("", [record], [], {})
    assert result["status"] == "issues"
    assert result["findings"][0]["kind"] == "execution"


def test_pharmacy_review_prompt_never_contains_rejected_source_payload():
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import source_context
    rejected = {
        "agent": "primary-oncology-specialist", "status": "degraded",
        "extraction_method": "tool_calls", "output": {"recommended_systemic_drug": "REJECTED_CLINICAL_SENTINEL"},
    }
    valid = {
        "agent": "imaging-specialist", "status": "success",
        "output_id": "test/imaging/0", "source_revision": 0,
        "extraction_method": "structured_response", "output": {"location_details": "VALID_STRUCTURED_SENTINEL"},
    }
    prompt_payload = source_context([rejected, valid], "synthetic")
    assert "REJECTED_CLINICAL_SENTINEL" not in json.dumps(prompt_payload)
    assert "VALID_STRUCTURED_SENTINEL" in json.dumps(prompt_payload)


def test_gate_3_ignores_rejected_clinical_payload(monkeypatch):
    from core.v9_orchestrator_graph import node_gate_3
    seen = {}
    def capture(report, outputs):
        seen.update(outputs)
        return {"passed": True, "critical_violations": [], "major_violations": [], "minor_violations": []}
    monkeypatch.setattr("core.safety_invariants.run_safety_check", capture)
    node_gate_3({
        "final_report": "{}", "sa_outputs": [{
            "agent": "primary-oncology-specialist", "status": "degraded",
            "extraction_method": "tool_calls", "output": {"systemic_assessment": "REJECTED_CLINICAL_SENTINEL"},
        }], "audit_result": {},
    })
    assert seen == {}


def test_final_synthesis_excludes_rejected_payload_and_empty_output_after_arbitration():
    from core.v9_orchestrator_graph import (
        _extract_citations_from_sa_outputs, _synthesis_clinical_outputs,
        _valid_clinical_output,
    )
    rejected = {
        "agent": "primary-oncology-specialist", "status": "degraded",
        "extraction_method": "tool_calls", "error_type": "SystemicContractValidationError",
        "output": {
            "recommended_systemic_drug": "REJECTED_CLINICAL_SENTINEL",
            "oncology_citations": [{
                "claim": "REJECTED_CLINICAL_SENTINEL", "citation": "REJECTED_CITATION",
                "evidence_level": "Level 1",
            }],
        },
    }
    empty = {
        "agent": "molecular-pathology-specialist", "status": "success",
        "output_id": "test/molecular/0", "source_revision": 0,
        "extraction_method": "structured_response", "output": {},
    }
    valid = {
        "agent": "imaging-specialist", "status": "success",
        "output_id": "test/imaging/0", "source_revision": 0,
        "extraction_method": "structured_response",
        "output": {"location_details": "VALID_STRUCTURED_SENTINEL"},
    }
    projected = _synthesis_clinical_outputs([rejected, empty, valid])
    text = json.dumps(projected)
    assert "REJECTED_CLINICAL_SENTINEL" not in text
    assert "REJECTED_CITATION" not in text
    assert "VALID_STRUCTURED_SENTINEL" in text
    assert projected[0]["execution_unavailable"] is True
    assert projected[1]["error_type"] == "empty_structured_output"
    assert "output" not in projected[0] and "output" not in projected[1]
    clinical = [row for row in (rejected, empty, valid) if _valid_clinical_output(row)]
    assert clinical == [valid]
    assert _extract_citations_from_sa_outputs(clinical) == []


def test_provenance_less_dictionary_cannot_supply_clinical_content_or_publish():
    from core.clinical_output_admission import clinical_output_unavailability
    from core.run_artifacts import terminal_execution_reasons
    from core.v9_orchestrator_graph import _synthesis_clinical_outputs
    row = {
        "agent": "imaging-specialist", "status": "success",
        "extraction_method": "structured_response",
        "output": {"location_details": "MISSING_METADATA_SENTINEL"},
    }
    assert not valid_clinical_output(row)
    assert clinical_output_unavailability(row)["error_type"] == \
        "missing_structured_execution_provenance"
    projected = _synthesis_clinical_outputs([row])
    assert "MISSING_METADATA_SENTINEL" not in json.dumps(projected)
    assert "output" not in projected[0]
    assert projected[0]["execution_unavailable"] is True

    # Even otherwise complete report receipts cannot make an unprovenanced
    # source an admissible current clinical generation.
    import hashlib
    final_report = json.dumps({"patient_summary": "synthetic nonclinical fixture"})
    digest = hashlib.sha256(final_report.encode()).hexdigest()
    state = {
        "final_report": final_report, "sa_outputs": [row], "sa_revision_tasks": {},
        "gate_1_passed": True, "gate_2_passed": True, "gate_3_passed": True,
        "run_contract_context": {"evidence_handoff_version": "1.0.0"},
        "audit_result": {
            "audit_execution_status": "complete", "audited_report_sha256": digest,
            "submitted_revision_review": {"status": "not_required"},
        },
        "report_execution_receipt": {
            "status": "complete", "source_output_identities": [{
                "owner": "imaging-specialist", "output_id": None, "source_revision": None,
            }],
        },
    }
    assert "missing_clinical_execution_provenance" in terminal_execution_reasons(state)



def test_empty_structured_output_is_a_targeted_completion_failure_not_a_pass():
    out = node_sa_completion_gate({
        "stage_1_agents": ["imaging-specialist"], "stage_2_agents": [],
        "sa_outputs": [{
            "agent": "imaging-specialist", "status": "success",
            "extraction_method": "structured_response",
            "output_id": "test/imaging/0", "source_revision": 0, "output": {},
        }],
        "messages": [],
    })
    assert out["sa_completion_passed"] is False
    assert "empty structured SA payload" in out["sa_completion_errors"][0]
    assert out["sa_revision_requests"][0]["agent"] == "imaging-specialist"


def test_sa_completion_gate_blocks_failed_required_sa():
    state = {
        "stage_1_agents": ["imaging-specialist"],
        "stage_2_agents": ["radiation-oncology-specialist"],
        "sa_outputs": [
            {
                "agent": "imaging-specialist",
                "status": "success",
                "extraction_method": "structured_response",
                "output_id": "test/imaging/0", "source_revision": 0,
                "output": {"lesion_count": 2},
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
        "  Value error, Last-recorded administration requires end_date_is_confirmed_permanent_stop=false"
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
    assert "end_date_is_confirmed_permanent_stop=false" in reason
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


@pytest.mark.parametrize("pass_threshold", [False, True])
def test_audit_quality_metrics_keeps_detected_violations_as_veto(pass_threshold):
    metrics = _audit_quality_metrics({
        "evidence_grounding_rate": 1.0,
        "support_consistency_rate": 1.0,
        "pass_threshold": pass_threshold,
        "detected_violations": [{"rule_id": "SI-001"}],
        "audit_findings": [{"support_consistency": True}],
    })

    assert metrics["has_detected_violations"] is True
    assert metrics["auditor_passed"] is False
    assert metrics["passed"] is False


def test_legacy_tool_output_is_incomplete_audit_not_zero_evidence(monkeypatch):
    from langchain_core.messages import AIMessage
    from core.v9_orchestrator_graph import node_evidence_audit, node_gate_1

    class ToolReadingAgent:
        def stream(self, *args, **kwargs):
            yield {"messages": [AIMessage(content="  1701\tSTRUCTURED CITATIONS TO VERIFY")]}

    monkeypatch.setattr("core.v9_orchestrator_graph._DEEPAGENTS_AVAILABLE", True)
    monkeypatch.setattr("core.v9_orchestrator_graph.create_deep_agent",
                        lambda **kwargs: ToolReadingAgent())
    monkeypatch.setattr("core.v9_orchestrator_graph.get_sa_config",
                        lambda *args, **kwargs: {"system_prompt": "audit"})
    state = {
        "run_contract_context": {}, "patient_input": "synthetic",
        "final_report": json.dumps({"claim_citations": []}),
        "sa_outputs": [], "sa_revision_tasks": {}, "messages": [],
    }

    audited = node_evidence_audit(state)

    assert audited["audit_result"]["audit_execution_status"] == "incomplete"
    assert audited["audit_result"]["audit_execution_error"]["reason"] == (
        "legacy_auditor_did_not_return_structured_audit")
    assert audited["egr_score"] is None
    gated = node_gate_1({**state, **audited})
    assert gated["gate_1_metrics"]["egr"] is None
    assert "0.000" not in gated["messages"][0].content

    from core.run_artifacts import terminal_execution_reasons
    from core.v9_orchestrator_graph import route_after_gate_1
    for revision_count in (0, 3):
        assert route_after_gate_1({
            **state, **audited, **gated, "revision_count": revision_count,
        }) == "node_orchestrator_failure_arbitration"
    assert "current_report_audit_incomplete" in terminal_execution_reasons({
        **state, **audited, **gated, "gate_3_passed": True,
    })


@pytest.mark.parametrize("execution_status", ["failed", "error", "partial"])
def test_legacy_explicit_audit_execution_failure_cannot_pass_with_perfect_scores(
        monkeypatch, execution_status):
    from langchain_core.messages import AIMessage
    from core.run_artifacts import terminal_execution_reasons
    from core.v9_orchestrator_graph import (
        node_evidence_audit, node_gate_1, route_after_gate_1)

    payload = {
        "audit_execution_status": execution_status,
        "evidence_grounding_rate": 1.0,
        "support_consistency_rate": 1.0,
        "pass_threshold": True,
        "audit_findings": [{
            "support_consistency": True, "physical_traceability": True,
        }],
    }

    class DirectModel:
        def invoke(self, messages):
            return AIMessage(content=json.dumps(payload))

    monkeypatch.setattr("core.v9_orchestrator_graph._DEEPAGENTS_AVAILABLE", False)
    monkeypatch.setattr("core.v9_orchestrator_graph.get_sa_config", lambda *args, **kwargs: {
        "model": DirectModel(), "system_prompt": "audit",
    })
    monkeypatch.setattr("core.safety_invariants.run_safety_check", lambda *args: {
        "passed": True, "critical_violations": [], "major_violations": [],
        "minor_violations": [], "summary": "rules passed",
    })
    state = {
        "run_contract_context": {}, "patient_input": "synthetic",
        "final_report": json.dumps({"claim_citations": []}),
        "sa_outputs": [], "sa_revision_tasks": {}, "messages": [],
    }

    audited = node_evidence_audit(state)
    assert audited["audit_result"]["audit_execution_status"] == execution_status
    assert audited["audit_passed"] is False
    gated = node_gate_1({**state, **audited})
    assert gated["gate_1_passed"] is False
    assert gated["gate_1_metrics"]["audit_execution_passed"] is False
    for revision_count in (0, 3):
        assert route_after_gate_1({
            **state, **audited, **gated, "revision_count": revision_count,
        }) == "node_orchestrator_failure_arbitration"
    assert "current_report_audit_incomplete" in terminal_execution_reasons({
        **state, **audited, **gated, "gate_3_passed": True,
    })


@pytest.mark.parametrize("violation_shape", ["object", "json_string"])
def test_malformed_detected_violations_fail_closed_from_direct_json_to_metadata(
        monkeypatch, violation_shape):
    from langchain_core.messages import AIMessage
    from core.v9_orchestrator_graph import node_evidence_audit, node_gate_1, node_gate_3
    violation = {
        "rule_id": "SI-CRITICAL", "severity": "critical",
        "description": "Unsafe recommendation", "remediation": "Remove it",
    }
    detected = violation if violation_shape == "object" else json.dumps([violation])
    payload = {
        "evidence_grounding_rate": 1.0,
        "support_consistency_rate": 1.0,
        "pass_threshold": True,
        "detected_violations": detected,
        "audit_findings": [{"support_consistency": True, "physical_traceability": True}],
    }

    class DirectModel:
        def invoke(self, messages):
            return AIMessage(content=json.dumps(payload))

    monkeypatch.setattr("core.v9_orchestrator_graph._DEEPAGENTS_AVAILABLE", False)
    monkeypatch.setattr("core.v9_orchestrator_graph.get_sa_config", lambda *args, **kwargs: {
        "model": DirectModel(), "system_prompt": "audit",
    })
    monkeypatch.setattr("core.safety_invariants.run_safety_check", lambda *args: {
        "passed": True, "critical_violations": [], "major_violations": [],
        "minor_violations": [], "summary": "rules passed",
    })
    state = {
        "run_contract_context": {}, "patient_input": "synthetic",
        "final_report": json.dumps({"claim_citations": []}),
        "sa_outputs": [], "sa_revision_tasks": {}, "messages": [],
    }

    audited = node_evidence_audit(state)
    assert audited["audit_passed"] is False
    assert audited["audit_result"]["audit_execution_status"] == "incomplete"
    assert audited["audit_result"]["audit_execution_error"]["reason"] == (
        "invalid_detected_violations_shape")

    first = node_gate_1({**state, **audited})
    third = node_gate_3({**state, **audited})
    assert first["gate_1_passed"] is False
    assert first["gate_1_metrics"]["detected_violations_shape_valid"] is False
    assert third["gate_3_passed"] is False
    assert "AUDIT_CONTRACT_DETECTED_VIOLATIONS_SHAPE" in third["gate_3_critical_violations"]

    metadata = _build_report_metadata({
        **state, **audited,
        "gate_1_passed": first["gate_1_passed"], "gate_2_passed": True,
        "gate_3_passed": third["gate_3_passed"],
        "inline_citation_audit_passed": True,
    })
    assert metadata["completion_status"] == "research_report_saved_with_unresolved_gates"
    assert metadata["research_use_only"] is True


@pytest.mark.parametrize("detected,shape_valid", [
    ({}, False), ([{"rule_id": "SI-001", "severity": "critical"}], True),
])
def test_python_metrics_cannot_override_detected_violations(detected, shape_valid):
    metrics = _audit_quality_metrics({
        "detected_violations": detected,
        "_python_metrics": {
            "egr": 1.0, "support_consistency_rate": 1.0,
            "egr_passed": True, "support_passed": True,
            "auditor_passed": True, "passed": True,
        },
    })
    assert metrics["detected_violations_shape_valid"] is shape_valid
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
                "output_id": "test/molecular/0", "source_revision": 0,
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
                "output_id": "test/molecular/0", "source_revision": 0,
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
                "claim_id": "rad_wbrt_dose",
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
            "claim_id": "rad_wbrt_dose",
            "source_output_id": "test/radiation/0",
            "source_revision": 0,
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

    assert len(merged) == 1
    assert all(merged[0][key] == value for key, value in source[0].items())
    assert merged[0]["claim_origin"] == "verbatim"
    assert merged[0]["source_claim"] == source[0]["claim"]


def test_merge_report_citations_drops_incompatible_llm_citation_instead_of_grafting_source():
    source = [
        {
            "claim_id": "rad_fsrt_dose",
            "source_output_id": "test/radiation/0",
            "source_revision": 0,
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

    assert len(merged) == 1
    assert all(merged[0][key] == value for key, value in source[0].items())
    assert merged[0]["claim_origin"] == "verbatim"
    assert merged[0]["source_claim"] == source[0]["claim"]
