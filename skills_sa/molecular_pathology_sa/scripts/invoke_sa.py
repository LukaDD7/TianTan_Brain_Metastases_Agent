"""
Thin CLI wrapper — invoke this SA outside the LangGraph orchestrator.
Used for smoke-testing and manual validation.

Usage:
    PYTHONPATH=<project_root> python invoke_sa.py --patient-text "..." [--pdf-path ...]
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from core.sa_configs import get_sa_config

try:
    from deepagents import create_deep_agent
    _DEEPAGENTS_AVAILABLE = True
except ImportError:
    _DEEPAGENTS_AVAILABLE = False

from langchain_core.messages import HumanMessage


def invoke(patient_text: str) -> dict:
    """Invoke the SA and return the structured output dict."""
    sa_config = get_sa_config("molecular-pathology-specialist" if "molecular_pathology_sa" != "evidence_auditor_sa" else "evidence-auditor")
    if _DEEPAGENTS_AVAILABLE:
        agent = create_deep_agent(**sa_config)
        response = agent.invoke({"messages": [HumanMessage(content=patient_text)]})
        last = response["messages"][-1]
        if hasattr(last, "tool_calls") and last.tool_calls:
            for tc in last.tool_calls:
                if "Output" in tc.get("name", ""):
                    return tc["args"]
        return {"raw_text": getattr(last, "content", str(last))}
    raise RuntimeError("deepagents not installed — cannot invoke SA directly")


def main():
    parser = argparse.ArgumentParser(description="Invoke molecular_pathology_sa SA")
    parser.add_argument("--patient-text", required=True)
    args = parser.parse_args()
    result = invoke(args.patient_text)
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
