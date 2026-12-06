import datetime as dt
import subprocess
from unittest.mock import patch

import pytest

from scripts.run_frozen_field_packet_batch import (
    command_for, case_path, run_case, source_receipt,
)


def test_ten_default_cases_resolve_to_exactly_one_independent_packet():
    for number in (17, 19, 20, 21, 24, 28, 33, 38, 43, 45):
        path = case_path(number)
        assert path.is_file() and f"case_Case{number}_" in path.name


def test_every_case_has_new_db_thread_trace_and_fixed_evidence_contract(tmp_path):
    case = case_path(20)
    cmd = command_for("/opt/anaconda3/envs/tiantan_mac/bin/python", case,
                      tmp_path, 20, "frozen-case20-r1")
    text = " ".join(cmd)
    for option in ("--pharmacy-review-v1", "--evidence-profile doctor-full-v1",
                   "--evidence-reliability v1", "--knowledge-cutoff 2026-10-20",
                   "--brain-model boyue/deepseek-v4-pro-0813",
                   "--sa-model boyue/deepseek-v4-pro-0813"):
        assert option in text
    assert str(tmp_path / "case20/session.db") in cmd
    assert str(tmp_path / "case20/traces") in cmd
    assert cmd[cmd.index("--thread") + 1] == "frozen-case20-r1"


def test_source_receipt_rejects_dirty_tracked_tree_without_claiming_clean(monkeypatch):
    monkeypatch.setattr(subprocess, "check_output", lambda *args, **kwargs: (
        "abc123\n" if "rev-parse" in args[0] else " M core/example.py\n"))
    receipt = source_receipt()
    assert receipt["git_commit"] == "abc123"
    assert receipt["tracked_working_tree_clean"] is False
    assert receipt["tracked_changes"] == [" M core/example.py"]
    assert len(receipt["working_tree_fingerprint"]) == 64


def test_wall_clock_timeout_stops_case_process_group_and_preserves_receipt(tmp_path):
    with patch("scripts.run_frozen_field_packet_batch.subprocess.Popen") as popen, \
         patch("scripts.run_frozen_field_packet_batch.os.killpg") as killpg:
        process = popen.return_value
        process.pid = 12345
        process.wait.side_effect = [subprocess.TimeoutExpired("cmd", 1), -15]
        process.returncode = -15
        result = run_case("/python", case_path(17), tmp_path, 17, "frozen", 1)
    assert result["timed_out"] is True
    assert result["execution_status"] == "timeout"
    assert result["returncode"] == -15
    killpg.assert_called_once_with(12345, 15)
    assert (tmp_path / "case17/run.log").exists()


@pytest.mark.parametrize("code,expected", [(0, "process_exited"), (2, "process_exited")])
def test_process_exit_is_not_misreported_as_quality_validation(tmp_path, code, expected):
    with patch("scripts.run_frozen_field_packet_batch.subprocess.Popen") as popen:
        popen.return_value.wait.return_value = code
        result = run_case("/python", case_path(19), tmp_path, 19, "frozen", 30)
    assert result["execution_status"] == expected
    assert result["clinical_quality_validated"] is False


def test_sleep_can_delay_but_cannot_bypass_wall_clock_deadline(tmp_path):
    """CLOCK_MONOTONIC pauses in macOS sleep; the case budget must not."""
    times = iter([100.0] * 10)
    with patch("scripts.run_frozen_field_packet_batch.subprocess.Popen") as popen, \
         patch("scripts.run_frozen_field_packet_batch.os.killpg") as killpg, \
         patch("scripts.run_frozen_field_packet_batch.time.monotonic", side_effect=lambda: next(times)), \
         patch("scripts.run_frozen_field_packet_batch.time.sleep"), \
         patch("scripts.run_frozen_field_packet_batch.dt.datetime", wraps=dt.datetime) as clock:
        clock.now.side_effect = [
            dt.datetime(2026, 11, 5, tzinfo=dt.timezone.utc),
            dt.datetime(2026, 11, 5, 7, tzinfo=dt.timezone.utc),
            dt.datetime(2026, 11, 5, 7, tzinfo=dt.timezone.utc),
        ]
        process = popen.return_value
        process.pid = 12345
        def wait(timeout=None):
            if timeout == 30:
                raise subprocess.TimeoutExpired("cmd", timeout)
            return -15
        process.wait.side_effect = wait
        process.returncode = -15
        result = run_case("/python", case_path(19), tmp_path, 19, "frozen", 30)
    assert result["timed_out"] is True
    assert result["execution_status"] == "timeout"
    assert result["duration_seconds"] > 30
    killpg.assert_called_once_with(12345, 15)


def test_wall_clock_rollback_cannot_bypass_monotonic_deadline(tmp_path):
    times = iter([100.0, 100.0, 131.0, 131.0])
    started = dt.datetime(2026, 11, 5, tzinfo=dt.timezone.utc)
    with patch("scripts.run_frozen_field_packet_batch.subprocess.Popen") as popen, \
         patch("scripts.run_frozen_field_packet_batch.os.killpg") as killpg, \
         patch("scripts.run_frozen_field_packet_batch.time.monotonic", side_effect=lambda: next(times)), \
         patch("scripts.run_frozen_field_packet_batch.dt.datetime", wraps=dt.datetime) as clock:
        clock.now.side_effect = [started, started - dt.timedelta(hours=7), started]
        process = popen.return_value
        process.pid = 12345
        process.wait.side_effect = [subprocess.TimeoutExpired("cmd", 30), -15]
        process.returncode = -15
        result = run_case("/python", case_path(19), tmp_path, 19, "frozen", 30)
    assert result["timed_out"] is True
    assert result["execution_status"] == "timeout"
    assert process.wait.call_args_list[0].kwargs["timeout"] == pytest.approx(30)
    killpg.assert_called_once_with(12345, 15)


def test_resume_after_sleep_before_timeout_uses_remaining_not_new_budget(tmp_path):
    times = iter([100.0, 100.01, 100.02, 100.03, 100.04])
    with patch("scripts.run_frozen_field_packet_batch.subprocess.Popen") as popen, \
         patch("scripts.run_frozen_field_packet_batch.os.killpg") as killpg, \
         patch("scripts.run_frozen_field_packet_batch.time.monotonic", side_effect=lambda: next(times)), \
         patch("scripts.run_frozen_field_packet_batch.time.sleep") as sleep, \
         patch("scripts.run_frozen_field_packet_batch.dt.datetime", wraps=dt.datetime) as clock:
        clock.now.side_effect = [
            dt.datetime(2026, 11, 5, tzinfo=dt.timezone.utc),
            dt.datetime(2026, 11, 5, 0, 0, 0, microsecond=10000, tzinfo=dt.timezone.utc),
            dt.datetime(2026, 11, 5, 0, 0, 0, microsecond=10000, tzinfo=dt.timezone.utc),
        ]
        popen.return_value.wait.return_value = 0
        popen.return_value.returncode = 0
        result = run_case("/python", case_path(19), tmp_path, 19, "frozen", 30)
    assert result["returncode"] == 0
    assert result["timed_out"] is False
    assert popen.return_value.wait.call_args.kwargs["timeout"] == pytest.approx(29.99, abs=0.001)
    killpg.assert_not_called()


def test_real_subprocess_wall_clock_timeout_terminates_process_group(tmp_path):
    result = run_case("/opt/anaconda3/envs/tiantan_mac/bin/python", case_path(19),
                      tmp_path, 19, "real-timeout", 0.2)
    assert result["timed_out"] is True
    assert result["returncode"] != 0
    assert result["duration_seconds"] < 15
