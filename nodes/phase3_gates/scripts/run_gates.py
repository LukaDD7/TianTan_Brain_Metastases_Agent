"""
Thin wrapper to run Phase 3 gates (node_gate_1, node_gate_2, node_gate_3) sequentially.

Usage:
    PYTHONPATH=<project_root> python run_gates.py --final-report-json report.json --egr 0.92
"""
import argparse, json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[4]))
from core.v9_orchestrator_graph import node_gate_1, node_gate_2, node_gate_3

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--final-report-json", required=True)
    parser.add_argument("--egr", type=float, required=True)
    args = parser.parse_args()
    report = Path(args.final_report_json).read_text()
    state = {"final_report": report, "egr_score": args.egr, "sa_outputs": [], "messages": []}
    g1 = node_gate_1(state); state.update(g1)
    print(f"Gate 1: {'PASS' if g1.get('gate_1_passed') else 'FAIL'}")
    if not g1.get("gate_1_passed"):
        return
    g2 = node_gate_2(state); state.update(g2)
    print(f"Gate 2: {'PASS' if g2.get('gate_2_passed') else 'FAIL'}")
    if not g2.get("gate_2_passed"):
        return
    g3 = node_gate_3(state)
    print(f"Gate 3: {'PASS' if g3.get('gate_3_passed') else 'FAIL'}")
    if not g3.get("gate_3_passed"):
        print(f"Critical violations: {g3.get('gate_3_critical_violations')}")

if __name__ == "__main__":
    main()
