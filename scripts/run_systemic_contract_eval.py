"""Prepare/run the 15 independent cases for the D-doctor-only coverage arm.

Dry-run by default. This is NOT an implementation of the A-D ablation study:
that study still requires separate frozen baseline builds, label snapshots and
pre-registered physician judgments. This runner never scores clinical quality.
"""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from core.evidence_policy import build_fingerprint, validate_context

ROOT = Path(__file__).resolve().parents[1]
CASE_SPECS = [("Set-2", n, "primary") for n in [16, 17, 18, 19, 20, 21, 28, 37]] + [
    ("Set-1", n, "primary") for n in [4, 8, 10]] + [
    ("Set-2", n, "supplemental") for n in [34, 46]] + [
    ("Set-1", n, "supplemental") for n in [3, 9]]
RUBRIC = ["patient_applicability", "current_regimen_and_prior_failure", "continue_hold_switch_logic",
          "toxicity_support_and_monitoring", "alternatives_and_rejections", "reassessment_and_exit", "patient_preferences"]


def prepare(root: Path, manifest: Path, cutoff: str, selected: list[str] | None, repeats: int) -> dict:
    context = validate_context({"systemic_contract_v2": True, "contract_version": "1.0.0-rc.1",
        "evidence_policy": "doctor_collection_only", "manifest_paths": [str(manifest)], "knowledge_cutoff": cutoff})
    cases = []
    for dataset, number, role in CASE_SPECS:
        case_id = f"{dataset}:Case{number}"
        if selected and case_id not in selected:
            continue
        paths = list((root / "patient_input" / f"{dataset}_field_packets").glob(f"case_Case{number}_patient_*_input.txt"))
        if len(paths) != 1:
            raise ValueError(f"Expected one independent input for {case_id}; found {len(paths)}")
        cases.append({"case_id": case_id, "role": role, "input_path": str(paths[0]),
                      "input_sha256": hashlib.sha256(paths[0].read_bytes()).hexdigest(),
                      "clinical_as_of": None, "patient_visit_label": "independent_case"})
    if selected and {c["case_id"] for c in cases} != set(selected):
        raise ValueError("Unknown case selection; use e.g. Set-1:Case8")
    return {"experiment_version": "1.0.0", "arm": "D-doctor-only", "repeats": repeats,
            "created_at": datetime.now(timezone.utc).isoformat(), "context": context,
            "source_hashes": build_fingerprint(root), "cases": cases,
            "model_actual_ids": None, "clinical_quality_validated": False,
            "rubric": {"items": RUBRIC, "scores": [0, 1, 2, "N/A"],
                       "physician_gold_status": "pending_pre_registration", "blind_review_status": "not_started"},
            "ablation_study_status": "A-D requires separate frozen builds and common fixed label snapshots; do not compare historical online reports as a causal baseline"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=ROOT / "workspace/references/doctor_brain_metastasis_20261007/runtime_manifest.json")
    parser.add_argument("--output", type=Path, default=ROOT / "workspace/traces/systemic_contract_rc1/evaluation_plan")
    parser.add_argument("--knowledge-cutoff", default="2026-10-17")
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--repeats", type=int, choices=range(1, 4), default=1)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    plan = prepare(ROOT, args.manifest.resolve(), args.knowledge_cutoff, args.case, args.repeats)
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    target = output / "experiment_plan.json"
    if target.exists():
        raise ValueError("Output already has a plan; choose a new directory to preserve prior runs")
    target.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n")
    rubric = [{"case_id": case["case_id"], "necessary_decisions": [], "prohibited_errors": [], "gold_passages": [],
               "physician_reviewer": None, "scores": {x: None for x in RUBRIC}, "new_serious_errors": [],
               "review_status": "not_reviewed"} for case in plan["cases"]]
    (output / "physician_review_template.json").write_text(json.dumps(rubric, ensure_ascii=False, indent=2) + "\n")
    receipt = {"dry_run": not args.execute, "case_count": len(plan["cases"]), "repeats": args.repeats,
               "new_mdt_reports_completed": 0, "runs": []}
    if args.execute:
        import config
        if not config.SUBAGENT_API_KEY or not config.BRAIN_API_KEY:
            receipt["execution_status"] = "blocked_missing_model_credentials"
        else:
            for case in plan["cases"]:
                for repeat in range(args.repeats):
                    run_id = case["case_id"].replace(":", "_") + f"_r{repeat+1}"
                    run = output / run_id
                    run.mkdir()
                    cmd = [sys.executable, "core/v9_orchestrator_graph.py", "--file", case["input_path"],
                           "--db", "none", "--thread", run_id, "--trace-dir", str(run), "--systemic-contract-v2",
                           "--evidence-policy", "doctor_collection_only", "--evidence-manifest", str(args.manifest.resolve()),
                           "--knowledge-cutoff", args.knowledge_cutoff]
                    with (run / "run.log").open("w") as log:
                        result = subprocess.run(cmd, cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)}, stdout=log, stderr=subprocess.STDOUT)
                    # Exit zero does not imply a clinically validated or even
                    # fully completed report; preserve the distinction.
                    report_path = run / run_id / "report.json"
                    status = "no_report"
                    if report_path.exists():
                        report = json.loads(report_path.read_text())
                        status = report.get("report_metadata", {}).get("completion_status", "unknown")
                        receipt["new_mdt_reports_completed"] += 1
                    receipt["runs"].append({"run_id": run_id, "exit_code": result.returncode,
                                            "log": str(run / "run.log"), "completion_status": status,
                                            "clinical_quality_validated": False})
                    if result.returncode:
                        receipt["execution_status"] = "stopped_on_runtime_failure"
                        break
                if receipt.get("execution_status") == "stopped_on_runtime_failure":
                    break
    (output / "receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(receipt, ensure_ascii=False))


if __name__ == "__main__":
    main()
