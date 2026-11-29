"""
contracts/input.py — phase3_gates

Input contract: what the three gate nodes read from MDTState.
Each gate reads a subset of these fields.
"""
from typing import Any, Dict, List, Optional
from dataclasses import dataclass, field


@dataclass
class Phase3GatesInput:
    """
    MDTState fields consumed by the three gate nodes.

    node_gate_1 reads:
        egr_score: float — Evidence Grading Rate from node_evidence_audit

    node_gate_2 reads:
        final_report: str — JSON string of MDT report, must contain:
            executive_summary, treatment_plan, confidence_assessment,
            follow_up_actions

    node_gate_3 reads:
        final_report: str — passed to run_safety_check as report_text
        sa_outputs: List[Dict] — passed to run_safety_check for context
    """
    egr_score: Optional[float] = None
    audit_passed: Optional[bool] = None
    final_report: Optional[str] = None
    sa_outputs: List[Dict[str, Any]] = field(default_factory=list)
