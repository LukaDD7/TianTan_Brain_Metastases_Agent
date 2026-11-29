import json
import subprocess
import sys
from pathlib import Path

from .helpers import SYNTHETIC_CASE


ROOT = Path(__file__).resolve().parents[2]
FIXTURE = Path(__file__).parent / "fixtures" / "synthetic_case.txt"


def test_cli_generates_report_and_returns_zero(tmp_path):
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "mdt_v10.cli",
            "--test-mode",
            "-f",
            str(FIXTURE),
            "--out",
            str(tmp_path),
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        timeout=30,
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
    run_dirs = [item for item in tmp_path.iterdir() if item.is_dir()]
    assert len(run_dirs) == 1
    assert (run_dirs[0] / "report.html").is_file()
    metadata = json.loads((run_dirs[0] / "run.json").read_text())
    assert metadata["execution_status"] == "completed"
    assert metadata["clinical_approval"] is False


def test_cli_returns_one_for_unrecoverable_input(tmp_path):
    empty = tmp_path / "empty.txt"
    empty.write_text("", encoding="utf-8")
    output = tmp_path / "output"

    completed = subprocess.run(
        [sys.executable, "-m", "mdt_v10.cli", "--test-mode", "-f", str(empty), "--out", str(output)],
        cwd=ROOT,
        text=True,
        capture_output=True,
        timeout=30,
    )

    assert completed.returncode == 1
    run_dirs = list(output.iterdir())
    assert len(run_dirs) == 1
    assert json.loads((run_dirs[0] / "run.json").read_text())["execution_status"] == "failed"
    assert not (run_dirs[0] / "report.json").exists()
