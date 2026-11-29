"""
contracts/input.py — node_evidence_audit

Input contract: what this node reads from MDTState.
"""
from dataclasses import dataclass


@dataclass
class EvidenceAuditInput:
    """
    Slice of MDTState consumed by node_evidence_audit.

    final_report:
        JSON string produced by node_orchestrator_review via
        with_structured_output(MDTFinalReport). Contains executive_summary,
        treatment_plan, confidence_assessment, follow_up_actions and related
        fields. The evidence-auditor SA checks all cited claims within this text.

    patient_input:
        The original patient record string (set at graph entry in MDTState).
        Passed to the auditor so it can verify citations are relevant to
        this specific patient's context.
    """
    final_report: str = ""
    patient_input: str = ""
