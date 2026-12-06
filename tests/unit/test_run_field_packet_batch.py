import hashlib
import json
import shutil
import sys
from pathlib import Path

import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from scripts.run_field_packet_batch import (
    _classify_case_output,
    _refresh_case_metadata_from_log,
    _should_skip_resume_case,
)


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


def test_classify_case_output_preserves_artifact_paths_with_spaces(tmp_path):
    report_path = tmp_path / "chemo 10" / "report.json"
    report_path.parent.mkdir()
    _write_pass_artifacts(report_path)
    output = f"""
🔑 LangGraph Session Thread ID: mdt_session_spaces
✅ MDT SESSION COMPLETE: ALL SAFETY GATES PASSED
📂 Saved structured JSON report to: {report_path}
📄 Saved clinician HTML report to: {report_path.with_suffix(".html")}
"""

    classified = _classify_case_output(output, 0)

    assert classified["quality_passed"] is True
    assert classified["report_json_path"] == str(report_path)
    assert classified["report_html_path"] == str(report_path.with_suffix(".html"))


def test_resume_refresh_repairs_previously_truncated_artifact_path(tmp_path):
    report_path = tmp_path / "chemo 10" / "report.json"
    report_path.parent.mkdir()
    _write_pass_artifacts(report_path)
    log_path = tmp_path / "case.log"
    log_path.write_text(f"""
✅ MDT SESSION COMPLETE: ALL SAFETY GATES PASSED
📂 Saved structured JSON report to: {report_path}
📄 Saved clinician HTML report to: {report_path.with_suffix(".html")}
""", encoding="utf-8")
    prior = {
        "returncode": 0,
        "completion_status": "gates_passed",
        "quality_passed": False,
        "report_json_path": str(tmp_path / "chemo"),
        "log_path": str(log_path),
    }

    refreshed = _refresh_case_metadata_from_log(prior)

    assert refreshed["quality_passed"] is True
    assert refreshed["report_json_path"] == str(report_path)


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
    report_path = tmp_path / "legacy_report.json"
    report_path.write_text(json.dumps({"legacy_clinical_report": "saved warning report"}))
    log_path = tmp_path / "case.log"
    log_path.write_text(
        f"""
📂 Saved structured JSON report to: {report_path}
""",
        encoding="utf-8",
    )
    prior = {"returncode": 0, "log_path": str(log_path)}

    assert _should_skip_resume_case(prior) is True
    assert prior["returncode"] == 0
    assert prior["completion_status"] == "saved_no_completion_banner"


def test_resume_does_not_skip_returncode_zero_without_report_confirmation():
    prior = {"returncode": 0}

    assert _should_skip_resume_case(prior) is False


def test_pharmacy_review_v1_flag_forwards_contract_flag_to_graph_cmd(tmp_path, monkeypatch):
    """The batch runner must be able to exercise the pharmacy-review contract.

    Without forwarding, every batch run silently uses the graph CLI default
    (legacy audit path) and never validates the feedback loop the batch is
    supposed to validate.
    """
    import scripts.run_field_packet_batch as batch

    monkeypatch.setattr(batch, "REPO_ROOT", tmp_path)
    run_dir = tmp_path / "batch"
    run_dir.mkdir(parents=True, exist_ok=True)
    repo_case = run_dir / "case_Case1_patient_1_input.txt"
    repo_case.write_text("leakage-controlled field packet", encoding="utf-8")

    class FakeProc:
        returncode = 0
        from io import StringIO
        stdout = StringIO("dry-run probe: no graph executed\n")

        def wait(self):
            return self.returncode

    def fake_run(cmd, **kwargs):
        fake_run.cmd = cmd
        return FakeProc()

    original_run = batch.subprocess.Popen
    batch.subprocess.Popen = fake_run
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
        artifact_dir = run_dir / "graph" / f"{repo_case.stem}.attempt1"
        assert fake_run.cmd[fake_run.cmd.index("--db") + 1] == str(artifact_dir / "session.db")
        assert fake_run.cmd[fake_run.cmd.index("--trace-dir") + 1] == str(artifact_dir / "traces")
        assert artifact_dir.is_dir()
        assert result["returncode"] == 0
        assert result["log_path"]
    finally:
        batch.subprocess.Popen = original_run
        shutil.rmtree(run_dir, ignore_errors=True)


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


def test_resume_refuses_to_change_input_dir(tmp_path):
    import subprocess
    import sys as _sys

    run_dir = tmp_path / "batch"
    run_dir.mkdir()
    (run_dir / "summary.json").write_text(json.dumps({
        "cases": [],
        "input_dir": "patient_input/Set-1_field_packets",
        "extra_graph_args": ["--pharmacy-review-v1"],
    }))
    proc = subprocess.run(
        [_sys.executable, str(PROJECT_ROOT / "scripts" / "run_field_packet_batch.py"),
         "--input-dir", "patient_input/Set-2_field_packets", "--case", "Case17",
         "--execute", "--resume", "--run-dir", str(run_dir), "--pharmacy-review-v1",
         "--python", str(tmp_path / "must-not-execute")],
        cwd=PROJECT_ROOT, capture_output=True, text=True, check=False,
    )

    assert proc.returncode == 2
    assert "cannot change the input directory" in proc.stdout
    assert "Running case_Case17" not in proc.stdout


def test_resume_infers_input_dir_from_legacy_case_paths(tmp_path):
    import subprocess
    import sys as _sys

    run_dir = tmp_path / "batch"
    run_dir.mkdir()
    (run_dir / "summary.json").write_text(json.dumps({
        "cases": [{
            "case_file": "patient_input/Set-1_field_packets/case_Case17_patient_715725_input.txt",
            "returncode": 1,
        }],
        "extra_graph_args": ["--pharmacy-review-v1"],
    }))
    proc = subprocess.run(
        [_sys.executable, str(PROJECT_ROOT / "scripts" / "run_field_packet_batch.py"),
         "--input-dir", "patient_input/Set-2_field_packets", "--case", "Case17",
         "--execute", "--resume", "--run-dir", str(run_dir), "--pharmacy-review-v1",
         "--python", str(tmp_path / "must-not-execute")],
        cwd=PROJECT_ROOT, capture_output=True, text=True, check=False,
    )

    assert proc.returncode == 2
    assert "cannot change the input directory" in proc.stdout


def test_resume_accepts_same_physical_input_dir_with_case_alias(tmp_path):
    import subprocess
    import sys as _sys

    run_dir = tmp_path / "batch"
    run_dir.mkdir()
    (run_dir / "summary.json").write_text(json.dumps({
        "cases": [],
        "input_dir": "patient_input/Set-1_field_packets",
        "extra_graph_args": [],
    }))
    true_stub = tmp_path / "true_stub.sh"
    true_stub.write_text("#!/bin/sh\nexit 0\n")
    true_stub.chmod(0o755)
    proc = subprocess.run(
        [_sys.executable, str(PROJECT_ROOT / "scripts" / "run_field_packet_batch.py"),
         "--input-dir", "patient_input/set-1_field_packets", "--limit", "1",
         "--execute", "--resume", "--run-dir", str(run_dir), "--python", str(true_stub)],
        cwd=PROJECT_ROOT, capture_output=True, text=True, check=False,
    )

    assert proc.returncode == 0, proc.stdout
    summary = json.loads((run_dir / "summary.json").read_text())
    assert summary["input_dir"] == "patient_input/Set-1_field_packets"
    assert summary["cases"][0]["case_file"].startswith("patient_input/Set-1_field_packets/")


def test_resume_accepts_matching_graph_contract_flags(tmp_path):
    """Matching flags pass the guard; the case itself is not executed here.

    The runner would launch the real graph, so point it at a python that
    exits immediately instead of running a live case.
    """
    import subprocess
    import sys as _sys
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[2]
    run_dir = tmp_path / "batch"
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "summary.json").write_text(json.dumps({
        "cases": [],
        "extra_graph_args": [],
    }))
    true_stub = tmp_path / "true_stub.sh"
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
        shutil.rmtree(run_dir, ignore_errors=True)
        true_stub.unlink(missing_ok=True)



def test_external_run_dir_uses_absolute_recoverable_paths(tmp_path):
    import subprocess

    run_dir = tmp_path / "external_batch"
    true_stub = tmp_path / "true_stub.sh"
    true_stub.write_text("#!/bin/sh\nexit 0\n")
    true_stub.chmod(0o755)
    proc = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "scripts" / "run_field_packet_batch.py"),
         "--input-dir", "patient_input/Set-1_field_packets", "--limit", "1",
         "--execute", "--run-dir", str(run_dir), "--python", str(true_stub)],
        cwd=PROJECT_ROOT, capture_output=True, text=True, check=False)

    assert proc.returncode == 0, proc.stdout
    summary = json.loads((run_dir / "summary.json").read_text())
    assert summary["run_dir"] == str(run_dir)
    log_path = Path(summary["cases"][0]["log_path"])
    assert log_path.is_absolute()
    assert log_path.parent == run_dir
    assert log_path.exists()

    summary["cases"][0].pop("completion_status")
    log_path.write_text("Saved structured JSON report to: missing/report.json\n")
    (run_dir / "summary.json").write_text(json.dumps(summary))
    resumed = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "scripts" / "run_field_packet_batch.py"),
         "--input-dir", "patient_input/Set-1_field_packets", "--limit", "1",
         "--execute", "--resume", "--run-dir", str(run_dir), "--python", str(true_stub)],
        cwd=PROJECT_ROOT, capture_output=True, text=True, check=False)
    assert resumed.returncode == 0, resumed.stdout
    assert "already saved:" not in resumed.stdout
    refreshed = json.loads((run_dir / "summary.json").read_text())
    assert [row["attempt"] for row in refreshed["cases"]] == [1, 2]


@pytest.fixture
def synthetic_batch(tmp_path, monkeypatch):
    from scripts import run_field_packet_batch as batch

    monkeypatch.setattr(batch, "REPO_ROOT", tmp_path)
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    case = inputs / "case_Case1_patient_synthetic_input.txt"
    case.write_text("Synthetic test case")
    graph = tmp_path / "core" / "v9_orchestrator_graph.py"
    graph.parent.mkdir()
    graph.write_text("import json, sys\nprint(json.dumps(sys.argv[1:]))\n")
    run_dir = tmp_path / "batch"

    def invoke(*args):
        monkeypatch.setattr(sys, "argv", ["run_field_packet_batch.py", "--execute",
                                         "--input-dir", "inputs", "--run-dir", str(run_dir), *args])
        return batch.main()

    return invoke, run_dir, str(case.relative_to(tmp_path))


@pytest.mark.parametrize("explicit_model,expected_model", [
    (None, "boyue/deepseek-v4-pro-0813"),
    ("boyue/qwen3.8-max", "boyue/qwen3.8-max"),
])
def test_new_batch_persists_model_args_and_resume_reuses_them(synthetic_batch, capsys,
                                                            explicit_model, expected_model):
    invoke, run_dir, _ = synthetic_batch
    models = ["--brain-model", expected_model, "--sa-model", expected_model]
    options = ["--pharmacy-review-v1"]
    assert invoke(*options, *(models if explicit_model else [])) == 0
    summary_path = run_dir / "summary.json"
    original = summary_path.read_bytes()
    assert json.loads(original)["extra_graph_args"] == options + models

    assert invoke(*options, "--resume", "--sa-model", "boyue/other-model") == 2
    assert "cannot change the saved text models" in capsys.readouterr().out
    assert summary_path.read_bytes() == original

    assert invoke(*options, "--resume") == 0
    assert json.loads(summary_path.read_text())["extra_graph_args"] == options + models
    logs = sorted(run_dir.glob("*.log"))
    assert len(logs) == 2
    assert all(json.loads(log.read_text())[-5:] == options + models for log in logs)


@pytest.mark.parametrize("orphaned_attempt", [False, True])
def test_legacy_resume_requires_both_model_args_before_dispatch(synthetic_batch, capsys, orphaned_attempt):
    invoke, run_dir, case = synthetic_batch
    run_dir.mkdir()
    if orphaned_attempt:
        (run_dir / "graph" / f"{Path(case).stem}.attempt1").mkdir(parents=True)
    cases = [] if orphaned_attempt else [{"case_file": case, "returncode": 1}]
    summary_path = run_dir / "summary.json"
    summary_path.write_text(json.dumps({
        "cases": cases, "extra_graph_args": [],
    }))
    original = summary_path.read_bytes()
    models = ["--brain-model", "azure/fixture-brain", "--sa-model", "azure/fixture-specialist"]
    for model_args in ([], models[:2]):
        assert invoke("--resume", *model_args) == 2
        assert "Supply the original --brain-model and --sa-model" in capsys.readouterr().out
        assert summary_path.read_bytes() == original
        assert not list(run_dir.glob("*.log"))

    assert invoke("--resume", *models) == 0
    saved = json.loads(summary_path.read_text())
    assert saved["extra_graph_args"] == models
    assert saved["cases"][-1]["attempt"] == 2
    assert json.loads(next(run_dir.glob("*.log")).read_text())[-4:] == models


def test_completed_legacy_batch_can_resume_without_claiming_a_model(synthetic_batch, capsys):
    invoke, run_dir, case = synthetic_batch
    run_dir.mkdir()
    report = run_dir / "report.json"
    _write_pass_artifacts(report)
    summary_path = run_dir / "summary.json"
    summary_path.write_text(json.dumps({"cases": [{
        "case_file": case, "returncode": 0, "report_json_path": str(report),
    }]}))

    assert invoke("--resume") == 0
    assert "already saved" in capsys.readouterr().out
    assert "extra_graph_args" not in json.loads(summary_path.read_text())
    assert not list(run_dir.glob("*.log"))


@pytest.mark.parametrize("option,value", [("--brain-model", ""), ("--sa-model", " ")])
def test_blank_model_is_rejected_before_creating_a_batch(synthetic_batch, option, value):
    invoke, run_dir, _ = synthetic_batch
    with pytest.raises(SystemExit) as exc:
        invoke(option, value)
    assert exc.value.code == 2
    assert not run_dir.exists()
