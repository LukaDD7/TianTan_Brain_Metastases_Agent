"""
Unit tests for node_evidence_audit — EGR threshold logic.

These tests do NOT invoke the LLM or deep agent. They test the deterministic
EGR threshold comparison and audit_passed derivation logic by patching the
SA call to return a controlled audit_output dict.
"""
import sys
import os
from unittest.mock import patch, MagicMock

_HERE = os.path.dirname(os.path.abspath(__file__))
_PROJECT_ROOT = os.path.normpath(os.path.join(_HERE, "../../../../"))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import pytest
import json


# ---------------------------------------------------------------------------
# Helper: build a realistic MDTState for the audit node
# ---------------------------------------------------------------------------

def _make_state(patient_input: str = "Test patient", final_report: str = "") -> dict:
    if not final_report:
        final_report = json.dumps({
            "executive_summary": "SRS recommended.",
            "treatment_plan": "SRS per RTOG 9005.",
            "confidence_assessment": {"overall": "High"},
            "follow_up_actions": ["MRI in 6 weeks"],
        })
    return {"patient_input": patient_input, "final_report": final_report}


# ---------------------------------------------------------------------------
# Helper: patch the SA call to return a controlled audit_output
# ---------------------------------------------------------------------------

def _run_with_mock_audit(egr_value, state=None, **audit_fields):
    """
    Runs node_evidence_audit with the SA deep agent patched to return
    an audit_output dict with the given egr_score.
    """
    from core import v9_orchestrator_graph as mod

    if state is None:
        state = _make_state()

    mock_audit_output = {
        "egr_score": egr_value,
        "summary": f"Mock audit EGR={egr_value}",
        **audit_fields,
    }

    # Patch _DEEPAGENTS_AVAILABLE to False so the node skips deep agent
    # and falls into the direct LLM path, then patch that path too.
    original_deepagents = mod._DEEPAGENTS_AVAILABLE

    # Patch the fallback LLM invocation to return a JSON with the desired EGR
    fake_resp = MagicMock()
    fake_resp.content = json.dumps(mock_audit_output)

    fake_llm = MagicMock()
    fake_llm.invoke.return_value = fake_resp

    fake_sa_config = {
        "model": fake_llm,
        "system_prompt": "You are an evidence auditor.",
    }

    try:
        mod._DEEPAGENTS_AVAILABLE = False
        with patch.object(mod, "get_sa_config", return_value=fake_sa_config):
            result = mod.node_evidence_audit(state)
    finally:
        mod._DEEPAGENTS_AVAILABLE = original_deepagents

    return result


# ---------------------------------------------------------------------------
# Test 1: egr_score = 0.84 → audit_passed = False
# ---------------------------------------------------------------------------

def test_egr_below_threshold_fails():
    result = _run_with_mock_audit(egr_value=0.84)

    assert result["egr_score"] == pytest.approx(0.84, abs=0.001)
    assert result["audit_passed"] is False, (
        "EGR=0.84 is below threshold 0.85, audit_passed must be False"
    )


# ---------------------------------------------------------------------------
# Test 2: egr_score = 0.85 → audit_passed = True (boundary)
# ---------------------------------------------------------------------------

def test_egr_at_threshold_passes():
    result = _run_with_mock_audit(egr_value=0.85)

    assert result["egr_score"] == pytest.approx(0.85, abs=0.001)
    assert result["audit_passed"] is True, (
        "EGR=0.85 is exactly at threshold, audit_passed must be True"
    )


# ---------------------------------------------------------------------------
# Test 3: egr_score = 1.0 → audit_passed = True
# ---------------------------------------------------------------------------

def test_egr_perfect_score_passes():
    result = _run_with_mock_audit(egr_value=1.0)

    assert result["egr_score"] == pytest.approx(1.0, abs=0.001)
    assert result["audit_passed"] is True, (
        "EGR=1.0 should pass"
    )


def test_pass_threshold_false_fails_even_with_perfect_egr():
    result = _run_with_mock_audit(
        egr_value=1.0,
        support_consistency_rate=0.75,
        pass_threshold=False,
    )

    assert result["egr_score"] == pytest.approx(1.0, abs=0.001)
    assert result["audit_passed"] is False


def test_support_consistency_below_threshold_fails_even_with_perfect_egr():
    result = _run_with_mock_audit(
        egr_value=1.0,
        support_consistency_rate=0.75,
        pass_threshold=True,
    )

    assert result["egr_score"] == pytest.approx(1.0, abs=0.001)
    assert result["audit_passed"] is False


# ---------------------------------------------------------------------------
# Test 4: Missing structured findings/EGR → incomplete, uninterpretable metrics
# ---------------------------------------------------------------------------

def test_missing_structured_audit_is_incomplete_not_zero_evidence():
    from core import v9_orchestrator_graph as mod

    state = _make_state()

    # Return an audit_output with no egr_score key at all
    fake_resp = MagicMock()
    fake_resp.content = json.dumps({"summary": "No EGR score field here"})

    fake_llm = MagicMock()
    fake_llm.invoke.return_value = fake_resp

    fake_sa_config = {
        "model": fake_llm,
        "system_prompt": "You are an evidence auditor.",
    }

    original_deepagents = mod._DEEPAGENTS_AVAILABLE
    try:
        mod._DEEPAGENTS_AVAILABLE = False
        with patch.object(mod, "get_sa_config", return_value=fake_sa_config):
            result = mod.node_evidence_audit(state)
    finally:
        mod._DEEPAGENTS_AVAILABLE = original_deepagents

    assert result["egr_score"] is None
    assert result["audit_result"]["audit_execution_status"] == "incomplete"
    assert result["audit_result"]["_python_metrics"]["metric_validity"] == (
        "not_clinically_interpretable")
    assert result["audit_passed"] is False


# ---------------------------------------------------------------------------
# Test 5: Result always contains audit_result dict and one message
# ---------------------------------------------------------------------------

def test_result_structure_is_complete():
    result = _run_with_mock_audit(egr_value=0.9)

    assert isinstance(result["audit_result"], dict)
    assert isinstance(result["egr_score"], float)
    assert isinstance(result["audit_passed"], bool)
    assert len(result["messages"]) == 1

    msg = result["messages"][0].content
    assert "Phase 2" in msg or "Evidence Audit" in msg or "EGR" in msg
