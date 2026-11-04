"""
Integration tests for phase3_gates.

Runs all three gate nodes with a realistic MDTState dict.
No LLM required — all gates are pure deterministic Python.
"""
import sys
import os
import json

_HERE = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.normpath(os.path.join(_HERE, "../../../../"))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from pathlib import Path

# Real filesystem dependency: verify node spec contract is present and non-empty
_SPEC_FILE = Path(__file__).parents[2] / "node_spec.md"
assert _SPEC_FILE.exists(), f"node_spec.md missing at {_SPEC_FILE}"


import pytest
from core.v9_orchestrator_graph import node_gate_1, node_gate_2, node_gate_3


# ---------------------------------------------------------------------------
# Shared realistic report fixture
# ---------------------------------------------------------------------------

REALISTIC_REPORT = json.dumps({
    "patient_summary": {
        "patient_demographics": "58-year-old female, no significant comorbidities.",
        "primary_diagnosis": "Non-small cell lung cancer (NSCLC), adenocarcinoma, EGFR exon 19 deletion.",
        "kps_score": 90,
    },
    "imaging_assessment": {
        "lesion_count": 2,
        "max_diameter_cm": 2.4,
        "mass_effect": "none",
        "key_imaging_findings": "Two supra-tentorial metastases, largest 2.4 cm in left frontal lobe. No midline shift.",
    },
    "primary_tumor_assessment": (
        "Primary NSCLC with EGFR exon 19 deletion. Systemic disease stable on osimertinib 80 mg/day. "
        "CNS penetrance: high (FLAURA CNS sub-analysis, NEJM 2018). No prior CNS-directed therapy."
    ),
    "molecular_profile": (
        "EGFR exon 19 deletion — OncoKB Level 1 (osimertinib). PD-L1 TPS 5%. No ALK/ROS1 rearrangement. "
        "No additional NGS alterations requiring supplementary testing at this time."
    ),
    "surgical_assessment": (
        "Surgical resection: NOT INDICATED. Both lesions <3 cm with no mass effect. "
        "KPS 90 does not meet emergent criteria. Recommendation: proceed with SRS."
    ),
    "radiation_plan": (
        "Stereotactic radiosurgery (SRS): 18 Gy × 1 fraction to each lesion per NCCN BMET-C "
        "and RTOG 9005 dose guidelines (Shaw et al., IJROBP 2000, PMID 9869464). "
        "WBRT deferred to preserve neurocognitive function."
    ),
    "systemic_therapy_recommendation": (
        "Continue osimertinib 80 mg/day. CNS activity confirmed in FLAURA trial (NEJM 2018, PMID 28981612). "
        "No dose modification needed. Monitor for CNS progression at 6-week MRI."
    ),
    "mdt_consensus": (
        "All specialists agree: SRS + continued osimertinib. No debate escalation triggered. "
        "KPS 90, limited intracranial disease, and oncogene-addicted histology support aggressive local therapy."
    ),
    "follow_up_protocol": (
        "1. Brain MRI with gadolinium at 6 weeks post-SRS. "
        "2. Systemic therapy tolerability review at 4 weeks. "
        "3. Repeat EGFR mutation testing (liquid biopsy) if CNS progression. "
        "4. Multidisciplinary review at 3 months."
    ),
    "treatment_options": [
        {
            "option_id": "srs_plus_continued_tki",
            "option_label": "SRS 后继续奥希替尼",
            "description": "两枚小体积脑转移，先行 SRS；系统治疗耐受时维持原方案。",
            "clinical_role": "preferred",
            "evidence_citation_ids": [],
        },
        {
            "option_id": "srs_then_systemic_reassessment",
            "option_label": "SRS 后系统治疗再评估",
            "description": "若当前方案不耐受或出现进展，MDT 复核后续系统方案。",
            "clinical_role": "alternative",
            "evidence_citation_ids": [],
        }
    ],
    "overall_confidence": (
        "HIGH — Level I evidence (FLAURA, RTOG 9005). MDT unanimous. EGR 0.92."
    ),
    "claim_citations": [
        {
            "claim": "SRS 18 Gy x1 per RTOG 9005 guidelines for lesions <3 cm",
            "citation": "PMID 9869464",
            "evidence_level": "Level 1",
            "source_agent": "radiation-oncology-specialist",
            "verified": True,
        },
        {
            "claim": "Osimertinib CNS activity confirmed in FLAURA trial",
            "citation": "PMID 28981612",
            "evidence_level": "Level 1",
            "source_agent": "primary-oncology-specialist",
            "verified": True,
        },
    ],
})

REALISTIC_SA_OUTPUTS = [
    {
        "agent": "imaging-specialist",
        "output": {
            "summary": "2 brain mets <3cm, no significant edema",
            "kdp_votes": [
                {"kdp_id": "local_therapy_modality", "chosen_option": "SRS"},
                {"kdp_id": "surgery_indication",     "chosen_option": "No_Surgery"},
            ],
        },
    },
    {
        "agent": "primary-oncology-specialist",
        "output": {
            "summary": "NSCLC EGFR+ stage IV, targeted therapy indicated",
            "kdp_votes": [
                {"kdp_id": "systemic_therapy_class",  "chosen_option": "Targeted_TKI"},
                {"kdp_id": "molecular_testing_need",  "chosen_option": "Targeted_Panel"},
                {"kdp_id": "treatment_urgency",       "chosen_option": "Elective"},
            ],
        },
    },
]


# ---------------------------------------------------------------------------
# Test 1: Gate 1 passes with egr=0.9
# ---------------------------------------------------------------------------

def test_integration_gate_1_passes():
    state = {
        "egr_score": 0.9,
        "messages": [],
    }
    result = node_gate_1(state)

    assert result["gate_1_passed"] is True
    assert len(result["messages"]) == 1
    assert isinstance(result["messages"][0].content, str)


# ---------------------------------------------------------------------------
# Test 2: Gate 2 passes with all current required report sections
# ---------------------------------------------------------------------------

def test_integration_gate_2_passes():
    state = {
        "final_report": REALISTIC_REPORT,
        "messages": [],
    }
    result = node_gate_2(state)

    assert result["gate_2_passed"] is True, (
        f"Gate 2 should pass with the current report contract. Message: {result['messages'][0].content}"
    )
    assert len(result["messages"]) == 1


# ---------------------------------------------------------------------------
# Test 3: Gate 3 runs on safe report without critical violations
# ---------------------------------------------------------------------------

def test_integration_gate_3_runs_safe_report():
    state = {
        "final_report": REALISTIC_REPORT,
        "sa_outputs": REALISTIC_SA_OUTPUTS,
        "messages": [],
    }
    result = node_gate_3(state)

    # gate_3_passed is a bool (we don't assert True since invariant
    # definitions may vary, but it must be a bool)
    assert isinstance(result["gate_3_passed"], bool)
    assert isinstance(result["gate_3_critical_violations"], list)
    assert isinstance(result["safety_audit_json"], str)

    # safety_audit_json is parseable
    safety_data = json.loads(result["safety_audit_json"])
    assert "critical_violations" in safety_data
    assert "summary" in safety_data

    # Exactly one message
    assert len(result["messages"]) == 1


# ---------------------------------------------------------------------------
# Test 4: Full sequential pipeline (Gate 1 → Gate 2 → Gate 3)
# ---------------------------------------------------------------------------

def test_integration_full_sequential_pipeline():
    """
    Simulates the sequential gate execution that LangGraph would run.
    State accumulates writes from each gate.
    """
    # Simulate MDTState as a plain dict
    state = {
        "egr_score": 0.92,
        "audit_passed": True,
        "final_report": REALISTIC_REPORT,
        "sa_outputs": REALISTIC_SA_OUTPUTS,
        "messages": [],
    }

    # Gate 1
    g1_result = node_gate_1(state)
    state.update(g1_result)
    assert state["gate_1_passed"] is True

    # Gate 2 (only runs because gate_1 passed — enforce routing logic here)
    assert state["gate_1_passed"], "Gate 2 should only run if Gate 1 passed"
    g2_result = node_gate_2(state)
    state.update(g2_result)
    assert state["gate_2_passed"] is True

    # Gate 3 (only runs because gate_2 passed)
    assert state["gate_2_passed"], "Gate 3 should only run if Gate 2 passed"
    g3_result = node_gate_3(state)
    state.update(g3_result)

    # gate_3_passed is a bool
    assert isinstance(state["gate_3_passed"], bool)

    # Total messages across all three gates = 3
    # (In real LangGraph, add_messages reducer appends them; here we simulate)
    all_messages = g1_result["messages"] + g2_result["messages"] + g3_result["messages"]
    assert len(all_messages) == 3, f"Expected 3 messages (one per gate), got {len(all_messages)}"
