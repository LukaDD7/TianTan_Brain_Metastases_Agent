"""
contracts/input.py — node_conflict_calculate

Input contract: what this node reads from MDTState.
"""
from typing import Any, Dict, List
from dataclasses import dataclass, field


@dataclass
class ConflictCalculatorInput:
    """
    Slice of MDTState consumed by node_conflict_calculate.

    Each entry in sa_outputs must have the shape:
        {
            "agent": str,           # e.g. "imaging-specialist"
            "output": {
                "kdp_votes": [      # optional — absent entries are skipped
                    {
                        "kdp_id": str,        # one of the 5 standard KDPs
                        "chosen_option": str  # e.g. "SRS", "No_Surgery"
                    },
                    ...
                ],
                ...                 # other output fields ignored by this node
            }
        }
    """
    sa_outputs: List[Dict[str, Any]] = field(default_factory=list)
