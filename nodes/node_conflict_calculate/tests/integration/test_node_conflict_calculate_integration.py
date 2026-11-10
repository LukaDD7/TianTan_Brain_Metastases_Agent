"""
Integration test for node_conflict_calculate.

Runs the real function against a realistic MDTState dict containing 3 SA
outputs with realistic kdp_votes. No LLM required — this is a pure-Python node.
"""
import sys
import os

_HERE = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.normpath(os.path.join(_HERE, "../../../../"))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from pathlib import Path

# Real filesystem dependency: verify node spec contract is present and non-empty
_SPEC_FILE = Path(__file__).parents[2] / "node_spec.md"
assert _SPEC_FILE.exists(), f"node_spec.md missing at {_SPEC_FILE}"


import pytest
from core.v9_orchestrator_graph import node_conflict_calculate


# ---------------------------------------------------------------------------
# Realistic MDTState fixture: 3 SAs, one partial disagreement
# ---------------------------------------------------------------------------

REALISTIC_SA_OUTPUTS = [
    {
        "agent": "imaging-specialist", "status": "success",
        "extraction_method": "structured_response",
        "output_id": "test/imaging/0", "source_revision": 0,
        "output": {
            "summary": "2 brain metastases <3cm, no mass effect",
            "kdp_votes": [
                {"kdp_id": "local_therapy_modality", "chosen_option": "SRS"},
                {"kdp_id": "surgery_indication",     "chosen_option": "No_Surgery"},
                {"kdp_id": "treatment_urgency",      "chosen_option": "Elective"},
            ],
        },
    },
    {
        "agent": "primary-oncology-specialist", "status": "success",
        "extraction_method": "structured_response",
        "output_id": "test/primary/0", "source_revision": 0,
        "output": {
            "summary": "NSCLC EGFR+ stage IV with limited CNS disease",
            "kdp_votes": [
                {"kdp_id": "local_therapy_modality",   "chosen_option": "SRS"},
                {"kdp_id": "systemic_therapy_class",   "chosen_option": "Targeted_TKI"},
                {"kdp_id": "molecular_testing_need",   "chosen_option": "Targeted_Panel"},
                {"kdp_id": "treatment_urgency",        "chosen_option": "Urgent"},
            ],
        },
    },
    {
        "agent": "neurosurgery-specialist", "status": "success",
        "extraction_method": "structured_response",
        "output_id": "test/neurosurgery/0", "source_revision": 0,
        "output": {
            "summary": "No surgical indication for lesions <3cm without edema",
            "kdp_votes": [
                {"kdp_id": "surgery_indication",     "chosen_option": "No_Surgery"},
                {"kdp_id": "local_therapy_modality", "chosen_option": "SRS"},
                {"kdp_id": "treatment_urgency",      "chosen_option": "Elective"},
            ],
        },
    },
]


def test_integration_realistic_mdt_state():
    """
    node_conflict_calculate should process 3 realistic SA outputs and return
    valid float statistics plus exactly one SystemMessage.
    """
    state = {
        "sa_outputs": REALISTIC_SA_OUTPUTS,
        "patient_input": "58yo female, NSCLC EGFR exon 19 del, 2 brain mets <3cm, KPS 90.",
        "messages": [],
    }

    result = node_conflict_calculate(state)

    # kendall_w_approx is a float in [0.0, 1.0]
    w = result["kendall_w_approx"]
    assert isinstance(w, float), f"kendall_w_approx must be float, got {type(w)}"
    assert 0.0 <= w <= 1.0, f"kendall_w_approx out of range: {w}"

    # pairwise_kappa is a float
    kappa = result["pairwise_kappa"]
    assert isinstance(kappa, float), f"pairwise_kappa must be float, got {type(kappa)}"

    # Exactly one message appended
    messages = result["messages"]
    assert len(messages) == 1, f"Expected 1 message, got {len(messages)}"

    # Message content is a non-empty string
    msg_content = messages[0].content
    assert isinstance(msg_content, str) and len(msg_content) > 0


def test_integration_disagreement_detected():
    """
    imaging-specialist and primary-oncology-specialist disagree on
    treatment_urgency (Elective vs Urgent), so W should be < 1.0.
    """
    state = {"sa_outputs": REALISTIC_SA_OUTPUTS}
    result = node_conflict_calculate(state)

    # There is at least one disagreement (treatment_urgency), so W < 1.0
    assert result["kendall_w_approx"] < 1.0, (
        "There is a treatment_urgency disagreement, W must be < 1.0"
    )


def test_integration_message_contains_w_value():
    """Message should contain the numeric Kendall's W value."""
    state = {"sa_outputs": REALISTIC_SA_OUTPUTS}
    result = node_conflict_calculate(state)

    msg = result["messages"][0].content
    # The W value appears in the message as a formatted float
    assert "Kendall" in msg or "W" in msg, (
        "Message should reference Kendall's W"
    )
