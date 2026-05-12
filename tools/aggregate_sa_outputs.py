"""
tools/aggregate_sa_outputs.py — deterministic SubAgent output aggregator

Builds all_sa_outputs.json from per-agent JSON files already written by
interactive_main.py. This avoids asking the Orchestrator LLM to write files to
$RUN_DIR via write_file, because write_file does not expand shell env vars.

CLI:
    python aggregate_sa_outputs.py --sa-outputs-dir <RUN_DIR>
"""

from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
from typing import Any

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_SANDBOX_ROOT = _PROJECT_ROOT / "workspace" / "sandbox"
_ACTIVE_RUN_DIR_FILE = _SANDBOX_ROOT / "active_run_dir.txt"

_AGENT_SHORT = {
    "imaging-specialist": "imaging-specialist",
    "imaging_specialist": "imaging-specialist",
    "primary-oncology-specialist": "primary-oncology-specialist",
    "primary_oncology_specialist": "primary-oncology-specialist",
    "neurosurgery-specialist": "neurosurgery-specialist",
    "neurosurgery_specialist": "neurosurgery-specialist",
    "radiation-oncology-specialist": "radiation-oncology-specialist",
    "radiation_oncology_specialist": "radiation-oncology-specialist",
    "molecular-pathology-specialist": "molecular-pathology-specialist",
    "molecular_pathology_specialist": "molecular-pathology-specialist",
    "evidence-auditor": "evidence-auditor",
    "triage-gate": "triage-gate",
}


def _infer_agent_from_filename(path: Path) -> str:
    stem = path.stem.lower()
    for key, value in _AGENT_SHORT.items():
        if key in stem or key.replace("-", "_") in stem:
            return value
    match = re.match(r"^(.+?)_seq\d+$", stem)
    if match:
        prefix = match.group(1)
        for key, value in _AGENT_SHORT.items():
            if prefix in key or prefix in key.replace("-", "_"):
                return value
    return "unknown"


def _normalize_agent_name(name: str) -> str:
    return _AGENT_SHORT.get(name, _AGENT_SHORT.get(name.replace("-", "_"), name))


def _load_json(path: Path) -> Any:
    with open(path, encoding="utf-8") as f:
        return json.loads(f.read(), strict=False)


def _merge_loaded_data(
    data: Any,
    source: Path,
    outputs: dict[str, dict],
    sources: list[str],
    warnings: list[str],
) -> None:
    if isinstance(data, list):
        for item in data:
            if not isinstance(item, dict) or "output" not in item:
                continue
            agent = item.get("agent") or item.get("subagent") or item.get("name")
            if agent and isinstance(item["output"], dict):
                outputs[_normalize_agent_name(agent)] = item["output"]
                sources.append(str(source))
        return

    if not isinstance(data, dict):
        return

    if "output" in data and isinstance(data["output"], dict):
        agent = data.get("agent") or data.get("subagent") or data.get("name")
        if agent:
            outputs[_normalize_agent_name(agent)] = data["output"]
            sources.append(str(source))
        return

    # dict of agent_name -> output
    if data and all(isinstance(v, dict) for v in data.values()):
        matched = False
        for agent_name, agent_data in data.items():
            if agent_name in _AGENT_SHORT or agent_name.replace("-", "_") in _AGENT_SHORT:
                outputs[_normalize_agent_name(agent_name)] = agent_data
                matched = True
        if matched:
            sources.append(str(source))
            return

    if "agent_name" in data and isinstance(data.get("agent_name"), str):
        agent = _normalize_agent_name(data["agent_name"])
    else:
        agent = _infer_agent_from_filename(source)

    if agent == "unknown":
        warnings.append(f"{source}: could not infer agent name")
        return

    outputs[agent] = data
    sources.append(str(source))


def aggregate(sa_outputs_dir: Path) -> tuple[dict[str, dict], dict]:
    run_dir = Path(sa_outputs_dir)
    if not run_dir.exists():
        raise FileNotFoundError(f"sa-outputs-dir not found: {run_dir}")

    outputs: dict[str, dict] = {}
    sources: list[str] = []
    warnings: list[str] = []

    scan_paths = [run_dir]
    if (run_dir / "sa_outputs").is_dir():
        scan_paths.insert(0, run_dir / "sa_outputs")

    skip_names = {
        "all_claims.json",
        "aggregation_report.json",
        "votes.json",
        "votes_report.json",
        "audit_instruction.txt",
        "execution_log.jsonl",
    }

    for scan_path in scan_paths:
        for json_file in sorted(scan_path.glob("*.json")):
            if json_file.name in skip_names:
                continue
            if json_file.name.startswith(("NCCN_", "agent_index")):
                continue
            try:
                data = _load_json(json_file)
            except Exception as exc:
                warnings.append(f"{json_file}: JSON parse failed: {exc}")
                continue
            _merge_loaded_data(data, json_file, outputs, sources, warnings)

    report = {
        "agents": sorted(outputs.keys()),
        "total_agents": len(outputs),
        "sources_scanned": sources,
        "warnings": warnings,
    }
    return outputs, report


def _resolve_run_dir(value: str | None) -> Path:
    if value:
        return Path(value).expanduser().resolve()
    env_value = os.environ.get("RUN_DIR")
    if env_value:
        return Path(env_value).expanduser().resolve()
    try:
        marker = _ACTIVE_RUN_DIR_FILE.read_text(encoding="utf-8").strip()
        if marker:
            return Path(marker).expanduser().resolve()
    except OSError:
        pass
    candidates = [p for p in _SANDBOX_ROOT.glob("run_*") if p.is_dir()]
    if candidates:
        candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return candidates[0].resolve()
    return _SANDBOX_ROOT.resolve()


def main() -> None:
    parser = argparse.ArgumentParser(description="Aggregate SubAgent outputs")
    parser.add_argument(
        "--sa-outputs-dir",
        default=None,
        help="case RUN_DIR (default: RUN_DIR env, active_run_dir.txt, or latest run_*)",
    )
    parser.add_argument("--out", default=None, help="default: RUN_DIR/all_sa_outputs.json")
    parser.add_argument(
        "--report-out",
        default=None,
        help="default: same directory as output, all_sa_outputs_report.json",
    )
    args = parser.parse_args()

    run_dir = _resolve_run_dir(args.sa_outputs_dir)
    out_path = Path(args.out).resolve() if args.out else run_dir / "all_sa_outputs.json"
    report_path = (
        Path(args.report_out).resolve()
        if args.report_out
        else out_path.parent / "all_sa_outputs_report.json"
    )

    outputs, report = aggregate(run_dir)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(outputs, f, ensure_ascii=False, indent=2)
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    print(
        f"[aggregate_sa_outputs] Done. {report['total_agents']} agents. "
        f"Output: {out_path}"
    )


if __name__ == "__main__":
    main()
