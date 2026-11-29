"""
contracts/output.py — node_evidence_audit

Output contract: what this node writes to MDTState.
"""
from typing import Any, Dict, Optional
from dataclasses import dataclass, field


@dataclass
class EvidenceAuditOutput:
    """
    State fields written by node_evidence_audit.

    audit_result:
        Full AuditorOutput dict returned by the evidence-auditor SA.
        Expected keys (not enforced — SA output may vary):
            egr_score: float       — Evidence Grading Rate
            summary: str           — human-readable audit summary
            citations_checked: int — number of claims audited
            citations_supported: int
            unsupported_claims: list[str]

    egr_score:
        Evidence Grading Rate extracted from audit_result["egr_score"].
        Defaults to 0.0 if the key is absent or the SA call fails.
        Range: [0.0, 1.0].

    audit_passed:
        True if egr_score >= 0.85 (EGR_THRESHOLD defined in
        core/v9_orchestrator_graph.py). Consumed by node_gate_1.
    """
    audit_result: Dict[str, Any] = field(default_factory=dict)
    egr_score: float = 0.0
    audit_passed: bool = False
