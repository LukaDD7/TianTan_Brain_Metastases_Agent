#!/usr/bin/env python3
"""Run V9 graph over leakage-controlled field-packet inputs.

The script defaults to dry-run so batch evaluation cannot accidentally consume
API budget. Use --execute to run cases serially and write per-case logs under
workspace/traces/batch_runs/.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TRACE_ROOT = REPO_ROOT / "workspace" / "traces" / "batch_runs"
COMPLETED_CASE_STATUSES = {
    "gates_passed",
    "completed_with_warnings",
    "citation_audit_budget_exhausted_saved",
    "saved_no_completion_banner",
}
QUALITY_PASSED_CASE_STATUSES = {"gates_passed"}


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


def _refresh_case_metadata_from_log(item: dict) -> dict:
    """Backfill completion_status for older summaries using the saved log."""
    if not isinstance(item, dict) or item.get("completion_status"):
        return item
    log_path_raw = item.get("log_path")
    if not log_path_raw:
        return item
    log_path = Path(log_path_raw)
    if not log_path.is_absolute():
        log_path = REPO_ROOT / log_path
    if not log_path.exists():
        return item
    try:
        output = log_path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return item
    item.update(_classify_case_output(output, int(item.get("returncode") or 1)))
    return item


def _should_skip_resume_case(prior: dict | None) -> bool:
    if not prior:
        return False
    _refresh_case_metadata_from_log(prior)
    return prior.get("completion_status") in COMPLETED_CASE_STATUSES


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


def _classify_case_output(output: str, returncode: int) -> dict:
    text = output or ""

    def first_match(pattern: str) -> str | None:
        match = re.search(pattern, text)
        return match.group(1) if match else None

    all_gates_passed = "MDT SESSION COMPLETE: ALL SAFETY GATES PASSED" in text
    completed_with_warnings = "MDT SESSION COMPLETE WITH ORCHESTRATOR WARNINGS" in text
    override_exhausted = "Override budget exhausted" in text
    report_json = first_match(r"Saved structured JSON report to:\s*(\S+)")
    report_html = first_match(r"Saved clinician HTML report to:\s*(\S+)")

    if all_gates_passed:
        completion_status = "gates_passed"
    elif completed_with_warnings:
        completion_status = "completed_with_warnings"
    elif report_json and override_exhausted:
        completion_status = "citation_audit_budget_exhausted_saved"
    elif report_json:
        completion_status = "saved_no_completion_banner"
    elif returncode == 0:
        completion_status = "returncode_zero_without_report"
    else:
        completion_status = "failed_or_incomplete"

    result = {
        "completion_status": completion_status,
        "quality_passed": completion_status in QUALITY_PASSED_CASE_STATUSES,
        "session_id": first_match(r"LangGraph Session Thread ID:\s*(\S+)"),
        "report_json_path": report_json,
        "report_html_path": report_html,
        "all_gates_passed": all_gates_passed,
        "completed_with_warnings": completed_with_warnings,
        "override_budget_exhausted": override_exhausted,
        "inline_citation_fail_count": text.count("[Inline Citation Audit] FAIL"),
        "traceback_detected": "Traceback" in text,
        "returncode": returncode,
    }
    _apply_report_metadata_classification(result)
    return result


def _apply_report_metadata_classification(result: dict) -> None:
    report_json = result.get("report_json_path")
    if not report_json:
        if result.get("all_gates_passed") or result.get("completed_with_warnings"):
            result["quality_passed"] = False
            result["report_metadata_completion_status"] = "missing_report_json"
        return
    report_path = Path(str(report_json))
    if not report_path.is_absolute():
        report_path = REPO_ROOT / report_path
    if not report_path.exists():
        result["quality_passed"] = False
        result["report_metadata_completion_status"] = "missing_report_json"
        return
    checks_path = report_path.with_name("final_checks.json")
    checks = {}
    try:
        checks = json.loads(checks_path.read_text(encoding="utf-8"))
        result["final_artifact_status"] = checks.get("final_artifact_status")
        result["graph_gates"] = checks.get("graph_gates")
    except Exception:
        result["final_artifact_status"] = "unreadable_or_missing_final_checks"
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
        metadata = report.get("report_metadata") or {}
        if not isinstance(metadata, dict):
            raise ValueError("report_metadata is not an object")
    except Exception:
        result["completion_status"] = "failed_or_incomplete"
        result["quality_passed"] = False
        result["report_metadata_completion_status"] = "unreadable_report_json"
        return
    status = metadata.get("completion_status")
    if status:
        result["completion_status"] = str(status)
    result["report_metadata_completion_status"] = metadata.get("completion_status")
    result["research_use_only"] = metadata.get("research_use_only")
    result["gate_1_passed"] = metadata.get("gate_1_passed")
    result["gate_2_passed"] = metadata.get("gate_2_passed")
    result["gate_3_passed"] = metadata.get("gate_3_passed")
    result["inline_citation_audit_status"] = metadata.get("inline_citation_audit_status")
    result["warning_reasons"] = metadata.get("warning_reasons") or []
    result["gate_1_soft_warning_count"] = len(metadata.get("gate_1_soft_warnings") or [])
    result["actionability_warning_count"] = len(metadata.get("actionability_warnings") or [])
    actual_report_sha = hashlib.sha256(report_path.read_bytes()).hexdigest()
    html_path = Path(str(result.get("report_html_path") or ""))
    if not html_path.is_absolute():
        html_path = REPO_ROOT / html_path
    result["clinician_html_exists"] = bool(
        result.get("report_html_path") and html_path.is_file() and html_path.stat().st_size > 0)
    result["report_sha256_matches_final_checks"] = checks.get("report_sha256") == actual_report_sha
    metadata_gates = {
        key: metadata.get(key) for key in ("gate_1_passed", "gate_2_passed", "gate_3_passed")
    }
    graph_gates = result.get("graph_gates") or {}
    result["quality_passed"] = (
        result.get("returncode") == 0
        and result.get("all_gates_passed") is True
        and result.get("completion_status") == "gates_passed"
        and metadata.get("completion_status") == "gates_passed"
        and metadata.get("research_use_only") is False
        and result.get("final_artifact_status") == "checks_passed"
        and metadata.get("final_artifact_status") == "checks_passed"
        and result["clinician_html_exists"]
        and result["report_sha256_matches_final_checks"]
        and all(metadata_gates[key] is True and graph_gates.get(key) is True
                for key in metadata_gates)
    )


def _run_case(
    python_bin: str,
    case_path: Path,
    run_dir: Path,
    attempt: int,
    stream: bool,
    extra_graph_args: list[str] | None = None,
) -> dict:
    rel_case = case_path.relative_to(REPO_ROOT)
    cmd = [
        python_bin,
        str(REPO_ROOT / "core" / "v9_orchestrator_graph.py"),
        "-f",
        str(rel_case),
        *list(extra_graph_args or []),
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
                encoding="utf-8",
                errors="replace",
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
            encoding="utf-8",
            errors="replace",
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
        )
        returncode = proc.returncode
        output = proc.stdout
        log_path.write_text(output, encoding="utf-8")

    end = dt.datetime.now(dt.timezone.utc)
    result = {
        "case_file": str(rel_case),
        "attempt": attempt,
        "returncode": returncode,
        "retryable_failure": returncode != 0 and _is_retryable_failure(output),
        "started_at_utc": start.isoformat(),
        "ended_at_utc": end.isoformat(),
        "duration_seconds": round((end - start).total_seconds(), 2),
        "log_path": str(log_path.relative_to(REPO_ROOT)),
    }
    result.update(_classify_case_output(output, returncode))
    return result


def _run_case_with_retries(
    python_bin: str,
    case_path: Path,
    run_dir: Path,
    summary: dict,
    retries: int,
    retry_delay: float,
    stream: bool,
    extra_graph_args: list[str] | None = None,
) -> dict:
    rel_case = str(case_path.relative_to(REPO_ROOT))
    result: dict | None = None
    max_attempts = 1 + max(0, retries)
    for local_attempt in range(max_attempts):
        attempt = _attempt_number(summary, rel_case)
        if local_attempt:
            print(f"  retrying after {retry_delay:g}s (attempt {local_attempt + 1}/{max_attempts})...")
            time.sleep(retry_delay)
        result = _run_case(python_bin, case_path, run_dir, attempt, stream, extra_graph_args)
        summary.setdefault("cases", []).append(result)
        print(
            f"  returncode={result['returncode']} "
            f"attempt={result['attempt']} "
            f"status={result.get('completion_status')} "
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
            "has a saved/completed report status and rerun missing/failed cases."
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
        "--pharmacy-review-v1",
        action="store_true",
        help=(
            "Forward --pharmacy-review-v1 to the graph so batch runs exercise the "
            "pharmacy-review contract (independent pharmacy review, payload 3.0.0, "
            "and the evidence-reliability handoff). Without it the graph CLI "
            "default runs the legacy audit path, which no longer matches how the "
            "feedback loop is validated."
        ),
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
    if args.resume:
        for item in summary.get("cases") or []:
            _refresh_case_metadata_from_log(item)
    extra_graph_args = ["--pharmacy-review-v1"] if args.pharmacy_review_v1 else []
    if args.resume:
        prior_args = summary.get("extra_graph_args")
        if prior_args is not None and prior_args != extra_graph_args:
            # A resume always implies --execute; refuse before any case starts
            # so the batch cannot silently switch audit contracts mid-run.
            print(
                f"ERROR: --resume cannot change the graph contract flags. "
                f"This run dir previously used extra_graph_args={prior_args}; "
                f"the current invocation would use {extra_graph_args}. Mixed "
                f"contracts inside one summary would corrupt the evaluation "
                f"record; either repeat the original flags or start a new "
                f"--run-dir."
            )
            return 2
    summary.update({
        "input_dir": str(input_dir.relative_to(REPO_ROOT)),
        "python": args.python,
        "run_dir": str(run_dir.relative_to(REPO_ROOT)),
        "extra_graph_args": extra_graph_args,
    })
    latest = _latest_case_results(summary)
    summary_path = run_dir / "summary.json"

    for idx, case_path in enumerate(cases, start=1):
        rel_case = str(case_path.relative_to(REPO_ROOT))
        prior = latest.get(rel_case)
        if args.resume and _should_skip_resume_case(prior):
            print(
                f"\n[{idx}/{len(cases)}] Skipping {case_path.name} "
                f"(already saved: {prior.get('completion_status')})"
            )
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
            extra_graph_args,
        )
        latest[rel_case] = result
        summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    latest = _latest_case_results(summary)
    failures = [case for case in latest.values() if case.get("returncode") != 0]
    status_counts: dict[str, int] = {}
    for case in latest.values():
        status = case.get("completion_status") or "unknown"
        status_counts[status] = status_counts.get(status, 0) + 1
    print(f"\nSummary: {summary_path.relative_to(REPO_ROOT)}")
    print(f"Failures: {len(failures)}")
    print(f"Completion status: {json.dumps(status_counts, ensure_ascii=False, sort_keys=True)}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
