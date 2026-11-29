"""Batch recovery exercises local files and stubs, never an LLM provider."""
import argparse
import json
import sys

import pytest

import scripts.run_field_packet_batch as batch
from tests.unit.test_run_field_packet_batch import _write_pass_artifacts


def saved_case(tmp_path):
    report = tmp_path / "report.json"
    _write_pass_artifacts(report)
    log = tmp_path / "case.log"
    log.write_text(f"MDT SESSION COMPLETE: ALL SAFETY GATES PASSED\n"
                   f"Saved structured JSON report to: {report}\n"
                   f"Saved clinician HTML report to: {report.with_suffix('.html')}\n")
    return report, {"returncode": 0, "log_path": str(log)}


def test_resume_never_skips_failed_process_even_with_valid_report(tmp_path):
    _, prior = saved_case(tmp_path)
    prior["returncode"] = 1
    assert batch._should_skip_resume_case(prior) is False


@pytest.mark.parametrize("damage", ["missing", "invalid_json", "wrong_hash", "checks_array", "gates_array"])
def test_resume_rechecks_actual_report_integrity(tmp_path, damage):
    report, prior = saved_case(tmp_path)
    assert batch._should_skip_resume_case(prior) is True
    if damage == "missing":
        report.unlink()
    elif damage == "invalid_json":
        report.write_text("broken")
    elif damage == "wrong_hash":
        report.write_text(report.read_text() + " ")
    elif damage == "checks_array":
        report.with_name("final_checks.json").write_text("[1]")
    else:
        report.with_name("final_checks.json").write_text('{"graph_gates":[1]}')
    # Stale summary fields cannot authorize a skip even if the log is gone.
    prior.pop("log_path")
    assert batch._should_skip_resume_case(prior) is False


def test_saved_warning_report_stays_saved_without_becoming_quality_passed(tmp_path):
    report, prior = saved_case(tmp_path)
    _write_pass_artifacts(report, completion_status="completed_with_warnings", research_use_only=True)
    assert batch._should_skip_resume_case(prior) is True
    assert prior["quality_passed"] is False


@pytest.mark.parametrize("value", [[], None, {"cases": {}}, {"cases": [None]}, {"cases": [{}]}])
def test_malformed_summary_is_an_explicit_load_error(tmp_path, value):
    (tmp_path / "summary.json").write_text(json.dumps(value))
    assert batch._load_existing_summary(tmp_path).get("_load_error")


def test_atomic_save_failure_preserves_previous_summary(tmp_path, monkeypatch):
    batch._save_summary(tmp_path, {"cases": [], "version": "before"})
    original = (tmp_path / "summary.json").read_bytes()

    def fail_replace(*args):
        raise OSError("local replace failure")

    monkeypatch.setattr(batch.os, "replace", fail_replace)
    with pytest.raises(OSError, match="local replace failure"):
        batch._save_summary(tmp_path, {"cases": [], "version": "after"})
    assert (tmp_path / "summary.json").read_bytes() == original
    assert not list(tmp_path.glob(".summary-*.tmp"))


def test_batch_directory_lock_excludes_second_process_and_releases(tmp_path):
    import subprocess
    probe = ("from pathlib import Path; from scripts.run_field_packet_batch import _batch_run_lock; "
             f"\nwith _batch_run_lock(Path({str(tmp_path)!r})): pass")
    with batch._batch_run_lock(tmp_path):
        competing = subprocess.run([sys.executable, "-c", probe], cwd=batch.REPO_ROOT,
                                   capture_output=True, text=True)
        assert competing.returncode != 0
        assert "BlockingIOError" in competing.stderr
    released = subprocess.run([sys.executable, "-c", probe], cwd=batch.REPO_ROOT,
                              capture_output=True, text=True)
    assert released.returncode == 0, released.stderr


def test_attempt_is_durable_before_execution_and_interruption_cannot_reuse_id(tmp_path, monkeypatch):
    case = batch.REPO_ROOT / "patient_input/demo_set_a_field_packets/case_Case8_patient_demo_001_input.txt"
    summary = {"cases": []}

    def interrupt(*args):
        persisted = batch._load_existing_summary(tmp_path)
        assert persisted["cases"][-1]["attempt"] == 1
        assert persisted["cases"][-1]["attempt_state"] == "running"
        raise KeyboardInterrupt()

    monkeypatch.setattr(batch, "_run_case", interrupt)
    with pytest.raises(KeyboardInterrupt):
        batch._run_case_with_retries("unused", case, tmp_path, summary, 1, 0, False)
    restored = batch._load_existing_summary(tmp_path)
    assert batch._attempt_number(restored, str(case.relative_to(batch.REPO_ROOT))) == 2
    assert batch._should_skip_resume_case(restored["cases"][0]) is False


def test_each_retry_result_is_saved_before_the_next_execution(tmp_path, monkeypatch):
    case = batch.REPO_ROOT / "patient_input/demo_set_a_field_packets/case_Case8_patient_demo_001_input.txt"
    summary = {"cases": []}

    def run(python_bin, case_path, run_dir, attempt, *args):
        entries = batch._load_existing_summary(run_dir)["cases"]
        assert entries[-1]["attempt_state"] == "running"
        if attempt == 2:
            assert entries[0]["attempt_state"] == "finished"
            assert entries[0]["returncode"] == 1
        return {"case_file": str(case_path.relative_to(batch.REPO_ROOT)), "attempt": attempt,
                "returncode": 1 if attempt == 1 else 0, "retryable_failure": attempt == 1,
                "duration_seconds": 0, "log_path": "local-stub.log"}

    monkeypatch.setattr(batch, "_run_case", run)
    result = batch._run_case_with_retries("unused", case, tmp_path, summary, 1, 0, False)
    assert result["attempt"] == 2
    assert [row["attempt_state"] for row in batch._load_existing_summary(tmp_path)["cases"]] == ["finished", "finished"]


def test_existing_batch_and_missing_resume_ledger_cannot_launch_or_overwrite(tmp_path, monkeypatch):
    marker = tmp_path / "case.log"
    marker.write_text("previous execution")
    args = argparse.Namespace(resume=False)
    assert batch._execute_batch(args, tmp_path, [], tmp_path) == 2
    args.resume = True
    assert batch._execute_batch(args, tmp_path, [], tmp_path) == 2
    assert marker.read_text() == "previous execution"


def test_sparse_ledger_and_unrecorded_files_cannot_reuse_attempt(tmp_path):
    case = "patient_input/case_Case8_patient_demo_001_input.txt"
    summary = {"cases": [{"case_file": case, "attempt": 2}]}
    assert batch._attempt_number(summary, case, tmp_path) == 3
    batch._log_path_for_case(batch.Path(case), tmp_path, 3).write_text("old log")
    (tmp_path / "graph" / f"{batch.Path(case).stem}.attempt4").mkdir(parents=True)
    assert batch._attempt_number(summary, case, tmp_path) == 5


@pytest.mark.parametrize("field", ["gate_1_soft_warnings", "actionability_warnings", "warning_reasons"])
def test_malformed_report_warning_fields_do_not_crash_resume(tmp_path, field):
    report, prior = saved_case(tmp_path)
    _write_pass_artifacts(report, **{field: 7})
    assert batch._should_skip_resume_case(prior) is False
    assert prior["report_metadata_completion_status"] == "unreadable_report_json"


@pytest.mark.parametrize("code", [False, True, "0", 0.0])
def test_only_real_integer_exit_codes_can_authorize_resume_skip(tmp_path, code):
    _, prior = saved_case(tmp_path)
    prior["returncode"] = code
    assert batch._should_skip_resume_case(prior) is False
    (tmp_path / "summary.json").write_text(json.dumps({"cases": [
        {"case_file": "case.txt", "returncode": code}]}))
    assert batch._load_existing_summary(tmp_path).get("_load_error")


@pytest.mark.parametrize("collision", ["log", "graph"])
def test_direct_case_execution_refuses_existing_targets_before_launch(tmp_path, monkeypatch, collision):
    case = batch.REPO_ROOT / "patient_input/demo_set_a_field_packets/case_Case8_patient_demo_001_input.txt"
    log = batch._log_path_for_case(case, tmp_path, 1)
    artifact = tmp_path / "graph" / f"{case.stem}.attempt1"
    if collision == "log":
        log.write_text("preserve this log")
    else:
        artifact.mkdir(parents=True)
        (artifact / "session.db").write_text("preserve this checkpoint")

    def forbidden(*args, **kwargs):
        pytest.fail("collision must be detected before any process starts")

    monkeypatch.setattr(batch.subprocess, "run", forbidden)
    with pytest.raises(FileExistsError):
        batch._run_case("unused", case, tmp_path, 1, False)
    if collision == "log":
        assert log.read_text() == "preserve this log"
    else:
        assert (artifact / "session.db").read_text() == "preserve this checkpoint"


@pytest.mark.parametrize("field,value", [("log_path", 7), ("report_json_path", []),
                                          ("report_html_path", {}), ("completion_status", [])])
def test_ledger_path_and_status_type_errors_are_reported_before_resume(tmp_path, field, value):
    summary = {"cases": [{"case_file": "case.txt", field: value}]}
    (tmp_path / "summary.json").write_text(json.dumps(summary))
    assert batch._load_existing_summary(tmp_path).get("_load_error")
