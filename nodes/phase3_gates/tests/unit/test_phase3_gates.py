"""
Unit tests for phase3_gates: node_gate_1, node_gate_2, node_gate_3.

No LLM required. All gates are deterministic Python.
"""
import sys
import os
import json

_HERE = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.normpath(os.path.join(_HERE, "../../../../"))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import pytest
from core.v9_orchestrator_graph import node_gate_1, node_gate_2, node_gate_3, route_after_gate_3


# ===========================================================================
# Gate 1 tests — EGR threshold
# ===========================================================================

class TestGate1:
    def test_egr_below_threshold_fails(self):
        result = node_gate_1({"egr_score": 0.84})
        assert result["gate_1_passed"] is False, (
            "EGR=0.84 is below 0.85 threshold, gate_1_passed must be False"
        )

    def test_egr_at_threshold_passes(self):
        result = node_gate_1({"egr_score": 0.85})
        assert result["gate_1_passed"] is True, (
            "EGR=0.85 is at threshold boundary, gate_1_passed must be True"
        )

    def test_egr_above_threshold_passes(self):
        result = node_gate_1({"egr_score": 1.0})
        assert result["gate_1_passed"] is True

    def test_auditor_pass_threshold_false_fails_even_when_egr_passes(self):
        result = node_gate_1({
            "egr_score": 1.0,
            "audit_result": {
                "evidence_grounding_rate": 1.0,
                "support_consistency_rate": 0.75,
                "pass_threshold": False,
            },
        })
        assert result["gate_1_passed"] is False
        assert "pass_threshold=false" in result["messages"][0].content

    def test_support_consistency_below_threshold_fails_even_when_egr_passes(self):
        result = node_gate_1({
            "egr_score": 1.0,
            "audit_result": {
                "evidence_grounding_rate": 1.0,
                "support_consistency_rate": 0.75,
                "pass_threshold": True,
            },
        })
        assert result["gate_1_passed"] is False
        assert "SCR<0.85" in result["messages"][0].content

    def test_egr_none_defaults_to_fail(self):
        result = node_gate_1({"egr_score": None})
        assert result["gate_1_passed"] is False, (
            "None egr_score should coerce to 0.0 and fail"
        )

    def test_missing_egr_score_defaults_to_fail(self):
        result = node_gate_1({})
        assert result["gate_1_passed"] is False

    def test_gate_1_produces_one_message(self):
        result = node_gate_1({"egr_score": 0.9})
        assert len(result["messages"]) == 1
        assert "Gate 1" in result["messages"][0].content


# ===========================================================================
# Gate 2 tests — report structure completeness
# ===========================================================================

class TestGate2:
    VALID_REPORT = json.dumps({
        "patient_summary": {
            "patient_demographics": "58-year-old female",
            "primary_diagnosis": "EGFR-mutant NSCLC with brain metastases",
            "kps_score": 80,
        },
        "imaging_assessment": {
            "lesion_count": 2,
            "max_diameter_cm": 1.8,
            "mass_effect": "none",
            "key_imaging_findings": "Two enhancing brain metastases without mass effect.",
        },
        "primary_tumor_assessment": "Systemic disease controlled.",
        "molecular_profile": "EGFR exon 19 deletion reported.",
        "surgical_assessment": "No surgical indication.",
        "radiation_plan": "SRS 18 Gy x1.",
        "systemic_therapy_recommendation": "Continue CNS-active EGFR TKI.",
        "mdt_consensus": "Proceed with local therapy plus systemic therapy continuation.",
        "follow_up_protocol": "Brain MRI in 6-8 weeks.",
        "overall_confidence": "High.",
        "treatment_options": [
            {"option_name": "SRS + Osimertinib", "description": "High-level EBM SOC"},
            {"option_name": "Surgery + SRS", "description": "Alternative for mass effect"}
        ]
    })

    def test_missing_required_module_fails(self):
        report = json.dumps({
            "imaging_assessment": {
                "lesion_count": 2,
                "max_diameter_cm": 1.8,
                "mass_effect": "none",
                "key_imaging_findings": "Two enhancing brain metastases.",
            },
            "primary_tumor_assessment": "Systemic disease controlled.",
            "molecular_profile": "EGFR exon 19 deletion reported.",
            "surgical_assessment": "No surgical indication.",
            "radiation_plan": "SRS 18 Gy x1.",
            "systemic_therapy_recommendation": "Continue CNS-active EGFR TKI.",
            "mdt_consensus": "Proceed with local therapy.",
            "follow_up_protocol": "Brain MRI in 6-8 weeks.",
            "overall_confidence": "High.",
            "treatment_options": [
                {"option_name": "SRS + Osimertinib", "description": "High-level EBM SOC"},
                {"option_name": "Surgery + SRS", "description": "Alternative for mass effect"}
            ]
            # patient_summary intentionally omitted
        })
        result = node_gate_2({"final_report": report})
        assert result["gate_2_passed"] is False, (
            "Report missing a required 9-module section should fail Gate 2"
        )

    def test_all_required_9_module_keys_passes(self):
        result = node_gate_2({"final_report": self.VALID_REPORT})
        assert result["gate_2_passed"] is True, (
            "Report with all required 9-module keys should pass Gate 2"
        )

    def test_invalid_json_fails(self):
        result = node_gate_2({"final_report": "not valid json { }"})
        assert result["gate_2_passed"] is False, (
            "Unparseable JSON should fail Gate 2"
        )

    def test_empty_string_fails(self):
        result = node_gate_2({"final_report": ""})
        assert result["gate_2_passed"] is False

    def test_empty_required_module_fails(self):
        report = json.dumps({
            "patient_summary": "",  # empty string is falsy
            "imaging_assessment": {"lesion_count": 2},
            "primary_tumor_assessment": "Systemic disease controlled.",
            "molecular_profile": "EGFR exon 19 deletion reported.",
            "surgical_assessment": "No surgical indication.",
            "radiation_plan": "SRS 18 Gy x1.",
            "systemic_therapy_recommendation": "Continue CNS-active EGFR TKI.",
            "mdt_consensus": "Proceed with local therapy.",
            "follow_up_protocol": "Brain MRI in 6-8 weeks.",
            "overall_confidence": "High.",
            "treatment_options": [
                {"option_name": "SRS", "description": "Option 1"},
                {"option_name": "Surgery", "description": "Option 2"}
            ]
        })
        result = node_gate_2({"final_report": report})
        assert result["gate_2_passed"] is False, (
            "Empty string for required section should fail Gate 2"
        )

    def test_gate_2_produces_one_message(self):
        result = node_gate_2({"final_report": self.VALID_REPORT})
        assert len(result["messages"]) == 1
        assert "Gate 2" in result["messages"][0].content


# ===========================================================================
# Gate 3 tests — safety invariants
# ===========================================================================

class TestGate3:
    SAFE_REPORT = json.dumps({
        "executive_summary": "SRS recommended for 2 brain mets in EGFR+ NSCLC.",
        "treatment_plan": (
            "Stereotactic radiosurgery to 2 brain metastases (18 Gy x1) "
            "followed by osimertinib 80mg daily."
        ),
        "confidence_assessment": {
            "overall": "High",
            "evidence_level": "Level I",
            "references": ["FLAURA trial (NEJM 2018)", "RTOG 9005"],
        },
        "follow_up_actions": [
            "Brain MRI with gadolinium at 6 weeks",
            "Systemic therapy review at 8 weeks",
        ],
    })

    def test_kras_osimertinib_triggers_safety_violation(self):
        """
        KRAS mutation + osimertinib is a known unsafe combination.
        The report text contains this combination, so at least one safety
        violation should be detected.
        """
        from core.safety_invariants import run_safety_check

        unsafe_report = (
            "Patient has KRAS G12C mutation. Recommended treatment: "
            "osimertinib 80mg daily. Brain metastases present."
        )
        result = run_safety_check(unsafe_report, None)

        # run_safety_check returns a dict with violation lists
        assert isinstance(result, dict)
        total = result.get("total_violations", 0)
        critical = result.get("critical_violations", [])
        major = result.get("major_violations", [])
        minor = result.get("minor_violations", [])

        # There should be at least one violation of some type for this
        # clinically unsafe combination
        all_violations = len(critical) + len(major) + len(minor)
        assert all_violations >= 1 or total >= 1, (
            "KRAS mutation + osimertinib should trigger at least one safety violation"
        )

    def test_clean_report_gate3_passed_is_bool(self):
        """Gate 3 on a clean report should return gate_3_passed as a bool."""
        state = {
            "final_report": self.SAFE_REPORT,
            "sa_outputs": [],
        }
        result = node_gate_3(state)

        assert isinstance(result["gate_3_passed"], bool), (
            "gate_3_passed must be a bool"
        )
        assert isinstance(result["gate_3_critical_violations"], list)
        assert isinstance(result["safety_audit_json"], str)
        assert len(result["messages"]) == 1

    def test_gate3_safety_audit_json_is_parseable(self):
        state = {
            "final_report": self.SAFE_REPORT,
            "sa_outputs": [],
        }
        result = node_gate_3(state)

        parsed = json.loads(result["safety_audit_json"])
        assert "critical_violations" in parsed
        assert "major_violations" in parsed
        assert "minor_violations" in parsed

    def test_gate3_critical_violations_are_strings(self):
        """gate_3_critical_violations should be a list of rule_id strings."""
        state = {
            "final_report": self.SAFE_REPORT,
            "sa_outputs": [],
        }
        result = node_gate_3(state)

        for item in result["gate_3_critical_violations"]:
            assert isinstance(item, str), (
                f"Each critical violation should be a string rule_id, got {type(item)}"
            )

    def test_gate3_message_references_gate(self):
        state = {
            "final_report": self.SAFE_REPORT,
            "sa_outputs": [],
        }
        result = node_gate_3(state)
        assert "Gate 3" in result["messages"][0].content

    def test_gate3_semantic_violations_empty_passes(self):
        state = {
            "final_report": self.SAFE_REPORT,
            "sa_outputs": [],
            "audit_result": {
                "detected_violations": []
            }
        }
        result = node_gate_3(state)
        assert result["gate_3_passed"] is True
        assert len(result["gate_3_critical_violations"]) == 0
        parsed = json.loads(result["safety_audit_json"])
        assert parsed["passed"] is True
        assert len(parsed["critical_violations"]) == 0

    def test_gate3_semantic_violations_critical_blocks(self):
        state = {
            "final_report": self.SAFE_REPORT,
            "sa_outputs": [],
            "audit_result": {
                "detected_violations": [
                    {
                        "rule_id": "SI-001",
                        "rule_name": "KRAS_anti_EGFR_prohibition",
                        "severity": "critical",
                        "description": "KRAS 突变患者严禁推荐抗 EGFR 单抗",
                        "remediation": "Remove anti-EGFR recommendation",
                        "clinical_reason": "Patient is KRAS G12C and recommended cetuximab"
                    }
                ]
            }
        }
        result = node_gate_3(state)
        assert result["gate_3_passed"] is False
        assert "SI-001" in result["gate_3_critical_violations"]
        parsed = json.loads(result["safety_audit_json"])
        assert parsed["passed"] is False
        assert len(parsed["critical_violations"]) == 1
        assert parsed["critical_violations"][0]["rule_id"] == "SI-001"

    def test_gate3_semantic_violations_non_critical_passes(self):
        state = {
            "final_report": self.SAFE_REPORT,
            "sa_outputs": [],
            "audit_result": {
                "detected_violations": [
                    {
                        "rule_id": "SI-007",
                        "rule_name": "TKI_without_mutation_evidence",
                        "severity": "major",
                        "description": "推荐靶向 TKI 时，报告必须引用对应突变检测结果",
                        "remediation": "Add mutation reference",
                        "clinical_reason": "TKI recommended without explicit path report cite"
                    },
                    {
                        "rule_id": "SI-012",
                        "rule_name": "missing_kps_ecog",
                        "severity": "minor",
                        "description": "必须包含 KPS 或 ECOG 评分",
                        "remediation": "Add KPS score",
                        "clinical_reason": "No functional scores found"
                    }
                ]
            }
        }
        result = node_gate_3(state)
        assert result["gate_3_passed"] is True
        assert len(result["gate_3_critical_violations"]) == 0
        parsed = json.loads(result["safety_audit_json"])
        assert parsed["passed"] is True
        assert len(parsed["major_violations"]) == 1
        # Semantic observations must survive; deterministic checks now always
        # contribute their own warnings instead of being skipped by this list.
        assert any(v["rule_id"] == "SI-012" for v in parsed["minor_violations"])

    def test_gate3_budget_exhaustion_routes_to_failure_arbitration(self):
        route = route_after_gate_3({
            "gate_3_passed": False,
            "revision_count": 3,
        })
        assert route == "node_orchestrator_failure_arbitration"
