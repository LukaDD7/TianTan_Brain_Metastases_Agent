#!/usr/bin/env python
"""Thin runner for node_orchestrator_review.

Usage:
    PYTHONPATH=. python nodes/node_orchestrator_review/scripts/run_node.py
    PYTHONPATH=. python nodes/node_orchestrator_review/scripts/run_node.py --patient-file patients_folder/example.json

The script builds a minimal MDTState with dummy SA outputs (or loads from
--patient-file if supplied), invokes node_orchestrator_review, and prints
the final_report JSON to stdout.

Requires:
    - conda env: tiantan_mac
    - AZURE_OPENAI_API_KEY and related env vars configured in the environment
"""

import argparse
import json
import sys
import os

# Ensure project root is on the path when run directly
_project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

from langchain_core.messages import HumanMessage, AIMessage, SystemMessage


# ---------------------------------------------------------------------------
# Dummy state factories
# ---------------------------------------------------------------------------

def _make_dummy_sa_outputs() -> list:
    """Return minimal sa_outputs with two SAs and sample citations."""
    return [
        {
            "agent": "imaging-specialist",
            "output": {
                "lesion_count": 2,
                "max_diameter_cm": 2.3,
                "mass_effect": "mild",
                "key_imaging_findings": "Two supratentorial metastases; mild perilesional oedema.",
                "imaging_citations": [
                    {
                        "claim": "SRS preferred for 1-4 brain metastases ≤3 cm.",
                        "citation": "PMID:29145322",
                        "evidence_level": "Level 1",
                        "verified": True,
                    }
                ],
            },
        },
        {
            "agent": "primary-oncology",
            "output": {
                "primary_diagnosis": "NSCLC adenocarcinoma, EGFR exon 19 del",
                "systemic_control": "Partial response on osimertinib",
                "oncology_citations": [
                    {
                        "claim": "Osimertinib has CNS penetrance supporting intracranial control.",
                        "citation": "PMID:31566091",
                        "evidence_level": "Level 2",
                        "verified": True,
                    }
                ],
            },
        },
    ]


def _make_dummy_messages(sa_outputs: list) -> list:
    """Build a minimal messages list mirroring graph state after Phase 1."""
    msgs = [
        HumanMessage(
            content="Patient: 58F NSCLC EGFR+ with 2 brain metastases. KPS 80.",
            name="triage",
        ),
        AIMessage(
            content=(
                "Imaging SA: Two supratentorial metastases (max 2.3 cm), mild oedema. "
                "SRS candidate."
            ),
            name="imaging-specialist",
        ),
        AIMessage(
            content=(
                "Primary Oncology SA: EGFR exon 19 del. Partial response on osimertinib. "
                "Systemic therapy continuation recommended alongside SRS."
            ),
            name="primary-oncology",
        ),
        SystemMessage(
            content="[Phase 1.6 - Structured Debate] 0 resolved, 0 escalated after ≤2 rounds.",
        ),
    ]
    return msgs


def _make_dummy_conflict_records() -> list:
    """Return an empty conflict list (no escalations in this demo)."""
    return []


def _build_state_from_file(patient_file: str) -> dict:
    """Load a pre-built state dict from a JSON file."""
    with open(patient_file, "r", encoding="utf-8") as fh:
        raw = json.load(fh)
    # Reconstruct message objects if stored as dicts
    messages = []
    for m in raw.get("messages", []):
        role = m.get("role", "human")
        content = m.get("content", "")
        name = m.get("name")
        if role == "human":
            messages.append(HumanMessage(content=content, name=name) if name else HumanMessage(content=content))
        elif role == "ai":
            messages.append(AIMessage(content=content, name=name) if name else AIMessage(content=content))
        else:
            messages.append(SystemMessage(content=content))
    raw["messages"] = messages
    return raw


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run node_orchestrator_review with a minimal MDTState."
    )
    parser.add_argument(
        "--patient-file",
        metavar="PATH",
        default=None,
        help="Optional JSON file containing a pre-built MDTState dict.",
    )
    args = parser.parse_args()

    if args.patient_file:
        print(f"Loading state from: {args.patient_file}", file=sys.stderr)
        state = _build_state_from_file(args.patient_file)
    else:
        print("Using built-in dummy MDTState (2 SA outputs).", file=sys.stderr)
        sa_outputs = _make_dummy_sa_outputs()
        state = {
            "messages": _make_dummy_messages(sa_outputs),
            "sa_outputs": sa_outputs,
            "conflict_records": _make_dummy_conflict_records(),
        }

    # Import the node function
    from core.v9_orchestrator_graph import node_orchestrator_review

    print("Invoking node_orchestrator_review...", file=sys.stderr)
    result = node_orchestrator_review(state)

    final_report = result.get("final_report", "")
    print("\n=== final_report ===")
    print(final_report)

    # Validate it parses
    try:
        parsed = json.loads(final_report)
        modules = [
            "patient_summary", "imaging_assessment", "primary_tumor_assessment",
            "molecular_profile", "surgical_assessment", "radiation_plan",
            "systemic_therapy_recommendation", "mdt_consensus", "follow_up_protocol",
        ]
        missing = [m for m in modules if m not in parsed]
        if missing:
            print(f"\nWARNING: Missing modules in report: {missing}", file=sys.stderr)
        else:
            print("\nAll 9 modules present in report.", file=sys.stderr)
        citations = parsed.get("claim_citations", [])
        print(f"claim_citations count: {len(citations)}", file=sys.stderr)
    except json.JSONDecodeError as exc:
        print(f"\nERROR: final_report is not valid JSON: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
