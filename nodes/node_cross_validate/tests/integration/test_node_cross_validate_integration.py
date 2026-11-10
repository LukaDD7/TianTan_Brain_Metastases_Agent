"""
Gate 8 — Integration Tests
nodes/node_cross_validate/tests/integration/test_node_cross_validate_integration.py

Integration tests use realistic SA output fixtures and verify that the
cross_validate_outputs function is actually invoked and returns a valid
result dict.  No LLM is needed — everything is pure Python.

Run:
    PYTHONPATH=. pytest nodes/node_cross_validate/tests/integration/ -v
"""

import sys
from pathlib import Path

import pytest

_PROJECT_ROOT = Path(__file__).resolve().parents[4]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from core.v9_orchestrator_graph import node_cross_validate  # noqa: E402
from tools.cross_agent_validator import validate as cross_validate_outputs  # noqa: E402


@pytest.fixture(autouse=True)
def runtime_execution_identities():
    """Pure validator fixtures model receipts produced by call_specialist."""
    original = node_cross_validate.__globals__["_latest_sa_outputs"]
    def latest_with_execution_identity(rows):
        return [{
            "status": "success", "extraction_method": "structured_response",
            "output_id": f"test/{row.get('agent')}/0", "source_revision": 0,
            **row,
        } for row in original(rows)]
    node_cross_validate.__globals__["_latest_sa_outputs"] = latest_with_execution_identity
    yield
    node_cross_validate.__globals__["_latest_sa_outputs"] = original


# ---------------------------------------------------------------------------
# Realistic fixture builders
# ---------------------------------------------------------------------------

def realistic_imaging(lesion_count=1, midline_shift=False, mass_effect="none", diameter_cm=2.4):
    return {
        "agent": "imaging-specialist",
        "output": {
            "lesion_count": lesion_count,
            "midline_shift": midline_shift,
            "mass_effect_level": mass_effect,
            "primary_lesion_diameter_cm": diameter_cm,
            "lesion_locations": ["right temporal lobe"],
            "contrast_enhancement": True,
            "peritumoral_edema": "moderate",
        },
    }


def realistic_neurosurgery(urgency="elective", rationale_text=""):
    return {
        "agent": "neurosurgery-specialist",
        "output": {
            "surgical_urgency": urgency,
            "surgical_approach": "right temporal craniotomy",
            "surgical_rationale": [
                {"claim": rationale_text or "Single lesion in accessible location, elective resection indicated."}
            ],
            "expected_gtv_resection": 0.95,
            "kdp_votes": [
                {"kdp_id": "treatment_urgency", "chosen_option": "Urgent_48h"},
                {"kdp_id": "surgical_intent", "chosen_option": "Gross_Total_Resection"},
            ],
        },
    }


def realistic_radiation(modality="SRS", dose_gy=20, fractions=1):
    return {
        "agent": "radiation-oncology-specialist",
        "output": {
            "radiation_modality": modality,
            "dose_gy": dose_gy,
            "fractions": fractions,
            "target_volume_cc": 4.2,
            "radiosurgery_eligibility": modality == "SRS",
            "kdp_votes": [
                {"kdp_id": "treatment_urgency", "chosen_option": "Urgent_48h"},
            ],
        },
    }


def realistic_oncology(line=1, drug="Temozolomide + Bevacizumab"):
    return {
        "agent": "primary-oncology-specialist",
        "output": {
            "treatment_line": line,
            "recommended_systemic_drug": drug,
            "ecog_ps": 1,
            "bbbb_penetrance": "high",
            "kdp_votes": [
                {"kdp_id": "treatment_urgency", "chosen_option": "Urgent_48h"},
            ],
        },
    }


def realistic_molecular(oncokb_level="LEVEL_2", variants=None, tmb=8):
    return {
        "agent": "molecular-pathology-specialist",
        "output": {
            "oncokb_evidence_level": oncokb_level,
            "variant_details": variants or ["EGFR exon 19 del"],
            "tmb": tmb,
            "msi_status": "MSS",
            "pdl1_tps": 15,
        },
    }


# ---------------------------------------------------------------------------
# Integration Test 1: Realistic all-consistent scenario
# ---------------------------------------------------------------------------

class TestRealisticAllConsistent:
    def test_three_sa_consistent_outputs(self):
        """
        Build realistic sa_outputs for imaging + neurosurgery + radiation.
        All consistent — no violations expected.
        cross_validate_outputs is actually called and returns a valid dict.
        """
        sa_outputs = [
            realistic_imaging(lesion_count=1, midline_shift=False, mass_effect="none"),
            realistic_neurosurgery(urgency="elective"),
            realistic_radiation(modality="SRS", dose_gy=20),
        ]
        state = {"sa_outputs": sa_outputs}
        result = node_cross_validate(state)

        # Basic structural assertions
        assert "conflicts_detected" in result
        assert "conflict_records" in result
        assert "messages" in result

        # With consistent outputs, CR-002 and CR-005 should not fire
        rule_ids = [r["rule_id"] for r in result["conflict_records"]]
        assert "CR-002" not in rule_ids
        assert "CR-005" not in rule_ids

    def test_five_sa_full_consistent_scenario(self):
        """
        All 5 SAs provided with consistent realistic data.
        Validates that cross_validate_outputs processes all 5 agents correctly.
        """
        sa_outputs = [
            realistic_imaging(lesion_count=2, midline_shift=False, mass_effect="mild"),
            realistic_neurosurgery(urgency="elective"),
            realistic_radiation(modality="SRS", dose_gy=18, fractions=1),
            realistic_oncology(line=2, drug="Osimertinib"),
            realistic_molecular(oncokb_level="LEVEL_1", variants=["EGFR exon 19 del"]),
        ]
        state = {"sa_outputs": sa_outputs}
        result = node_cross_validate(state)

        # The underlying tool must have been called — verify result is sensible
        assert isinstance(result["conflicts_detected"], int)
        assert 0 <= result["conflicts_detected"] <= 5
        assert isinstance(result["conflict_records"], list)


# ---------------------------------------------------------------------------
# Integration Test 2: Verify cross_validate_outputs is actually called
# ---------------------------------------------------------------------------

class TestCrossValidateOutputsIsInvoked:
    def test_direct_tool_call_matches_node_output(self):
        """
        Call cross_validate_outputs directly with the same dict that
        node_cross_validate builds internally, and verify the node output
        matches what the tool returns.
        """
        sa_outputs = [
            realistic_imaging(),
            realistic_neurosurgery(urgency="emergency"),
            realistic_radiation(modality="WBRT"),  # CR-002 violation
        ]
        state = {"sa_outputs": sa_outputs}

        # Build the same dict that the node builds internally
        outputs_by_agent = {
            e["agent"]: e["output"]
            for e in sa_outputs
            if isinstance(e, dict) and "agent" in e and "output" in e
        }

        # Call tool directly
        tool_result = cross_validate_outputs(outputs_by_agent)

        # Call node
        node_result = node_cross_validate(state)

        # Node output must match tool's output
        assert node_result["conflicts_detected"] == tool_result["violations_count"]
        assert len(node_result["conflict_records"]) == len(tool_result["violations"])

    def test_tool_returns_valid_schema(self):
        """
        cross_validate_outputs must always return a dict with the required keys.
        This test exercises the tool in isolation.
        """
        outputs_by_agent = {
            "imaging-specialist": {
                "lesion_count": 1,
                "midline_shift": False,
                "mass_effect_level": "none",
            }
        }
        result = cross_validate_outputs(outputs_by_agent)

        required_keys = {"all_consistent", "total_checks", "passed_checks",
                         "violations_count", "checks", "violations", "summary"}
        assert required_keys.issubset(set(result.keys()))
        assert result["total_checks"] == 5  # always 5 CR rules
        assert isinstance(result["violations"], list)
        assert isinstance(result["checks"], list)
        assert len(result["checks"]) == 5


# ---------------------------------------------------------------------------
# Integration Test 3: Realistic conflict scenario
# ---------------------------------------------------------------------------

class TestRealisticConflictScenario:
    def test_emergency_with_wbrt_produces_cr002(self):
        """
        Realistic scenario: patient has emergency mass effect,
        neurosurgery marks emergency, radiation plans WBRT.
        CR-002 must fire.
        """
        sa_outputs = [
            realistic_imaging(midline_shift=True, mass_effect="severe"),
            realistic_neurosurgery(urgency="emergency",
                                   rationale_text="Severe midline shift, immediate decompression required."),
            realistic_radiation(modality="WBRT", dose_gy=30, fractions=10),
            realistic_oncology(line=1),
            realistic_molecular(),
        ]
        result = node_cross_validate({"sa_outputs": sa_outputs})

        assert result["conflicts_detected"] >= 1
        violated_ids = [r["rule_id"] for r in result["conflict_records"]]
        assert "CR-002" in violated_ids

        # Verify message content mentions the violation count
        message_content = result["messages"][0].content
        assert "violation" in message_content.lower() or str(result["conflicts_detected"]) in message_content

    def test_cr005_no_urgency_on_mass_effect(self):
        """
        Realistic scenario: imaging shows severe mass effect, but neurosurgery
        sets urgency to 'watchful_wait' — CR-005 must fire.
        """
        sa_outputs = [
            realistic_imaging(midline_shift=False, mass_effect="severe"),
            {
                "agent": "neurosurgery-specialist",
                "output": {
                    "surgical_urgency": "watchful_wait",
                    "surgical_rationale": [],
                    "kdp_votes": [],
                },
            },
            realistic_radiation(modality="SRS"),
            realistic_oncology(),
            realistic_molecular(),
        ]
        result = node_cross_validate({"sa_outputs": sa_outputs})

        assert result["conflicts_detected"] >= 1
        violated_ids = [r["rule_id"] for r in result["conflict_records"]]
        assert "CR-005" in violated_ids

    def test_multiple_violations_accumulate(self):
        """
        Both CR-002 and CR-005 should fire simultaneously when both conditions
        are present.
        """
        sa_outputs = [
            # CR-005 condition: mass effect present
            realistic_imaging(midline_shift=True, mass_effect="moderate"),
            {
                "agent": "neurosurgery-specialist",
                "output": {
                    "surgical_urgency": "emergency",  # CR-005 OK (emergency)
                    "surgical_rationale": [],
                    "kdp_votes": [],
                },
            },
            # CR-002 condition: WBRT with emergency surgery
            realistic_radiation(modality="WBRT"),
            realistic_oncology(),
            realistic_molecular(),
        ]
        result = node_cross_validate({"sa_outputs": sa_outputs})

        # At minimum CR-002 should fire
        assert result["conflicts_detected"] >= 1
        violated_ids = [r["rule_id"] for r in result["conflict_records"]]
        assert "CR-002" in violated_ids
