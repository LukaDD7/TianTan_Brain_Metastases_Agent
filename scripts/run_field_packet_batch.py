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
import time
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


def _load_existing_summary(run_dir: Path) -> dict:
    summary_path = run_dir / "summary.json"
    if not summary_path.exists():
        return {"cases": []}
    try:
        return json.loads(summary_path.read_text(encoding="utf-8"))
    except Exception:
        return {"cases": []}


def _latest_case_results(summary: dict) -> dict[str, dict]:
    latest: dict[str, dict] = {}
    for item in summary.get("cases") or []:
        case_file = item.get("case_file")
        if case_file:
            latest[case_file] = item
    return latest


def _attempt_number(summary: dict, rel_case: str) -> int:
    return 1 + sum(1 for item in summary.get("cases") or [] if item.get("case_file") == rel_case)


def _log_path_for_case(case_path: Path, run_dir: Path, attempt: int) -> Path:
    if attempt <= 1:
        return run_dir / f"{case_path.stem}.log"
    return run_dir / f"{case_path.stem}.attempt{attempt}.log"


def _is_retryable_failure(output: str) -> bool:
    text = (output or "").lower()
    retryable_markers = (
        "apiconnectionerror",
        "connection error",
        "connecterror",
        "nodename nor servname provided",
        "unexpected_eof_while_reading",
        "ssl:",
        "temporarily unavailable",
        "connection reset",
        "connection aborted",
        "timeout",
        "timed out",
        "rate limit",
        "ratelimiterror",
        "429",
        "503",
        "502",
        "504",
    )
    non_retryable_markers = (
        "authenticationerror",
        "permissiondenied",
        "badrequesterror",
        "invalid_request_error",
        "pydantic validation",
        "typeerror:",
        "syntaxerror:",
        "modulenotfounderror:",
    )
    if any(marker in text for marker in non_retryable_markers):
        return False
    return any(marker in text for marker in retryable_markers)


def _run_case(python_bin: str, case_path: Path, run_dir: Path, attempt: int, stream: bool) -> dict:
    rel_case = case_path.relative_to(REPO_ROOT)
    cmd = [
        python_bin,
        str(REPO_ROOT / "core" / "v9_orchestrator_graph.py"),
        "-f",
        str(rel_case),
    ]
    env = os.environ.copy()
    env["PYTHONPATH"] = "."
    env["PYTHONUNBUFFERED"] = "1"
    start = dt.datetime.now(dt.timezone.utc)
    log_path = _log_path_for_case(case_path, run_dir, attempt)

    if stream:
        output_parts: list[str] = []
        with log_path.open("w", encoding="utf-8") as log_file:
            proc = subprocess.Popen(
                cmd,
                cwd=REPO_ROOT,
                env=env,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=1,
            )
            assert proc.stdout is not None
            for line in proc.stdout:
                output_parts.append(line)
                log_file.write(line)
                log_file.flush()
                print(line, end="")
            returncode = proc.wait()
        output = "".join(output_parts)
    else:
        proc = subprocess.run(
            cmd,
            cwd=REPO_ROOT,
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
        )
        returncode = proc.returncode
        output = proc.stdout
        log_path.write_text(output, encoding="utf-8")

    end = dt.datetime.now(dt.timezone.utc)
    return {
        "case_file": str(rel_case),
        "attempt": attempt,
        "returncode": returncode,
        "retryable_failure": returncode != 0 and _is_retryable_failure(output),
        "started_at_utc": start.isoformat(),
        "ended_at_utc": end.isoformat(),
        "duration_seconds": round((end - start).total_seconds(), 2),
        "log_path": str(log_path.relative_to(REPO_ROOT)),
    }


def _run_case_with_retries(
    python_bin: str,
    case_path: Path,
    run_dir: Path,
    summary: dict,
    retries: int,
    retry_delay: float,
    stream: bool,
) -> dict:
    rel_case = str(case_path.relative_to(REPO_ROOT))
    result: dict | None = None
    max_attempts = 1 + max(0, retries)
    for local_attempt in range(max_attempts):
        attempt = _attempt_number(summary, rel_case)
        if local_attempt:
            print(f"  retrying after {retry_delay:g}s (attempt {local_attempt + 1}/{max_attempts})...")
            time.sleep(retry_delay)
        result = _run_case(python_bin, case_path, run_dir, attempt, stream)
        summary.setdefault("cases", []).append(result)
        print(
            f"  returncode={result['returncode']} "
            f"attempt={result['attempt']} "
            f"duration={result['duration_seconds']}s "
            f"log={result['log_path']}"
        )
        if result["returncode"] == 0:
            return result
        if not result.get("retryable_failure"):
            return result
    assert result is not None
    return result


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
        "--resume",
        action="store_true",
        help=(
            "Resume an existing --run-dir: skip cases whose latest summary entry "
            "has returncode 0 and rerun missing/failed cases."
        ),
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=0,
        help="Retry retryable failures this many times per case (connection/rate-limit style errors).",
    )
    parser.add_argument(
        "--retry-delay",
        type=float,
        default=30.0,
        help="Seconds to wait between retry attempts (default: 30).",
    )
    parser.add_argument(
        "--stream",
        action="store_true",
        help="Stream each case's output to the terminal while also writing the log file.",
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

    summary = _load_existing_summary(run_dir) if args.resume else {"cases": []}
    summary.update({
        "input_dir": str(input_dir.relative_to(REPO_ROOT)),
        "python": args.python,
        "run_dir": str(run_dir.relative_to(REPO_ROOT)),
    })
    latest = _latest_case_results(summary)
    summary_path = run_dir / "summary.json"

    for idx, case_path in enumerate(cases, start=1):
        rel_case = str(case_path.relative_to(REPO_ROOT))
        prior = latest.get(rel_case)
        if args.resume and prior and prior.get("returncode") == 0:
            print(f"\n[{idx}/{len(cases)}] Skipping {case_path.name} (already succeeded)")
            continue

        action = "Resuming" if args.resume and prior else "Running"
        print(f"\n[{idx}/{len(cases)}] {action} {case_path.name}")
        result = _run_case_with_retries(
            args.python,
            case_path,
            run_dir,
            summary,
            args.retries,
            args.retry_delay,
            args.stream,
        )
        latest[rel_case] = result
        summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    latest = _latest_case_results(summary)
    failures = [case for case in latest.values() if case.get("returncode") != 0]
    print(f"\nSummary: {summary_path.relative_to(REPO_ROOT)}")
    print(f"Failures: {len(failures)}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
