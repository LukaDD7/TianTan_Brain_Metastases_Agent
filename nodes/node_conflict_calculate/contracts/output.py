"""
contracts/output.py — node_conflict_calculate

Output contract: what this node writes to MDTState.
"""
from typing import Dict
from dataclasses import dataclass, field


@dataclass
class ConflictCalculatorOutput:
    """
    State fields written by node_conflict_calculate.

    kendall_w_approx:
        Approximation of Kendall's W for categorical KDP votes.
        Computed as the mean of per-KDP agreement rates.
        Range: [0.0, 1.0] where 1.0 = perfect agreement.
        Note: true Kendall's W applies to ordinal rankings; this is an
        acknowledged approximation for clinical categorical variables.

    pairwise_kappa:
        Mean Cohen's kappa across all agent pairs computed over the
        5 standard KDPs, ignoring "Not_Applicable" abstentions.
        Range: [-1.0, 1.0] where 1.0 = perfect agreement.

    per_kdp_agreement:
        Per-KDP agreement rate dict, e.g.:
        {"local_therapy_modality": 1.0, "surgery_indication": 0.75, ...}
        Not written to MDTState directly, but included in the SystemMessage.
    """
    kendall_w_approx: float = 1.0
    pairwise_kappa: float = 1.0
    per_kdp_agreement: Dict[str, float] = field(default_factory=dict)
