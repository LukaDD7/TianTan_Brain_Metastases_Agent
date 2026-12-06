#!/usr/bin/env python3
"""Run V9 graph over leakage-controlled field-packet inputs.

The script defaults to dry-run so batch evaluation cannot accidentally consume
API budget. Use --execute to run cases serially and write per-case logs and
isolated graph artifacts under workspace/traces/batch_runs/.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TRACE_ROOT = REPO_ROOT / "workspace" / "traces" / "batch_runs"
DEFAULT_TEXT_MODEL = "boyue/deepseek-v4-pro-0813"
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
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        if (not isinstance(summary, dict) or not isinstance(summary.get("cases"), list)
                or any(not isinstance(row, dict) or not isinstance(row.get("case_file"), str)
                       or not row["case_file"] for row in summary["cases"])):
            raise ValueError("summary must contain a cases list with case_file identities")
        if any(row.get("returncode") is not None and type(row["returncode"]) is not int
               for row in summary["cases"]):
            raise ValueError("returncode must be an integer or null, never a boolean")
        for row in summary["cases"]:
            for name in ("log_path", "report_json_path", "report_html_path", "completion_status"):
                if row.get(name) is not None and not isinstance(row[name], str):
                    raise ValueError(f"case.{name} must be a string or null")
        return summary
    except Exception as exc:
        return {"cases": [], "_load_error": str(exc)}


def _save_summary(run_dir: Path, summary: dict) -> None:
    """Replace a complete snapshot; never truncate the last recovery ledger."""
    payload = json.dumps(summary, ensure_ascii=False, indent=2)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=run_dir,
                                         prefix=".summary-", suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, run_dir / "summary.json")
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


@contextmanager
def _batch_run_lock(run_dir: Path):
    """One writer per batch directory, including concurrent resume invocations."""
    with (run_dir / ".batch.lock").open("a") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _latest_case_results(summary: dict) -> dict[str, dict]:
    latest: dict[str, dict] = {}
    for item in summary.get("cases") or []:
        case_file = item.get("case_file")
        if case_file:
            latest[case_file] = item
    return latest


def _refresh_case_metadata_from_log(item: dict) -> dict:
    """Reclassify saved logs so resume also upgrades older parser results."""
    if not isinstance(item, dict):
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
    returncode = item.get("returncode")
    item.update(_classify_case_output(output, returncode if type(returncode) is int else 1))
    return item


def _should_skip_resume_case(prior: dict | None) -> bool:
    if not prior:
        return False
    _refresh_case_metadata_from_log(prior)
    # Recheck files even when the original log has disappeared or is unreadable.
    _apply_report_metadata_classification(prior)
    return (type(prior.get("returncode")) is int and prior["returncode"] == 0
            and prior.get("completion_status") in COMPLETED_CASE_STATUSES
            and prior.get("resume_artifact_valid") is True)


def _attempt_number(summary: dict, rel_case: str, run_dir: Path | None = None) -> int:
    rows = [item for item in summary.get("cases") or [] if item.get("case_file") == rel_case]
    prior_numbers = [row["attempt"] for row in rows
                     if type(row.get("attempt")) is int and row["attempt"] > 0]
    attempt = 1 + max([len(rows), *prior_numbers])
    if run_dir is not None:
        case_path = Path(rel_case)
        while (_log_path_for_case(case_path, run_dir, attempt).exists()
               or (run_dir / "graph" / f"{case_path.stem}.attempt{attempt}").exists()):
            attempt += 1
    return attempt


def _log_path_for_case(case_path: Path, run_dir: Path, attempt: int) -> Path:
    if attempt <= 1:
        return run_dir / f"{case_path.stem}.log"
    return run_dir / f"{case_path.stem}.attempt{attempt}.log"


def _recorded_path(path: Path) -> str:
    try:
        return str(path.relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def _same_input_dir(recorded: str, current: Path) -> bool:
    recorded_path = Path(recorded)
    if not recorded_path.is_absolute():
        recorded_path = REPO_ROOT / recorded_path
    try:
        return os.path.samefile(recorded_path, current)
    except OSError:
        return recorded_path.resolve() == current.resolve()


def _is_retryable_failure(output: str) -> bool:
    # Only the terminal traceback exception licenses a whole-case retry.
    # Clinical prose, prior recovered failures and numeric IDs are not errors.
    _, marker, traceback = (output or "").rpartition("Traceback (most recent call last):")
    if not marker:
        return False
    exception = re.search(
        r"^(?:[A-Za-z_]\w*\.)*([A-Za-z_]\w*(?:Error|Timeout|Exception)):[ \t]*(.*)$",
        traceback, re.MULTILINE)
    if not exception:
        return False
    # LangGraph appends task identity via Exception.add_note after the error.
    # Only that exact execution note may follow a terminal exception.
    note_pattern = (r"During task with name '[^'\r\n]+' and id '"
                    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'")
    tail = [line for line in traceback[exception.end():].splitlines() if line.strip()]
    if any(re.fullmatch(note_pattern, line) is None for line in tail):
        return False
    name, message = exception.groups()
    if name in {
        "APIConnectionError", "APITimeoutError", "RateLimitError", "InternalServerError",
        "LLMStallTimeout", "ConnectError", "ConnectTimeout", "ReadTimeout", "WriteTimeout",
        "PoolTimeout", "RemoteProtocolError", "ConnectionResetError", "ConnectionAbortedError",
        "TimeoutError",
    }:
        return True
    if name == "HTTPStatusError":
        status = re.search(r"(?:Client|Server) error ['\"](\d{3})\b", message)
        return bool(status and int(status[1]) in {429, 500, 502, 503, 504})
    return False


def _stop_case_process(proc) -> None:
    """Cancel the streamed graph's process group and reap its direct child."""
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass
    finally:
        # The leader may exit while descendants still hold its stdout pipe.
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(timeout=5)


def _classify_case_output(output: str, returncode: int) -> dict:
    text = output or ""

    def first_match(pattern: str) -> str | None:
        match = re.search(pattern, text)
        return match.group(1).strip() if match else None

    all_gates_passed = "MDT SESSION COMPLETE: ALL SAFETY GATES PASSED" in text
    completed_with_warnings = "MDT SESSION COMPLETE WITH ORCHESTRATOR WARNINGS" in text
    override_exhausted = "Override budget exhausted" in text
    report_json = first_match(r"Saved structured JSON report to:\s*(.+)")
    report_html = first_match(r"Saved clinician HTML report to:\s*(.+)")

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
    result["resume_artifact_valid"] = False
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
        if not isinstance(checks, dict):
            raise ValueError("final_checks is not an object")
        if not isinstance(checks.get("graph_gates", {}), dict):
            raise ValueError("final_checks.graph_gates is not an object")
        result["final_artifact_status"] = checks.get("final_artifact_status")
        result["graph_gates"] = checks.get("graph_gates")
    except Exception:
        checks = {}
        result["final_artifact_status"] = "unreadable_or_missing_final_checks"
    try:
        report_bytes = report_path.read_bytes()
        report = json.loads(report_bytes)
        metadata = report.get("report_metadata") or {}
        if not isinstance(metadata, dict):
            raise ValueError("report_metadata is not an object")
        if metadata.get("completion_status") is not None and not isinstance(metadata["completion_status"], str):
            raise ValueError("report_metadata.completion_status is not a string")
        for name in ("warning_reasons", "gate_1_soft_warnings", "actionability_warnings"):
            if metadata.get(name) is not None and not isinstance(metadata[name], list):
                raise ValueError(f"report_metadata.{name} is not an array")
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
    actual_report_sha = hashlib.sha256(report_bytes).hexdigest()
    html_path = Path(str(result.get("report_html_path") or ""))
    if not html_path.is_absolute():
        html_path = REPO_ROOT / html_path
    result["clinician_html_exists"] = bool(
        result.get("report_html_path") and html_path.is_file() and html_path.stat().st_size > 0)
    result["report_sha256_matches_final_checks"] = checks.get("report_sha256") == actual_report_sha
    # Legacy saved reports can lack final_checks. If checks exist, they must
    # identify this exact report; warnings remain a saved outcome, not a pass.
    result["resume_artifact_valid"] = (
        result.get("completion_status") in COMPLETED_CASE_STATUSES
        and (not checks_path.exists() or result["report_sha256_matches_final_checks"]))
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
    case_artifact_dir = run_dir / "graph" / f"{case_path.stem}.attempt{attempt}"
    case_artifact_dir.mkdir(parents=True, exist_ok=False)
    graph_db_path = case_artifact_dir / "session.db"
    trace_dir = case_artifact_dir / "traces"
    cmd = [
        python_bin,
        str(REPO_ROOT / "core" / "v9_orchestrator_graph.py"),
        "-f",
        str(rel_case),
        "--db",
        str(graph_db_path),
        "--trace-dir",
        str(trace_dir),
        *list(extra_graph_args or []),
    ]
    env = os.environ.copy()
    env["PYTHONPATH"] = "."
    env["PYTHONUNBUFFERED"] = "1"
    start = dt.datetime.now(dt.timezone.utc)
    log_path = _log_path_for_case(case_path, run_dir, attempt)
    # Reserve before launching the child. Never truncate an old log even if
    # it was created by a legacy run that had not yet saved its summary.
    log_path.touch(exist_ok=False)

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
                start_new_session=True,
        )
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                output_parts.append(line)
                log_file.write(line)
                log_file.flush()
                if stream:
                    print(line, end="")
            returncode = proc.wait()
        except BaseException:
            _stop_case_process(proc)
            raise
        finally:
            if proc.stdout is not None:
                proc.stdout.close()
    output = "".join(output_parts)

    end = dt.datetime.now(dt.timezone.utc)
    result = {
        "case_file": str(rel_case),
        "attempt": attempt,
        "returncode": returncode,
        "retryable_failure": returncode != 0 and _is_retryable_failure(output),
        "started_at_utc": start.isoformat(),
        "ended_at_utc": end.isoformat(),
        "duration_seconds": round((end - start).total_seconds(), 2),
        "log_path": _recorded_path(log_path),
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
        attempt = _attempt_number(summary, rel_case, run_dir)
        if local_attempt:
            print(f"  retrying after {retry_delay:g}s (attempt {local_attempt + 1}/{max_attempts})...")
            time.sleep(retry_delay)
        entry = {"case_file": rel_case, "attempt": attempt, "returncode": None,
                 "completion_status": "running", "attempt_state": "running",
                 "log_path": _recorded_path(_log_path_for_case(case_path, run_dir, attempt))}
        summary.setdefault("cases", []).append(entry)
        _save_summary(run_dir, summary)
        result = _run_case(python_bin, case_path, run_dir, attempt, stream, extra_graph_args)
        entry.update(result, attempt_state="finished")
        _save_summary(run_dir, summary)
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
    parser.add_argument("--brain-model", help="Chair provider/model for the batch.")
    parser.add_argument("--sa-model", help="Specialist provider/model for the batch.")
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
    if any(model is not None and not model.strip() for model in (args.brain_model, args.sa_model)):
        parser.error("--brain-model and --sa-model must be nonempty when supplied")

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

    try:
        with _batch_run_lock(run_dir):
            return _execute_batch(args, input_dir, cases, run_dir)
    except BlockingIOError:
        print("ERROR: another batch process is already using this run directory.")
        return 2


def _execute_batch(args, input_dir, cases, run_dir) -> int:
    if not args.resume and any(path.name != ".batch.lock" for path in run_dir.iterdir()):
        print("ERROR: nonempty --run-dir requires --resume; use a new directory for a new batch.")
        return 2
    if args.resume and not (run_dir / "summary.json").is_file():
        print("ERROR: --resume requires an existing summary.json; preserve this directory and start a new batch.")
        return 2

    summary = _load_existing_summary(run_dir) if args.resume else {"cases": []}
    input_dir_record = str(input_dir.relative_to(REPO_ROOT))
    if args.resume:
        if summary.get("_load_error"):
            print(f"ERROR: --resume cannot read the existing summary: {summary['_load_error']}")
            return 2
        prior_input_dir = summary.get("input_dir")
        recorded_input_dirs = [str(prior_input_dir)] if prior_input_dir is not None else sorted({
            str(Path(item["case_file"]).parent)
            for item in summary.get("cases") or [] if item.get("case_file")
        })
        if len(recorded_input_dirs) > 1 or (
                recorded_input_dirs and not _same_input_dir(recorded_input_dirs[0], input_dir)):
            print(
                f"ERROR: --resume cannot change the input directory. "
                f"This run dir previously used input_dir={recorded_input_dirs or 'unknown'}; "
                f"the current invocation would use {input_dir_record}. "
                f"Start a new --run-dir instead."
            )
            return 2
        if recorded_input_dirs:
            input_dir_record = recorded_input_dirs[0]
            recorded_dir = Path(input_dir_record)
            if not recorded_dir.is_absolute():
                recorded_dir = REPO_ROOT / recorded_dir
            cases = [recorded_dir / case.name for case in cases]
        for item in summary.get("cases") or []:
            _refresh_case_metadata_from_log(item)
    extra_graph_args = ["--pharmacy-review-v1"] if args.pharmacy_review_v1 else []
    prior_args = summary.get("extra_graph_args")
    saved_models = prior_args[-4:] if isinstance(prior_args, list) else []
    if (len(saved_models) == 4 and saved_models[::2] == ["--brain-model", "--sa-model"]
            and all(isinstance(model, str) and model.strip() for model in saved_models[1::2])):
        prior_args = prior_args[:-4]
    else:
        saved_models = []
    if prior_args is not None and prior_args != extra_graph_args:
        print(
            f"ERROR: --resume cannot change the graph contract flags. "
            f"Previously saved {prior_args}; requested {extra_graph_args}. "
            "Repeat the original flags or start a new --run-dir."
        )
        return 2
    requested_models = (args.brain_model, args.sa_model)
    if saved_models:
        if any(requested is not None and requested != saved
               for requested, saved in zip(requested_models, saved_models[1::2])):
            print("ERROR: --resume cannot change the saved text models. Start a new --run-dir.")
            return 2
    else:
        # Legacy batches can have artifacts from attempts missing in the ledger.
        has_prior_attempts = bool(summary["cases"]) or any(
            path.name not in {"summary.json", ".batch.lock"} for path in run_dir.iterdir()
        )
        if not has_prior_attempts or all(requested_models):
            saved_models = [
                "--brain-model", args.brain_model or DEFAULT_TEXT_MODEL,
                "--sa-model", args.sa_model or DEFAULT_TEXT_MODEL,
            ]
    extra_graph_args.extend(saved_models)
    summary.update({
        "input_dir": input_dir_record,
        "python": args.python,
        "run_dir": _recorded_path(run_dir),
    })
    latest = _latest_case_results(summary)
    if not args.resume:
        summary["extra_graph_args"] = extra_graph_args
        _save_summary(run_dir, summary)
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

        if not saved_models:
            print("ERROR: This batch did not record its text models. Supply the original "
                  "--brain-model and --sa-model before running remaining cases.")
            return 2
        summary["extra_graph_args"] = extra_graph_args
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
        _save_summary(run_dir, summary)

    _save_summary(run_dir, summary)
    latest = _latest_case_results(summary)
    failures = [case for case in latest.values() if case.get("returncode") != 0]
    status_counts: dict[str, int] = {}
    for case in latest.values():
        status = case.get("completion_status") or "unknown"
        status_counts[status] = status_counts.get(status, 0) + 1
    print(f"\nSummary: {_recorded_path(summary_path)}")
    print(f"Failures: {len(failures)}")
    print(f"Completion status: {json.dumps(status_counts, ensure_ascii=False, sort_keys=True)}")
    return 1 if failures else 0


def _terminate_batch(signum, frame):
    # Raise through _run_case's cleanup and the batch directory lock context.
    raise SystemExit(128 + signum)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, _terminate_batch)
    signal.signal(signal.SIGHUP, _terminate_batch)
    raise SystemExit(main())
