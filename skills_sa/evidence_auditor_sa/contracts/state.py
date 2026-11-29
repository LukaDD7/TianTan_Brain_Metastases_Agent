"""
contracts/state.py — Evidence Auditor SA State Contract

Defines which MDTState fields the evidence_auditor_sa's orchestrator node
reads and writes. This is documentation; the actual state class is
MDTState in core/v9_state.py.
"""

from typing import List, Optional
from pydantic import BaseModel, Field


class EvidenceAuditorStateReads(BaseModel):
    """MDTState fields that the evidence_auditor_sa node reads."""

    final_report: str = Field(
        description=(
            "Draft MDT report text produced by node_orchestrator_review. "
            "Primary audit target. The node passes this as final_report_text "
            "in the AuditInput contract."
        )
    )
    patient_input: str = Field(
        description=(
            "Raw patient record text (authoritative source). "
            "Provides clinical ground truth for plausibility cross-checks "
            "during support consistency audit."
        )
    )


class EvidenceAuditorStateWrites(BaseModel):
    """MDTState fields that the evidence_auditor_sa node writes."""

    audit_result: Optional[dict] = Field(
        description=(
            "Full AuditorOutput JSON dict, written after audit completes. "
            "Contains evidence_grounding_rate, support_consistency_rate, "
            "audit_findings, pass_threshold, and revision_suggestions."
        )
    )
    egr_score: Optional[float] = Field(
        description=(
            "Evidence Grounding Rate scalar: verified_citations / total_sampled_claims. "
            "Extracted from AuditorOutput.evidence_grounding_rate. "
            "Float in [0.0, 1.0]. EGR_THRESHOLD = 0.85 enforced in node_evidence_audit."
        )
    )
    audit_passed: Optional[bool] = Field(
        description=(
            "Final audit gate result. True iff: "
            "(1) egr_score >= 0.85, AND "
            "(2) support_consistency_rate >= 0.85, AND "
            "(3) no fabricated citations detected. "
            "Computed deterministically by node_evidence_audit from AuditorOutput fields."
        )
    )
    messages: List[object] = Field(
        description=(
            "Appended via add_messages reducer. The SA writes one AIMessage "
            "containing the serialised AuditorOutput JSON. "
            'name="evidence-auditor".'
        )
    )
