"""
Thin wrapper to run node_evidence_audit outside the graph for testing.

Usage:
    PYTHONPATH=<project_root> python run_node.py --final-report "..." --patient-text "..."
"""
import argparse, json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[4]))
from core.v9_orchestrator_graph import node_evidence_audit

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--final-report", required=True)
    parser.add_argument("--patient-text", default="")
    args = parser.parse_args()
    result = node_evidence_audit({
        "final_report": args.final_report,
        "patient_input": args.patient_text,
        "messages": [],
    })
    print(json.dumps({k: v for k, v in result.items() if k != "messages"}, indent=2, ensure_ascii=False))

if __name__ == "__main__":
    main()
