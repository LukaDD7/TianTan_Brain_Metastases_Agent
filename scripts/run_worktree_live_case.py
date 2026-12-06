"""Run one real case with explicit worktree provenance and no auto-resume."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys

from core.evidence_policy import build_fingerprint


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", type=int, required=True)
    parser.add_argument("--input", required=True)
    parser.add_argument("--run-dir", required=True)
    parser.add_argument("--thread-id", required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    run_dir = (root / args.run_dir).resolve()
    if run_dir.exists():
        parser.error("Run directory already exists; choose a new directory")
    run_dir.mkdir(parents=True)
    patient = root / args.input
    input_hash = hashlib.sha256(patient.read_bytes()).hexdigest()
    hashes = build_fingerprint(root)
    receipt = {
        "batch_version": "worktree-live-1.0.0",
        "thread_id": args.thread_id,
        "case": args.case,
        "input_file": args.input,
        "input_sha256": input_hash,
        "git_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip(),
        "tracked_working_tree_clean": False,
        "source_hashes": hashes,
        "working_tree_fingerprint": hashlib.sha256(json.dumps(
            hashes, sort_keys=True).encode()).hexdigest(),
        "reviewed_frozen_run": False,
        "independent_thread_database_trace": True,
        "automatic_case_retries": 0,
        "started_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    command = [
        sys.executable, str(root / "core" / "v9_orchestrator_graph.py"),
        "--file", args.input, "--db", str(run_dir / "session.db"),
        "--thread", args.thread_id, "--trace-dir", str(run_dir / "traces"),
        "--pharmacy-review-v1", "--evidence-reliability", "v1",
        "--evidence-profile", "doctor-full-v1", "--knowledge-cutoff", "2026-10-20",
        "--brain-model", "boyue/deepseek-v4-pro-0813",
        "--sa-model", "boyue/deepseek-v4-pro-0813",
    ]
    receipt["command"] = command
    (run_dir / "receipt.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    with (run_dir / "run.log").open("w", encoding="utf-8") as log:
        process = subprocess.Popen(command, cwd=root, stdout=log, stderr=subprocess.STDOUT)
        code = process.wait()
    receipt["returncode"] = code
    receipt["ended_at_utc"] = datetime.now(timezone.utc).isoformat()
    receipt["execution_status"] = "process_exited"
    receipt["clinical_quality_validated"] = False
    (run_dir / "receipt.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    print(json.dumps({"run_dir": str(run_dir), "returncode": code,
                      "receipt": str(run_dir / "receipt.json")}, indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
