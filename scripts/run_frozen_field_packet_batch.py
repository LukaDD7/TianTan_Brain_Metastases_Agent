#!/usr/bin/env python3
"""Run independent clinical cases against one frozen, clean source snapshot.

Dry-run by default. Every case receives a new thread, SQLite DB and trace root.
This runner does not resume, retry or overwrite a case: transport failures stay
visible rather than becoming repeated attempts to obtain a green quality gate.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from core.evidence_policy import build_fingerprint
from skills.full_pdf_evidence.scripts.runtime import resolve_profile


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CASES = (17, 19, 20, 21, 24, 28, 33, 38, 43, 45)
RUN_ARGUMENTS = (
    "--pharmacy-review-v1",
    "--evidence-reliability", "v1",
    "--evidence-profile", "doctor-full-v1",
    "--knowledge-cutoff", "2026-10-20",
    "--brain-model", "boyue/deepseek-v4-pro-0813",
    "--sa-model", "boyue/deepseek-v4-pro-0813",
)


def case_path(number: int) -> Path:
    matches = list((ROOT / "patient_input").glob(
        f"*_field_packets/case_Case{number}_patient_*_input.txt"))
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one independent input for Case{number}; found {len(matches)}")
    return matches[0]


def source_receipt() -> dict:
    commit = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    changed = subprocess.check_output(
        ["git", "status", "--porcelain", "--untracked-files=no"],
        cwd=ROOT, text=True)
    changed_rows = changed.splitlines()
    hashes = build_fingerprint(ROOT)
    return {
        "git_commit": commit,
        "tracked_working_tree_clean": not changed_rows,
        "tracked_changes": changed_rows,
        "source_hashes": hashes,
        "working_tree_fingerprint": hashlib.sha256(json.dumps(
            hashes, sort_keys=True).encode()).hexdigest(),
    }


def command_for(python: str, case: Path, run_dir: Path, number: int, thread: str) -> list[str]:
    case_dir = run_dir / f"case{number}"
    return [
        python, str(ROOT / "core" / "v9_orchestrator_graph.py"),
        "--file", str(case.relative_to(ROOT)),
        "--db", str(case_dir / "session.db"),
        "--thread", thread,
        "--trace-dir", str(case_dir / "traces"),
        *RUN_ARGUMENTS,
    ]


def run_case(python: str, case: Path, run_dir: Path, number: int,
             batch_id: str, timeout_seconds: float) -> dict:
    case_dir = run_dir / f"case{number}"
    case_dir.mkdir()
    thread = f"{batch_id}-case{number}-r1"
    command = command_for(python, case, run_dir, number, thread)
    started = dt.datetime.now(dt.timezone.utc)
    env = {**os.environ, "PYTHONPATH": str(ROOT), "PYTHONUNBUFFERED": "1"}
    timed_out = False
    with (case_dir / "run.log").open("w", encoding="utf-8") as log:
        # A separate process session lets timeout stop the whole CLI process group.
        process = subprocess.Popen(
            command, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
            start_new_session=True)
        try:
            # subprocess.wait uses CLOCK_MONOTONIC, which pauses during macOS
            # sleep. A deadline computed from UTC makes sleep time count too:
            # resume waiting only for the remainder, never a fresh two hours.
            deadline = started.timestamp() + timeout_seconds
            monotonic_deadline = time.monotonic() + timeout_seconds
            while True:
                # Sleep pauses monotonic time; wall-clock rollback must not extend it.
                remaining = min(
                    deadline - dt.datetime.now(dt.timezone.utc).timestamp(),
                    monotonic_deadline - time.monotonic(),
                )
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(command, timeout_seconds)
                returncode = process.wait(timeout=remaining)
                break
        except subprocess.TimeoutExpired:
            timed_out = True
            print(f"  Wall-clock timeout after {timeout_seconds}s; stopping case process group", flush=True)
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
            returncode = process.returncode
    ended = dt.datetime.now(dt.timezone.utc)
    return {
        "case": number,
        "input_file": str(case.relative_to(ROOT)),
        "input_sha256": hashlib.sha256(case.read_bytes()).hexdigest(),
        "thread_id": thread,
        "command": command,
        "database": str(case_dir / "session.db"),
        "trace_dir": str(case_dir / "traces"),
        "log": str(case_dir / "run.log"),
        "started_at_utc": started.isoformat(),
        "ended_at_utc": ended.isoformat(),
        "duration_seconds": round((ended - started).total_seconds(), 2),
        "returncode": returncode,
        "timed_out": timed_out,
        "execution_status": "timeout" if timed_out else "process_exited",
        "clinical_quality_validated": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", required=True,
                        help="New output directory; existing directories are never reused")
    parser.add_argument("--batch-id", required=True)
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--case", action="append", type=int, default=[])
    parser.add_argument("--timeout-seconds", type=float, default=7200)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    if args.timeout_seconds <= 0:
        parser.error("--timeout-seconds must be positive")
    selected = args.case or list(DEFAULT_CASES)
    if len(selected) != len(set(selected)):
        parser.error("Duplicate --case selection")
    run_dir = (ROOT / args.run_dir).resolve()
    if run_dir.exists():
        parser.error("Run directory already exists; preserve it and choose a new directory")
    cases = [(number, case_path(number)) for number in selected]
    receipt = {
        "batch_version": "1.0.0",
        "batch_id": args.batch_id,
        "created_at_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "dry_run": not args.execute,
        "source": source_receipt(),
        "model_routes": None,
        "run_arguments": list(RUN_ARGUMENTS),
        "timeout_seconds": args.timeout_seconds,
        "independent_case_per_thread": True,
        "retries": 0,
        "cases": [],
    }
    for number, case in cases:
        thread = f"{args.batch_id}-case{number}-r1"
        receipt["cases"].append({
            "case": number, "input_file": str(case.relative_to(ROOT)),
            "input_sha256": hashlib.sha256(case.read_bytes()).hexdigest(),
            "thread_id": thread,
            "command": command_for(args.python, case, run_dir, number, thread),
            "execution_status": "planned" if not args.execute else "not_started",
        })
    if not args.execute:
        print(json.dumps(receipt, ensure_ascii=False, indent=2))
        return 0

    if not receipt["source"]["tracked_working_tree_clean"]:
        parser.error("Tracked working tree is not clean; commit the intended freeze first")
    manifests, profile = resolve_profile("doctor-full-v1", ())
    receipt["resolved_evidence_profile"] = profile
    receipt["resolved_evidence_manifests"] = manifests
    # Import after the clean check so a dry-run never resolves provider credentials.
    import config
    from utils.llm_factory import brain_transport_settings, model_route_snapshot
    if not config.BRAIN_API_KEY or not config.SUBAGENT_API_KEY:
        parser.error("Missing configured brain/specialist model credentials")
    receipt["model_routes"] = model_route_snapshot()
    receipt["brain_transport"] = brain_transport_settings()
    run_dir.mkdir(parents=True)
    receipt_path = run_dir / "receipt.json"
    receipt_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")

    results = []
    for index, (number, case) in enumerate(cases, start=1):
        print(f"[{index}/{len(cases)}] Case{number}: new isolated session", flush=True)
        result = run_case(args.python, case, run_dir, number,
                          args.batch_id, args.timeout_seconds)
        results.append(result)
        receipt["cases"][index - 1] = result
        receipt_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"  returncode={result['returncode']} timed_out={result['timed_out']} "
              f"duration={result['duration_seconds']}s log={result['log']}", flush=True)
    print(f"Frozen batch process receipt: {receipt_path}")
    return int(any(item["returncode"] != 0 or item["timed_out"] for item in results))


if __name__ == "__main__":
    raise SystemExit(main())
