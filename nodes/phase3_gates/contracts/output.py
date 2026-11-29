"""
contracts/output.py — phase3_gates

Output contract: what the three gate nodes write to MDTState.
"""
from typing import List, Optional
from dataclasses import dataclass, field


@dataclass
class Gate1Output:
    """Written by node_gate_1."""
    gate_1_passed: bool = False


@dataclass
class Gate2Output:
    """Written by node_gate_2."""
    gate_2_passed: bool = False


@dataclass
class Gate3Output:
    """
    Written by node_gate_3.

    gate_3_passed:
        True only when there are zero Critical safety violations.
        Major and minor violations do not block submission.

    gate_3_critical_violations:
        List of rule_id strings for each Critical violation, e.g.:
        ["SI-001", "SI-006"]. Empty list when gate passes.

    safety_audit_json:
        JSON string of the full run_safety_check output dict, including
        all critical_violations, major_violations, minor_violations, and summary.
        Stored for audit trail.
    """
    gate_3_passed: bool = False
    gate_3_critical_violations: List[str] = field(default_factory=list)
    safety_audit_json: Optional[str] = None
