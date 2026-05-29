"""Integration tests for node_orchestrator_review.

These tests make real LLM calls to Azure OpenAI and are skipped automatically
when the Azure credentials are not configured in the environment.

Run:
    PYTHONPATH=. python -m pytest nodes/node_orchestrator_review/tests/integration/ -v

Skip conditions (any one is sufficient to skip):
  - AZURE_OPENAI_API_KEY not set in environment
  - utils.llm_factory cannot be imported (dependency missing)
"""

import json
import os
import sys
import pytest

# Ensure project root is on path
_project_root = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..", "..")
)
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

# ---------------------------------------------------------------------------
# Skip guards
# ---------------------------------------------------------------------------

try:
    from utils.llm_factory import get_brain_client_langchain as _check_import  # noqa: F401
    _LLM_FACTORY_AVAILABLE = True
except ImportError:
    _LLM_FACTORY_AVAILABLE = False

_AZURE_KEY_SET = bool(os.environ.get("AZURE_OPENAI_API_KEY"))

_SKIP_REASON = None
if not _LLM_FACTORY_AVAILABLE:
    _SKIP_REASON = "utils.llm_factory import failed — Azure SDK not installed"
elif not _AZURE_KEY_SET:
    _SKIP_REASON = "AZURE_OPENAI_API_KEY not set in environment"


def _skip_if_not_configured():
    if _SKIP_REASON:
        pytest.skip(_SKIP_REASON)


# ---------------------------------------------------------------------------
# State factories
# ---------------------------------------------------------------------------

def _make_realistic_state() -> dict:
    """Build a realistic MDTState with imaging + primary-oncology SA outputs."""
    from langchain_core.messages import HumanMessage, AIMessage, SystemMessage

    sa_outputs = [
        {
            "agent": "imaging-specialist",
            "output": {
                "lesion_count": 3,
                "max_diameter_cm": 1.8,
                "mass_effect": "mild",
                "key_imaging_findings": (
                    "Three supratentorial brain metastases (right parietal x2, left frontal x1). "
                    "Maximum lesion diameter 1.8 cm. Mild perilesional T2 signal. "
                    "No midline shift. No leptomeningeal enhancement."
                ),
                "imaging_citations": [
                    {
                        "claim": "SRS recommended for 1-4 brain metastases ≤3 cm diameter.",
                        "citation": "PMID:29145322",
                        "evidence_level": "Level 1",
                        "verified": True,
                    },
                ],
                "oncology_citations": [],
                "radiation_citations": [],
                "molecular_citations": [],
                "audit_findings": [],
            },
        },
        {
            "agent": "primary-oncology",
            "output": {
                "primary_diagnosis": "NSCLC adenocarcinoma, EGFR exon 19 deletion",
                "systemic_control": "Partial response on osimertinib (3rd gen EGFR-TKI)",
                "prior_lines": 1,
                "cns_penetrance": "High — osimertinib AUC CSF:plasma ratio ~0.75",
                "systemic_therapy_recommendation": "Continue osimertinib 80mg QD during SRS.",
                "oncology_citations": [
                    {
                        "claim": "Osimertinib demonstrates superior CNS penetrance vs prior generation TKIs.",
                        "citation": "PMID:31566091",
                        "evidence_level": "Level 2",
                        "verified": True,
                    },
                    {
                        "claim": "Concurrent osimertinib with SRS is generally safe.",
                        "citation": "PMID:33497606",
                        "evidence_level": "Level 3",
                        "verified": False,
                    },
                ],
                "imaging_citations": [],
                "radiation_citations": [],
                "molecular_citations": [],
                "audit_findings": [],
            },
        },
    ]

    messages = [
        HumanMessage(
            content=(
                "Patient: 62F. Primary: NSCLC adenocarcinoma EGFR exon 19 del. "
                "Current therapy: osimertinib 80mg QD. KPS: 80. "
                "3 brain metastases (max 1.8 cm). No prior cranial RT."
            ),
            name="triage",
        ),
        AIMessage(
            content=(
                "Imaging SA report: 3 supratentorial BM (max 1.8 cm), mild oedema, "
                "no midline shift. SRS candidate. PMID:29145322."
            ),
            name="imaging-specialist",
        ),
        AIMessage(
            content=(
                "Primary Oncology SA: EGFR exon 19 del, partial response on osimertinib. "
                "Recommend continuing osimertinib alongside SRS. PMID:31566091, PMID:33497606."
            ),
            name="primary-oncology",
        ),
        SystemMessage(
            content="[Phase 1.6 - Structured Debate] 0 resolved, 0 escalated after ≤2 rounds.",
        ),
    ]

    return {
        "messages": messages,
        "sa_outputs": sa_outputs,
        "conflict_records": [],
    }


# ---------------------------------------------------------------------------
# Integration tests
# ---------------------------------------------------------------------------

class TestNodeOrchestratorReviewIntegration:
    """Integration tests requiring Azure OpenAI connectivity."""

    def test_node_produces_final_report_key(self):
        """Output dict must contain 'final_report' key."""
        _skip_if_not_configured()
        from core.v9_orchestrator_graph import node_orchestrator_review

        state = _make_realistic_state()
        result = node_orchestrator_review(state)

        assert "final_report" in result, "result missing 'final_report' key"

    def test_final_report_is_valid_json(self):
        """final_report must parse as valid JSON."""
        _skip_if_not_configured()
        from core.v9_orchestrator_graph import node_orchestrator_review

        state = _make_realistic_state()
        result = node_orchestrator_review(state)

        try:
            parsed = json.loads(result["final_report"])
        except json.JSONDecodeError as exc:
            pytest.fail(f"final_report is not valid JSON: {exc}")

        assert isinstance(parsed, dict)

    def test_patient_summary_and_imaging_assessment_present(self):
        """Report must contain at minimum patient_summary and imaging_assessment."""
        _skip_if_not_configured()
        from core.v9_orchestrator_graph import node_orchestrator_review

        state = _make_realistic_state()
        result = node_orchestrator_review(state)
        parsed = json.loads(result["final_report"])

        assert "patient_summary" in parsed, "patient_summary module missing"
        assert "imaging_assessment" in parsed, "imaging_assessment module missing"

    def test_all_nine_modules_present(self):
        """All 9 required modules must be keys in the parsed report."""
        _skip_if_not_configured()
        from core.v9_orchestrator_graph import node_orchestrator_review

        state = _make_realistic_state()
        result = node_orchestrator_review(state)
        parsed = json.loads(result["final_report"])

        required = [
            "patient_summary",
            "imaging_assessment",
            "primary_tumor_assessment",
            "molecular_profile",
            "surgical_assessment",
            "radiation_plan",
            "systemic_therapy_recommendation",
            "mdt_consensus",
            "follow_up_protocol",
        ]
        missing = [m for m in required if m not in parsed]
        assert not missing, f"Missing modules: {missing}"

    def test_claim_citations_forwarded(self):
        """claim_citations must be non-empty when SA outputs contain citations."""
        _skip_if_not_configured()
        from core.v9_orchestrator_graph import node_orchestrator_review

        state = _make_realistic_state()
        result = node_orchestrator_review(state)
        parsed = json.loads(result["final_report"])

        citations = parsed.get("claim_citations", [])
        assert len(citations) > 0, (
            "claim_citations is empty despite SA outputs containing 3 citations. "
            "Deterministic reinsertion may have failed."
        )

    def test_messages_output_contains_ai_message(self):
        """messages output must contain exactly one AIMessage from orchestrator."""
        _skip_if_not_configured()
        from core.v9_orchestrator_graph import node_orchestrator_review
        from langchain_core.messages import AIMessage

        state = _make_realistic_state()
        result = node_orchestrator_review(state)

        assert "messages" in result
        assert len(result["messages"]) == 1
        msg = result["messages"][0]
        assert isinstance(msg, AIMessage)
        assert getattr(msg, "name", None) == "orchestrator"

    def test_no_dissenting_opinions_when_no_escalated_conflicts(self):
        """dissenting_opinions must be null when no conflict is escalated."""
        _skip_if_not_configured()
        from core.v9_orchestrator_graph import node_orchestrator_review

        state = _make_realistic_state()  # conflict_records is empty
        result = node_orchestrator_review(state)
        parsed = json.loads(result["final_report"])

        # dissenting_opinions should be null (None) or absent when no escalations
        dissenting = parsed.get("dissenting_opinions")
        # We accept None or an explicit "no dissent" string — not a fabricated one
        # The key assertion: if no escalated conflicts, dissenting_opinions should be null
        assert dissenting is None or dissenting == "", (
            f"Expected null dissenting_opinions with no escalated conflicts, got: {dissenting!r}"
        )

    def test_report_json_contains_known_clinical_terms(self):
        """Report should reference terms present in the SA outputs (NSCLC, osimertinib, SRS)."""
        _skip_if_not_configured()
        from core.v9_orchestrator_graph import node_orchestrator_review

        state = _make_realistic_state()
        result = node_orchestrator_review(state)
        report_lower = result["final_report"].lower()

        # At least one of these should appear — synthesis should draw from SA content
        clinical_terms = ["nsclc", "osimertinib", "srs", "egfr", "brain metastas"]
        found = [t for t in clinical_terms if t in report_lower]
        assert found, (
            f"None of the expected clinical terms {clinical_terms} found in report. "
            "Orchestrator may not be synthesising SA content."
        )
