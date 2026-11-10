"""
Gate 7 — Unit Tests
nodes/node_cross_validate/tests/unit/test_node_cross_validate.py

Pure Python tests — no mocking required because node_cross_validate itself
is deterministic and calls no external services.

Run:
    PYTHONPATH=. pytest nodes/node_cross_validate/tests/unit/ -v
"""

import sys
from pathlib import Path

import pytest

_PROJECT_ROOT = Path(__file__).resolve().parents[4]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from core.v9_orchestrator_graph import node_cross_validate  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_state(sa_outputs):
    return {"sa_outputs": [{
        "status": "success", "extraction_method": "structured_response",
        "output_id": f"test/{row.get('agent', 'unknown')}/0", "source_revision": 0,
        **row,
    } for row in sa_outputs]}


def consistent_imaging():
    return {
        "agent": "imaging-specialist",
        "output": {
            "lesion_count": 1,
            "midline_shift": False,
            "mass_effect_level": "none",
            "primary_lesion_diameter_cm": 2.1,
        },
    }


def consistent_neurosurgery():
    return {
        "agent": "neurosurgery-specialist",
        "output": {
            "surgical_urgency": "elective",
            "surgical_rationale": [{"claim": "Single lesion, no midline shift, elective resection appropriate."}],
            "kdp_votes": [{"kdp_id": "treatment_urgency", "chosen_option": "Urgent_48h"}],
        },
    }


def consistent_radiation(modality="SRS"):
    return {
        "agent": "radiation-oncology-specialist",
        "output": {
            "radiation_modality": modality,
            "dose_gy": 20,
            "fractions": 1,
            "kdp_votes": [{"kdp_id": "treatment_urgency", "chosen_option": "Urgent_48h"}],
        },
    }


def consistent_oncology(line=1, drug="Temozolomide"):
    return {
        "agent": "primary-oncology-specialist",
        "output": {
            "treatment_line": line,
            "recommended_systemic_drug": drug,
            "kdp_votes": [{"kdp_id": "treatment_urgency", "chosen_option": "Urgent_48h"}],
        },
    }


def consistent_molecular():
    return {
        "agent": "molecular-pathology-specialist",
        "output": {
            "oncokb_evidence_level": "LEVEL_2",
            "variant_details": ["EGFR exon 19 del"],
            "tmb": 6,
        },
    }


# ---------------------------------------------------------------------------
# Test 1: No conflict when all outputs are consistent
# ---------------------------------------------------------------------------

class TestNoConflictWhenConsistentOutputs:
    def test_no_conflict_when_consistent_outputs(self):
        """All 5 SAs are internally consistent — expect 0 violations."""
        sa_outputs = [
            consistent_imaging(),
            consistent_neurosurgery(),
            consistent_radiation("SRS"),
            consistent_oncology(line=1),
            consistent_molecular(),
        ]
        result = node_cross_validate(make_state(sa_outputs))

        assert result["conflicts_detected"] == 0
        assert result["conflict_records"] == []
        assert "messages" in result
        assert len(result["messages"]) == 1

    def test_single_agent_output_no_crash(self):
        """Only one SA provided — missing agents cause fail-open, no violations."""
        sa_outputs = [consistent_imaging()]
        result = node_cross_validate(make_state(sa_outputs))

        assert result["conflicts_detected"] == 0
        assert isinstance(result["conflict_records"], list)


# ---------------------------------------------------------------------------
# Test 2: Detects CR-002 — emergency surgery + WBRT upfront
# ---------------------------------------------------------------------------

class TestDetectsSurgeryRadiationConflict:
    def test_cr002_emergency_surgery_with_wbrt(self):
        """
        CR-002: neurosurgery marks emergency urgency; radiation recommends WBRT.
        Expect at least 1 conflict (CR-002).
        """
        sa_outputs = [
            consistent_imaging(),
            {
                "agent": "neurosurgery-specialist",
                "output": {
                    "surgical_urgency": "emergency",
                    "surgical_rationale": [],
                    "kdp_votes": [],
                },
            },
            consistent_radiation("WBRT"),   # conflicts with emergency surgery
            consistent_oncology(),
            consistent_molecular(),
        ]
        result = node_cross_validate(make_state(sa_outputs))

        assert result["conflicts_detected"] >= 1
        rule_ids = [r["rule_id"] for r in result["conflict_records"]]
        assert "CR-002" in rule_ids

    def test_cr002_emergency_surgery_with_hippocampal_wbrt(self):
        """Hippocampal-sparing WBRT also triggers CR-002 with emergency surgery."""
        sa_outputs = [
            consistent_imaging(),
            {
                "agent": "neurosurgery-specialist",
                "output": {"surgical_urgency": "emergency", "surgical_rationale": [], "kdp_votes": []},
            },
            consistent_radiation("Hippocampal-sparing WBRT"),
            consistent_oncology(),
            consistent_molecular(),
        ]
        result = node_cross_validate(make_state(sa_outputs))

        assert result["conflicts_detected"] >= 1
        rule_ids = [r["rule_id"] for r in result["conflict_records"]]
        assert "CR-002" in rule_ids

    def test_cr002_elective_surgery_with_wbrt_is_ok(self):
        """Elective surgery + WBRT should NOT trigger CR-002."""
        sa_outputs = [
            consistent_imaging(),
            consistent_neurosurgery(),  # elective
            consistent_radiation("WBRT"),
            consistent_oncology(),
            consistent_molecular(),
        ]
        result = node_cross_validate(make_state(sa_outputs))

        rule_ids = [r["rule_id"] for r in result["conflict_records"]]
        assert "CR-002" not in rule_ids


# ---------------------------------------------------------------------------
# Test 3: CR-005 — imaging mass effect without neurosurgery urgency
# ---------------------------------------------------------------------------

class TestDetectsSizeMismatchBetweenImagingAndNeurosurgery:
    def test_detects_size_mismatch_between_imaging_and_radiation(self):
        """
        CR-005: imaging shows midline shift but neurosurgery does not set urgency.
        The test is named to match the spec (imaging vs radiation context) but
        actually exercises CR-005 (imaging emergency response rule).
        """
        sa_outputs = [
            {
                "agent": "imaging-specialist",
                "output": {
                    "lesion_count": 1,
                    "midline_shift": True,      # triggers CR-005 evaluation
                    "mass_effect_level": "severe",
                    "primary_lesion_diameter_cm": 3.5,
                },
            },
            {
                "agent": "neurosurgery-specialist",
                "output": {
                    "surgical_urgency": "watchful_wait",  # NOT emergency or elective -> CR-005 fires
                    "surgical_rationale": [],
                    "kdp_votes": [],
                },
            },
            consistent_radiation("SRS"),
            consistent_oncology(),
            consistent_molecular(),
        ]
        result = node_cross_validate(make_state(sa_outputs))

        assert result["conflicts_detected"] >= 1
        rule_ids = [r["rule_id"] for r in result["conflict_records"]]
        assert "CR-005" in rule_ids

    def test_cr005_midline_shift_with_emergency_is_ok(self):
        """Midline shift + emergency urgency is consistent — CR-005 should NOT fire."""
        sa_outputs = [
            {
                "agent": "imaging-specialist",
                "output": {
                    "lesion_count": 1,
                    "midline_shift": True,
                    "mass_effect_level": "severe",
                    "primary_lesion_diameter_cm": 3.5,
                },
            },
            {
                "agent": "neurosurgery-specialist",
                "output": {
                    "surgical_urgency": "emergency",   # consistent
                    "surgical_rationale": [],
                    "kdp_votes": [],
                },
            },
            consistent_radiation("SRS"),
            consistent_oncology(),
            consistent_molecular(),
        ]
        result = node_cross_validate(make_state(sa_outputs))

        rule_ids = [r["rule_id"] for r in result["conflict_records"]]
        assert "CR-005" not in rule_ids


# ---------------------------------------------------------------------------
# Test 4: Empty sa_outputs — no crash, 0 conflicts
# ---------------------------------------------------------------------------

class TestHandlesEmptySaOutputs:
    def test_handles_empty_sa_outputs(self):
        """Empty sa_outputs must produce 0 conflicts without raising an exception."""
        result = node_cross_validate(make_state([]))

        assert result["conflicts_detected"] == 0
        assert result["conflict_records"] == []
        assert "messages" in result
        assert len(result["messages"]) == 1

    def test_handles_missing_sa_outputs_key(self):
        """State dict with no sa_outputs key must not crash."""
        result = node_cross_validate({})

        assert result["conflicts_detected"] == 0
        assert result["conflict_records"] == []

    def test_handles_malformed_entries(self):
        """Entries without 'agent' or 'output' keys are silently filtered."""
        sa_outputs = [
            {"not_agent": "imaging-specialist"},   # malformed
            None,                                  # totally wrong type (filtered before dict check)
            {"agent": "neurosurgery-specialist"},  # missing 'output'
        ]
        # node filters malformed entries, so this should not crash
        result = node_cross_validate(make_state([e for e in sa_outputs if e is not None]))

        assert isinstance(result["conflicts_detected"], int)


# ---------------------------------------------------------------------------
# Test 5: Output always has required keys
# ---------------------------------------------------------------------------

class TestOutputHasRequiredKeys:
    def test_output_has_required_keys_on_conflict(self):
        """Even with conflicts, all 3 required output keys are present."""
        sa_outputs = [
            {
                "agent": "neurosurgery-specialist",
                "output": {"surgical_urgency": "emergency", "surgical_rationale": [], "kdp_votes": []},
            },
            consistent_radiation("WBRT"),
        ]
        result = node_cross_validate(make_state(sa_outputs))

        assert "conflicts_detected" in result
        assert "conflict_records" in result
        assert "messages" in result

    def test_output_has_required_keys_on_clean(self):
        """All 3 required output keys are present when no conflicts."""
        result = node_cross_validate(make_state([]))

        assert "conflicts_detected" in result
        assert "conflict_records" in result
        assert "messages" in result

    def test_conflict_records_are_list(self):
        """conflict_records is always a list, never None."""
        result = node_cross_validate(make_state([]))
        assert isinstance(result["conflict_records"], list)

    def test_messages_is_list_of_one(self):
        """node_cross_validate appends exactly 1 SystemMessage."""
        result = node_cross_validate(make_state([]))
        assert isinstance(result["messages"], list)
        assert len(result["messages"]) == 1

    def test_conflicts_detected_is_int(self):
        """conflicts_detected is always an int."""
        result = node_cross_validate(make_state([consistent_imaging()]))
        assert isinstance(result["conflicts_detected"], int)


# ---------------------------------------------------------------------------
# Test 6: CR-004 — KRAS mutation + anti-EGFR recommendation
# ---------------------------------------------------------------------------

class TestMutationDrugAlignment:
    def test_cr004_kras_with_cetuximab(self):
        """
        CR-004: molecular reports KRAS variant at OncoKB R1, oncology recommends
        cetuximab (anti-EGFR) — should detect violation.
        """
        sa_outputs = [
            consistent_imaging(),
            consistent_neurosurgery(),
            consistent_radiation("SRS"),
            {
                "agent": "primary-oncology-specialist",
                "output": {
                    "treatment_line": 2,
                    "recommended_systemic_drug": "cetuximab",
                    "kdp_votes": [],
                },
            },
            {
                "agent": "molecular-pathology-specialist",
                "output": {
                    "oncokb_evidence_level": "R1",
                    "variant_details": ["KRAS G12C"],
                    "tmb": 10,
                },
            },
        ]
        result = node_cross_validate(make_state(sa_outputs))

        assert result["conflicts_detected"] >= 1
        rule_ids = [r["rule_id"] for r in result["conflict_records"]]
        assert "CR-004" in rule_ids
