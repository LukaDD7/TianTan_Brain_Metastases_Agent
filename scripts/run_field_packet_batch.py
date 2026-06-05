#!/usr/bin/env python3
"""Run V9 graph over leakage-controlled field-packet inputs.

The script defaults to dry-run so batch evaluation cannot accidentally consume
API budget. Use --execute to run cases serially and write per-case logs under
workspace/traces/batch_runs/.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TRACE_ROOT = REPO_ROOT / "workspace" / "traces" / "batch_runs"


def _case_sort_key(path: Path) -> tuple[int, str]:
    name = path.name
    marker = "case_Case"
    if marker in name:
        rest = name.split(marker, 1)[1]
        number = ""
        for ch in rest:
            if ch.isdigit():
                number += ch
            else:
                break
        if number:
            return int(number), name
    return 10**9, name


def _collect_cases(input_dir: Path, case_filter: list[str] | None, limit: int | None) -> list[Path]:
    if not input_dir.is_dir():
        raise FileNotFoundError(f"input directory not found: {input_dir}")
    cases = sorted(input_dir.glob("case_*_patient_*_input.txt"), key=_case_sort_key)
    if case_filter:
        needles = set(case_filter)
        cases = [
            path for path in cases
            if path.stem in needles or path.name in needles or any(token in path.name for token in needles)
        ]
    if limit is not None:
        cases = cases[:limit]
    return cases


def _run_case(python_bin: str, case_path: Path, run_dir: Path) -> dict:
    rel_case = case_path.relative_to(REPO_ROOT)
    cmd = [
        python_bin,
        str(REPO_ROOT / "core" / "v9_orchestrator_graph.py"),
        "-f",
        str(rel_case),
    ]
    env = os.environ.copy()
    env["PYTHONPATH"] = "."
    start = dt.datetime.now(dt.timezone.utc)
    proc = subprocess.run(
        cmd,
        cwd=REPO_ROOT,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    end = dt.datetime.now(dt.timezone.utc)
    log_path = run_dir / f"{case_path.stem}.log"
    log_path.write_text(proc.stdout, encoding="utf-8")
    return {
        "case_file": str(rel_case),
        "returncode": proc.returncode,
        "started_at_utc": start.isoformat(),
        "ended_at_utc": end.isoformat(),
        "duration_seconds": round((end - start).total_seconds(), 2),
        "log_path": str(log_path.relative_to(REPO_ROOT)),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Batch-run V9 MDT graph over field-packet inputs.")
    parser.add_argument(
        "--input-dir",
        default="patient_input/demo_set_a_field_packets",
        help="Field-packet input directory. Defaults to demo_set_a_field_packets.",
    )
    parser.add_argument(
        "--case",
        action="append",
        help="Run only matching case filename/stem/token. Can be repeated.",
    )
    parser.add_argument("--limit", type=int, help="Run/list only the first N cases after sorting.")
    parser.add_argument(
        "--python",
        default=sys.executable,
        help="Python interpreter to call core/v9_orchestrator_graph.py.",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Actually run cases. Without this flag the script prints a dry-run plan only.",
    )
    parser.add_argument(
        "--run-dir",
        help="Output directory for logs/summary. Defaults to workspace/traces/batch_runs/<timestamp>.",
    )
    args = parser.parse_args()

    input_dir = (REPO_ROOT / args.input_dir).resolve()
    cases = _collect_cases(input_dir, args.case, args.limit)
    if not cases:
        print(f"No cases found in {input_dir}")
        return 2

    print(f"Input directory: {input_dir.relative_to(REPO_ROOT)}")
    print(f"Cases: {len(cases)}")
    for path in cases:
        print(f"  - {path.relative_to(REPO_ROOT)}")

    if not args.execute:
        print("\nDry run only. Add --execute to run the graph serially.")
        return 0

    if args.run_dir:
        run_dir = (REPO_ROOT / args.run_dir).resolve()
    else:
        stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        run_dir = DEFAULT_TRACE_ROOT / stamp
    run_dir.mkdir(parents=True, exist_ok=True)

    summary = {
        "input_dir": str(input_dir.relative_to(REPO_ROOT)),
        "python": args.python,
        "run_dir": str(run_dir.relative_to(REPO_ROOT)),
        "cases": [],
    }
    for idx, case_path in enumerate(cases, start=1):
        print(f"\n[{idx}/{len(cases)}] Running {case_path.name}")
        result = _run_case(args.python, case_path, run_dir)
        summary["cases"].append(result)
        print(
            f"  returncode={result['returncode']} "
            f"duration={result['duration_seconds']}s "
            f"log={result['log_path']}"
        )

    summary_path = run_dir / "summary.json"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    failures = [case for case in summary["cases"] if case["returncode"] != 0]
    print(f"\nSummary: {summary_path.relative_to(REPO_ROOT)}")
    print(f"Failures: {len(failures)}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
