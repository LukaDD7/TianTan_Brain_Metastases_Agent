"""
contracts/input.py — Evidence Auditor SA Input Contract

Defines what evidence_auditor_sa receives from the MDT orchestrator
during Phase 2 (always after node_orchestrator_review completes).
"""

from pydantic import BaseModel, Field


class AuditInput(BaseModel):
    """Input contract for the evidence_auditor_sa.

    Receives the completed draft MDT report and the original patient record.
    The auditor uses the draft report as the primary audit target and the
    patient record as clinical ground truth for plausibility cross-checks.
    """

    final_report_text: str = Field(
        description=(
            "Draft MDT report text produced by node_orchestrator_review. "
            "This is the primary audit target. The auditor will extract all "
            "clinical claims and their citations from this text, then verify "
            "each sampled citation via tool calls."
        )
    )
    patient_input: str = Field(
        description=(
            "Raw unstructured patient medical record text from MDTState.patient_input. "
            "Provides clinical ground truth for plausibility checks during "
            "support consistency audit (Step 2). Used to detect claims that are "
            "factually inconsistent with the patient's known clinical profile."
        )
    )
