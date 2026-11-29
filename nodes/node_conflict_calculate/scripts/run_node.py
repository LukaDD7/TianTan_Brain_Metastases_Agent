"""
Thin wrapper to run node_conflict_calculate outside the graph for testing.

Usage:
    PYTHONPATH=<project_root> python run_node.py --sa-outputs-json outputs.json
"""
import argparse, json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[4]))
from core.v9_orchestrator_graph import node_conflict_calculate

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sa-outputs-json", required=True)
    args = parser.parse_args()
    sa_outputs = json.loads(Path(args.sa_outputs_json).read_text())
    result = node_conflict_calculate({"sa_outputs": sa_outputs, "messages": []})
    print(json.dumps({k: v for k, v in result.items() if k != "messages"}, indent=2))

if __name__ == "__main__":
    main()
