"""
Integration test for node_evidence_audit.

Requires explicit MDT_RUN_LIVE_LLM_TESTS=1 and configured provider access.
The ordinary offline suite must not spend real model calls.
Passes a short fake final_report with 2 medical claims to the real node.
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


# ---------------------------------------------------------------------------
# Live opt-in is separate from provider credentials in the environment.
# ---------------------------------------------------------------------------

def _has_api_key() -> bool:
    """Return True if an Anthropic or OpenAI API key is present."""
    return bool(
        os.environ.get("ANTHROPIC_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
    )


pytestmark = pytest.mark.skipif(
    os.environ.get("MDT_RUN_LIVE_LLM_TESTS") != "1",
    reason="Live LLM tests are opt-in; use MDT_RUN_LIVE_LLM_TESTS=1 explicitly",
)


# ---------------------------------------------------------------------------
# Realistic test report with 2 medical claims
# ---------------------------------------------------------------------------

FAKE_FINAL_REPORT = json.dumps({
    "executive_summary": (
        "A 58-year-old female with NSCLC EGFR exon 19 deletion and 2 brain "
        "metastases (largest 2.1cm). Stereotactic radiosurgery (SRS) is "
        "recommended based on RTOG 9005 dose guidelines."
    ),
    "treatment_plan": (
        "Claim 1: SRS with 18 Gy to each lesion per RTOG 9005 (Shaw et al., "
        "IJROBP 2000). "
        "Claim 2: Concurrent osimertinib 80mg daily for EGFR+ NSCLC with CNS "
        "disease based on FLAURA trial (Soria et al., NEJM 2018)."
    ),
    "confidence_assessment": {
        "overall": "High",
        "evidence_level": "Level I — RCT data available for both interventions",
    },
    "follow_up_actions": [
        "Brain MRI with gadolinium in 6 weeks",
        "Systemic therapy review at 8 weeks",
    ],
})


# ---------------------------------------------------------------------------
# Integration test
# ---------------------------------------------------------------------------

def test_integration_evidence_audit_real_llm():
    """
    node_evidence_audit with real LLM invocation on a 2-claim report.
    Asserts structural correctness of the output, not specific EGR value.
    """
    from core.v9_orchestrator_graph import node_evidence_audit

    state = {
        "patient_input": (
            "58yo female, NSCLC EGFR exon 19 del, 2 brain mets (<3cm), KPS 90, "
            "no prior CNS radiation."
        ),
        "final_report": FAKE_FINAL_REPORT,
        "messages": [],
    }

    result = node_evidence_audit(state)

    # audit_result is a dict
    assert isinstance(result["audit_result"], dict), (
        f"audit_result should be dict, got {type(result['audit_result'])}"
    )

    # egr_score is a float in [0, 1]
    egr = result["egr_score"]
    assert isinstance(egr, float), f"egr_score should be float, got {type(egr)}"
    assert 0.0 <= egr <= 1.0, f"egr_score out of range: {egr}"

    # audit_result should have at least one recognizable key from AuditorOutput schema
    # (evidence_grounding_rate = current schema; egr_score = legacy alias; _error = failure path)
    audit = result["audit_result"]
    has_known_key = (
        "evidence_grounding_rate" in audit
        or "egr_score" in audit
        or "_error" in audit
        or "raw_text" in audit  # auditor responded but no PMID to verify
    )
    assert has_known_key, f"audit_result has no recognizable key: {list(audit.keys())}"

    # audit_passed is a bool
    assert isinstance(result["audit_passed"], bool)

    # Exactly one message
    assert len(result["messages"]) == 1
