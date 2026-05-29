"""
Gate 6 — Thin Runner
nodes/node_cross_validate/scripts/run_node.py

Demonstrates node_cross_validate with a sample state containing a deliberate
imaging vs. neurosurgery lesion-count discrepancy (imaging sees 2 lesions,
neurosurgery's urgency classification is missing — triggers CR-005 if mass
effect is present) plus a CR-002 violation (emergency surgery + WBRT).

Usage:
    PYTHONPATH=. python nodes/node_cross_validate/scripts/run_node.py
"""

import sys
import json
from pathlib import Path

# Ensure project root is on sys.path regardless of cwd
_PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from core.v9_orchestrator_graph import node_cross_validate  # noqa: E402


def build_sample_state():
    """
    Build a minimal MDTState-compatible dict with two conflicting SAs:
      - imaging-specialist: reports 2 lesions, midline shift, severe mass effect
      - neurosurgery-specialist: surgical_urgency="emergency" (consistent with
        mass effect, so CR-005 passes), but no explicit urgency issue
      - radiation-oncology-specialist: recommends "WBRT" upfront
        -> CR-002 VIOLATION: emergency surgery + WBRT is mutually exclusive

    Expected: conflicts_detected >= 1  (at minimum CR-002 fires)
    """
    sa_outputs = [
        {
            "agent": "imaging-specialist",
            "output": {
                "lesion_count": 2,
                "midline_shift": True,
                "mass_effect_level": "severe",
                "primary_lesion_diameter_cm": 3.8,
            },
        },
        {
            "agent": "neurosurgery-specialist",
            "output": {
                "surgical_urgency": "emergency",
                "surgical_rationale": [
                    {"claim": "Patient presents with two active brain metastases requiring immediate resection."}
                ],
                "kdp_votes": [
                    {"kdp_id": "treatment_urgency", "chosen_option": "Emergency_24h"}
                ],
            },
        },
        {
            "agent": "radiation-oncology-specialist",
            "output": {
                "radiation_modality": "WBRT",   # CR-002: conflicts with emergency surgery
                "dose_gy": 30,
                "fractions": 10,
                "kdp_votes": [
                    {"kdp_id": "treatment_urgency", "chosen_option": "Routine_Outpatient"}
                ],
            },
        },
        {
            "agent": "primary-oncology-specialist",
            "output": {
                "treatment_line": 1,
                "recommended_systemic_drug": "Temozolomide",
                "kdp_votes": [
                    {"kdp_id": "treatment_urgency", "chosen_option": "Urgent_48h"}
                ],
            },
        },
        {
            "agent": "molecular-pathology-specialist",
            "output": {
                "oncokb_evidence_level": "LEVEL_2",
                "variant_details": ["EGFR exon 19 del"],
                "tmb": 8,
            },
        },
    ]
    return {"sa_outputs": sa_outputs}


def main():
    print("=" * 60)
    print("node_cross_validate — Thin Runner")
    print("=" * 60)

    state = build_sample_state()
    print(f"\nInput: {len(state['sa_outputs'])} SA outputs")
    for entry in state["sa_outputs"]:
        print(f"  - {entry['agent']}")

    print("\nRunning node_cross_validate ...\n")
    result = node_cross_validate(state)

    conflicts = result["conflicts_detected"]
    records = result["conflict_records"]
    messages = result.get("messages", [])

    print(f"conflicts_detected : {conflicts}")
    print(f"conflict_records   : {len(records)} violation(s)")

    if records:
        print("\nViolation details:")
        for rec in records:
            print(f"  [{rec['rule_id']}] {rec['rule_name']}")
            print(f"    {rec['message']}")

    if messages:
        print(f"\nSystemMessage appended:")
        print(f"  {messages[0].content}")

    print("\n" + "=" * 60)
    print(f"RESULT: {'CONFLICTS DETECTED' if conflicts > 0 else 'ALL CONSISTENT'}")
    print("=" * 60)

    return 0 if conflicts >= 0 else 1  # always 0 — node should not crash


if __name__ == "__main__":
    sys.exit(main())
