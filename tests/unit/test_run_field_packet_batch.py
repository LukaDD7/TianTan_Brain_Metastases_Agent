import hashlib
import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.run_field_packet_batch import _classify_case_output, _should_skip_resume_case


def _write_pass_artifacts(report_path, **metadata_updates):
    metadata = {
        "completion_status": "gates_passed", "research_use_only": False,
        "final_artifact_status": "checks_passed",
        "gate_1_passed": True, "gate_2_passed": True, "gate_3_passed": True,
        **metadata_updates,
    }
    report_path.write_text(json.dumps({"report_metadata": metadata}))
    report_path.with_suffix(".html").write_text("<html>synthetic clinician artifact</html>")
    checks = {
        "final_artifact_status": "checks_passed",
        "graph_gates": {"gate_1_passed": True, "gate_2_passed": True, "gate_3_passed": True},
        "report_sha256": hashlib.sha256(report_path.read_bytes()).hexdigest(),
    }
    report_path.with_name("final_checks.json").write_text(json.dumps(checks))


def test_classify_case_output_gates_passed(tmp_path):
    report_path = tmp_path / "report.json"
    _write_pass_artifacts(report_path)
    output = f"""
🔑 LangGraph Session Thread ID: mdt_session_test
✅ MDT SESSION COMPLETE: ALL SAFETY GATES PASSED
📂 Saved structured JSON report to: {report_path}
📄 Saved clinician HTML report to: {report_path.with_suffix(".html")}
"""

    classified = _classify_case_output(output, 0)

    assert classified["completion_status"] == "gates_passed"
    assert classified["quality_passed"] is True
    assert classified["session_id"] == "mdt_session_test"
    assert classified["report_json_path"] == str(report_path)


def test_classify_case_output_rejects_missing_artifacts(tmp_path):
    report_path = tmp_path / "report.json"
    output = f"""
🔑 LangGraph Session Thread ID: mdt_session_malformed
✅ MDT SESSION COMPLETE: ALL SAFETY GATES PASSED
📂 Saved structured JSON report to: {report_path}
"""
    classified = _classify_case_output(output, 0)
    assert classified["quality_passed"] is False
    assert classified["report_metadata_completion_status"] == "missing_report_json"
    report_path.write_text("not JSON")
    classified = _classify_case_output(output, 0)
    assert classified["quality_passed"] is False
    assert classified["report_metadata_completion_status"] == "unreadable_report_json"
    assert classified["final_artifact_status"] == "unreadable_or_missing_final_checks"


def test_classify_case_output_rejects_stale_or_inconsistent_pass_artifacts(tmp_path):
    report_path = tmp_path / "report.json"
    output = f"""
🔑 LangGraph Session Thread ID: mdt_session_stale
✅ MDT SESSION COMPLETE: ALL SAFETY GATES PASSED
📂 Saved structured JSON report to: {report_path}
"""
    _write_pass_artifacts(report_path, gate_1_passed=False, research_use_only=True)
    checks = json.loads(report_path.with_name("final_checks.json").read_text())
    checks["report_sha256"] = "stale-or-unrelated-report"
    report_path.with_name("final_checks.json").write_text(json.dumps(checks))
    for returncode in (0, 1):
        classified = _classify_case_output(output, returncode)
        assert classified["completion_status"] == "gates_passed"
        assert classified["quality_passed"] is False
        assert classified["report_sha256_matches_final_checks"] is False
    _write_pass_artifacts(report_path, gate_1_passed=False, research_use_only=True)
    assert _classify_case_output(output, 0)["quality_passed"] is False
    _write_pass_artifacts(report_path)
    assert _classify_case_output(output, 1)["quality_passed"] is False
    _write_pass_artifacts(report_path, final_artifact_status="unresolved")
    assert _classify_case_output(output, 0)["quality_passed"] is False
    _write_pass_artifacts(report_path)
    report_path.with_suffix(".html").unlink()
    assert _classify_case_output(output, 0)["quality_passed"] is False
    assert _classify_case_output(output.replace(
        "✅ MDT SESSION COMPLETE: ALL SAFETY GATES PASSED", ""), 0)["quality_passed"] is False


def test_classify_case_output_override_saved_is_not_quality_passed():
    output = """
🔑 LangGraph Session Thread ID: mdt_session_budget
🛑 [Failure Arbitration] Override budget exhausted.
📂 Saved structured JSON report to: workspace/traces/mdt_session_budget/report.json
📄 Saved clinician HTML report to: workspace/traces/mdt_session_budget/report.html
"""

    classified = _classify_case_output(output, 0)

    assert classified["completion_status"] == "citation_audit_budget_exhausted_saved"
    assert classified["quality_passed"] is False
    assert classified["override_budget_exhausted"] is True


def test_classify_case_output_completed_with_warnings_is_not_quality_passed():
    output = """
🔑 LangGraph Session Thread ID: mdt_session_warn
⚠️ MDT SESSION COMPLETE WITH ORCHESTRATOR WARNINGS
📂 Saved structured JSON report to: workspace/traces/mdt_session_warn/report.json
📄 Saved clinician HTML report to: workspace/traces/mdt_session_warn/report.html
"""

    classified = _classify_case_output(output, 0)

    assert classified["completion_status"] == "completed_with_warnings"
    assert classified["quality_passed"] is False


def test_classify_case_output_prefers_report_metadata(tmp_path):
    report_path = tmp_path / "report.json"
    report_path.write_text(
        json.dumps({
            "report_metadata": {
                "completion_status": "completed_with_warnings",
                "research_use_only": True,
                "gate_1_passed": True,
                "gate_2_passed": True,
                "gate_3_passed": True,
                "inline_citation_audit_status": "patched_with_warnings",
                "warning_reasons": ["actionability_limited"],
                "gate_1_soft_warnings": ["soft warning"],
                "actionability_warnings": ["KPS/PS缺失"],
            }
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    output = f"""
🔑 LangGraph Session Thread ID: mdt_session_meta
✅ MDT SESSION COMPLETE: ALL SAFETY GATES PASSED
📂 Saved structured JSON report to: {report_path}
"""

    classified = _classify_case_output(output, 0)

    assert classified["completion_status"] == "completed_with_warnings"
    assert classified["quality_passed"] is False
    assert classified["research_use_only"] is True
    assert classified["report_metadata_completion_status"] == "completed_with_warnings"
    assert classified["warning_reasons"] == ["actionability_limited"]
    assert classified["gate_1_soft_warning_count"] == 1
    assert classified["actionability_warning_count"] == 1


def test_resume_skips_legacy_summary_when_log_confirms_saved_report(tmp_path):
    log_path = tmp_path / "case.log"
    log_path.write_text(
        """
📂 Saved structured JSON report to: workspace/traces/mdt_session_budget/report.json
📄 Saved clinician HTML report to: workspace/traces/mdt_session_budget/report.html
""",
        encoding="utf-8",
    )
    prior = {"returncode": 0, "log_path": str(log_path)}

    assert _should_skip_resume_case(prior) is True
    assert prior["completion_status"] == "saved_no_completion_banner"


def test_resume_does_not_skip_returncode_zero_without_report_confirmation():
    prior = {"returncode": 0}

    assert _should_skip_resume_case(prior) is False


def test_pharmacy_review_v1_flag_forwards_contract_flag_to_graph_cmd(tmp_path, capsys):
    """The batch runner must be able to exercise the pharmacy-review contract.

    Without forwarding, every batch run silently uses the graph CLI default
    (legacy audit path) and never validates the feedback loop the batch is
    supposed to validate.
    """
    import scripts.run_field_packet_batch as batch

    # _run_case computes both the case and the log path relative to REPO_ROOT,
    # so the probe must live inside the repo (a throwaway trace dir).
    run_dir = batch.REPO_ROOT / "workspace" / "traces" / "batch_runs" / "_flag_test_probe"
    run_dir.mkdir(parents=True, exist_ok=True)
    repo_case = run_dir / "case_Case1_patient_1_input.txt"
    repo_case.write_text("leakage-controlled field packet", encoding="utf-8")

    class FakeProc:
        returncode = 0
        stdout = "dry-run probe: no graph executed"

    def fake_run(cmd, **kwargs):
        fake_run.cmd = cmd
        return FakeProc()

    original_run = batch.subprocess.run
    batch.subprocess.run = fake_run
    try:
        result = batch._run_case(
            str(sys.executable),
            repo_case,
            run_dir,
            1,
            stream=False,
            extra_graph_args=["--pharmacy-review-v1"],
        )
        assert "--pharmacy-review-v1" in fake_run.cmd
        assert result["returncode"] == 0
        assert result["log_path"]
    finally:
        batch.subprocess.run = original_run
        for item in run_dir.iterdir():
            item.unlink()
        run_dir.rmdir()


def test_pharmacy_review_v1_dry_run_stays_free_of_api_budget():
    """Dry run resolves cases without executing the graph (no API spend)."""
    import subprocess
    import sys as _sys
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[2]
    proc = subprocess.run(
        [_sys.executable, str(repo_root / "scripts" / "run_field_packet_batch.py"),
         "--input-dir", "patient_input/Set-1_field_packets", "--limit", "1"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "Dry run only" in proc.stdout


def test_resume_refuses_to_change_graph_contract_flags(tmp_path):
    """Resuming must not silently switch the audit contract mid-batch.

    A pharmacy-review run dir resumed without --pharmacy-review-v1 would rerun
    remaining cases under the legacy audit contract and overwrite the recorded
    extra_graph_args, corrupting the evaluation record.
    """
    import subprocess
    import sys as _sys
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[2]
    run_dir = tmp_path / "batch"
    run_dir.mkdir()
    (run_dir / "summary.json").write_text(json.dumps({
        "cases": [],
        "extra_graph_args": ["--pharmacy-review-v1"],
    }))
    proc = subprocess.run(
        [_sys.executable, str(repo_root / "scripts" / "run_field_packet_batch.py"),
         "--input-dir", "patient_input/Set-1_field_packets", "--limit", "1",
         "--execute", "--resume", "--run-dir", str(run_dir)],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 2
    assert "cannot change the graph contract flags" in proc.stdout


def test_resume_accepts_matching_graph_contract_flags():
    """Matching flags pass the guard; the case itself is not executed here.

    The runner would launch the real graph, so point it at a python that
    exits immediately instead of running a live case.
    """
    import subprocess
    import sys as _sys
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[2]
    run_dir = repo_root / "workspace" / "traces" / "batch_runs" / "_resume_guard_probe"
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "summary.json").write_text(json.dumps({
        "cases": [],
        "extra_graph_args": [],
    }))
    true_stub = repo_root / "workspace" / "traces" / "batch_runs" / "_true_stub.sh"
    true_stub.write_text("#!/bin/sh\nexit 0\n")
    true_stub.chmod(0o755)
    try:
        proc = subprocess.run(
            [_sys.executable, str(repo_root / "scripts" / "run_field_packet_batch.py"),
             "--input-dir", "patient_input/Set-1_field_packets", "--limit", "1",
             "--execute", "--resume", "--run-dir", str(run_dir),
             "--python", str(true_stub)],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0
        assert "cannot change the graph contract flags" not in proc.stdout
    finally:
        for item in run_dir.iterdir():
            item.unlink()
        run_dir.rmdir()
        true_stub.unlink()
