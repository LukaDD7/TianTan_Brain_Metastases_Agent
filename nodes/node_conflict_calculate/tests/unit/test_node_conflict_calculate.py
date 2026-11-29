"""
Unit tests for node_conflict_calculate.

Tests the pure-Python statistical quantification logic without any LLM or
external dependencies. All tests run against the real function imported from
core.v9_orchestrator_graph.
"""
import sys
import os

# Add project root to sys.path so imports resolve
_HERE = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.normpath(os.path.join(_HERE, "../../../../"))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import pytest
from core.v9_orchestrator_graph import node_conflict_calculate


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_entry(agent: str, kdp_votes: list) -> dict:
    return {"agent": agent, "status": "success",
            "extraction_method": "structured_response",
            "output_id": f"test/{agent}/0", "source_revision": 0,
            "output": {"kdp_votes": kdp_votes}}


def _make_vote(kdp_id: str, chosen: str) -> dict:
    return {"kdp_id": kdp_id, "chosen_option": chosen}


# ---------------------------------------------------------------------------
# Test 1: Empty sa_outputs → kendall_w = 1.0 (no disagreement to detect)
# ---------------------------------------------------------------------------

def test_empty_sa_outputs_returns_perfect_agreement():
    state = {"sa_outputs": []}
    result = node_conflict_calculate(state)

    assert result["kendall_w_approx"] == 1.0, (
        "Empty sa_outputs should default to W=1.0 (no agents, no disagreement)"
    )
    assert result["pairwise_kappa"] == 1.0, (
        "Empty sa_outputs should default to kappa=1.0"
    )
    assert len(result["messages"]) == 1, "Should produce exactly one SystemMessage"


# ---------------------------------------------------------------------------
# Test 2: All agents agree on all KDPs → kendall_w = 1.0, kappa = 1.0
# ---------------------------------------------------------------------------

def test_full_agreement_all_kdps():
    sa_outputs = [
        _make_entry("imaging-specialist", [
            _make_vote("local_therapy_modality", "SRS"),
            _make_vote("surgery_indication", "No_Surgery"),
            _make_vote("systemic_therapy_class", "Targeted_TKI"),
            _make_vote("treatment_urgency", "Elective"),
            _make_vote("molecular_testing_need", "Targeted_Panel"),
        ]),
        _make_entry("neurosurgery-specialist", [
            _make_vote("local_therapy_modality", "SRS"),
            _make_vote("surgery_indication", "No_Surgery"),
            _make_vote("systemic_therapy_class", "Targeted_TKI"),
            _make_vote("treatment_urgency", "Elective"),
            _make_vote("molecular_testing_need", "Targeted_Panel"),
        ]),
        _make_entry("radiation-oncology-specialist", [
            _make_vote("local_therapy_modality", "SRS"),
            _make_vote("surgery_indication", "No_Surgery"),
            _make_vote("systemic_therapy_class", "Targeted_TKI"),
            _make_vote("treatment_urgency", "Elective"),
            _make_vote("molecular_testing_need", "Targeted_Panel"),
        ]),
    ]
    state = {"sa_outputs": sa_outputs}
    result = node_conflict_calculate(state)

    assert result["kendall_w_approx"] == 1.0, (
        "Perfect agreement across all KDPs should yield W=1.0"
    )
    assert result["pairwise_kappa"] == 1.0, (
        "Perfect agreement should yield mean kappa=1.0"
    )


# ---------------------------------------------------------------------------
# Test 3: Two agents disagree on surgery_indication → kendall_w < 1.0
# ---------------------------------------------------------------------------

def test_disagreement_on_surgery_indication_lowers_w():
    sa_outputs = [
        _make_entry("imaging-specialist", [
            _make_vote("local_therapy_modality", "SRS"),
            _make_vote("surgery_indication", "No_Surgery"),
        ]),
        _make_entry("neurosurgery-specialist", [
            _make_vote("local_therapy_modality", "SRS"),
            _make_vote("surgery_indication", "Elective_Surgery"),
        ]),
    ]
    state = {"sa_outputs": sa_outputs}
    result = node_conflict_calculate(state)

    assert result["kendall_w_approx"] < 1.0, (
        "Disagreement on surgery_indication should lower Kendall's W below 1.0"
    )
    # local_therapy_modality agrees (rate=1.0), surgery_indication disagrees (rate=0.5)
    # W = mean([1.0, 0.5, 1.0, 1.0, 1.0]) = 0.9 (abstentions treated as 1.0)
    assert result["kendall_w_approx"] == pytest.approx(0.9, abs=0.01), (
        "W should be 0.9 for one disagreement out of five KDPs"
    )


# ---------------------------------------------------------------------------
# Test 4: KDP vote extraction — entry with kdp_votes list is parsed correctly
# ---------------------------------------------------------------------------

def test_kdp_vote_extraction_parses_correctly():
    sa_outputs = [
        _make_entry("agent-a", [
            {"kdp_id": "surgery_indication", "chosen_option": "No_Surgery"},
        ]),
        _make_entry("agent-b", [
            {"kdp_id": "surgery_indication", "chosen_option": "No_Surgery"},
        ]),
    ]
    state = {"sa_outputs": sa_outputs}
    result = node_conflict_calculate(state)

    # Both agents agree on surgery_indication, all other KDPs are abstain
    assert result["kendall_w_approx"] == 1.0, (
        "When both agents cast the same vote, W should be 1.0"
    )
    assert result["pairwise_kappa"] == 1.0, (
        "Identical votes on every non-abstain KDP → kappa=1.0"
    )


# ---------------------------------------------------------------------------
# Test 5: Agent with no kdp_votes field is skipped without error
# ---------------------------------------------------------------------------

def test_agent_without_kdp_votes_is_skipped_gracefully():
    sa_outputs = [
        # This agent has no kdp_votes key at all
        {"agent": "agent-no-votes", "output": {"some_other_field": "value"}},
        # This agent has a proper kdp_votes list
        _make_entry("agent-with-votes", [
            _make_vote("surgery_indication", "No_Surgery"),
        ]),
    ]
    state = {"sa_outputs": sa_outputs}

    # Should not raise any exception
    result = node_conflict_calculate(state)

    # Only one agent has votes, so no pairs → kappa defaults to 1.0
    assert isinstance(result["kendall_w_approx"], float)
    assert isinstance(result["pairwise_kappa"], float)
    assert len(result["messages"]) == 1


# ---------------------------------------------------------------------------
# Test 6: Message content includes Phase 1.5B label
# ---------------------------------------------------------------------------

def test_message_content_includes_phase_label():
    state = {"sa_outputs": []}
    result = node_conflict_calculate(state)

    msg = result["messages"][0]
    assert "1.5B" in msg.content or "Conflict Calculator" in msg.content, (
        "SystemMessage should reference Phase 1.5B or Conflict Calculator"
    )
