"""Terminal errors and local subprocess cancellation; no provider requests."""
import os
import signal
import subprocess
import sys
import time

import pytest

import scripts.run_field_packet_batch as batch


@pytest.mark.parametrize("output", [
    "patient 429503 has a timeout monitoring note",
    "APIConnectionError: historical failure; recovered",
    "Traceback (most recent call last):\nopenai.APIConnectionError: recovered\n"
    "No final report generated: deterministic gate rejected submission.\n",
    "Traceback (most recent call last):\nTypeError: bad state\n"
    "Additional clinical text:\nAPIConnectionError: historical issue already recovered\n",
    "Traceback (most recent call last):\nValueError: patient 429, timeout mentioned",
    "Traceback (most recent call last):\nopenai.APIConnectionError: old\n"
    "During handling of the above exception:\nTraceback (most recent call last):\nTypeError: broken state",
    "Traceback (most recent call last):\nhttpx.HTTPStatusError: Client error '400 Bad Request' for url 'https://local/503'",
    "Traceback (most recent call last):\nopenai.AuthenticationError: 429 in unrelated text",
])
def test_clinical_text_and_nontransport_terminal_errors_cannot_authorize_retry(output):
    assert batch._is_retryable_failure(output) is False


@pytest.mark.parametrize("error", [
    "openai.APIConnectionError: connection reset",
    "openai.APITimeoutError: request timed out",
    "openai.RateLimitError: exceeded",
    "utils.llm_factory.LLMStallTimeout: no activity",
    "httpx.ReadTimeout: stalled socket",
    "httpx.HTTPStatusError: Server error '503 Service Unavailable' for url 'https://local'",
])
def test_terminal_transport_exception_authorizes_bounded_retry(error):
    assert batch._is_retryable_failure("Traceback (most recent call last):\n" + error) is True


def test_real_langgraph_task_notes_preserve_terminal_transport_identity():
    import traceback
    from typing import TypedDict
    from langgraph.graph import END, START, StateGraph

    class State(TypedDict):
        value: str

    def failing_node(state):
        raise TimeoutError("local transport fixture")

    graph = StateGraph(State)
    graph.add_node("transport", failing_node)
    graph.add_edge(START, "transport")
    graph.add_edge("transport", END)
    try:
        graph.compile().invoke({"value": "local"})
    except TimeoutError:
        output = traceback.format_exc()
    assert "During task with name 'transport'" in output
    assert batch._is_retryable_failure(output) is True
    assert batch._is_retryable_failure(output + "Recovered; clinical review later failed\n") is False


def test_stream_cancellation_reaps_graph_and_terminates_its_descendant(tmp_path, monkeypatch):
    monkeypatch.setattr(batch, "REPO_ROOT", tmp_path)
    (tmp_path / "core").mkdir()
    (tmp_path / "core/v9_orchestrator_graph.py").write_text(
        "import os, subprocess, sys, time\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "print(f'READY {os.getpid()} {child.pid}', flush=True)\n"
        "time.sleep(60)\n")
    case = tmp_path / "case_Case1_patient_local_input.txt"
    case.write_text("local cancellation fixture")
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    processes = []
    original_popen = subprocess.Popen

    def popen(*args, **kwargs):
        proc = original_popen(*args, **kwargs)
        processes.append(proc)
        return proc

    def interrupt(line, **kwargs):
        if line.startswith("READY "):
            raise KeyboardInterrupt()

    monkeypatch.setattr(batch.subprocess, "Popen", popen)
    monkeypatch.setattr(batch, "print", interrupt, raising=False)
    started = time.monotonic()
    try:
        with pytest.raises(KeyboardInterrupt):
            batch._run_case(sys.executable, case, run_dir, 1, stream=True)
        assert time.monotonic() - started < 12
        assert processes[0].poll() is not None
        output = batch._log_path_for_case(case, run_dir, 1).read_text()
        _, leader, child = output.strip().split()
        assert int(leader) == processes[0].pid
        # A terminated descendant can briefly remain a zombie until adopted.
        state = subprocess.run(["ps", "-p", child, "-o", "stat="], capture_output=True, text=True)
        assert state.returncode != 0 or state.stdout.strip().startswith("Z")
        assert processes[0].stdout.closed
    finally:
        for proc in processes:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait(timeout=5)


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("leader_exits", [False, True])
def test_real_cli_sigterm_stops_graph_group_and_preserves_running_ledger(tmp_path, stream, leader_exits):
    import json
    import shutil
    (tmp_path / "scripts").mkdir()
    script = tmp_path / "scripts/run_field_packet_batch.py"
    shutil.copyfile(batch.__file__, script)
    (tmp_path / "core").mkdir()
    (tmp_path / "core/v9_orchestrator_graph.py").write_text(
        "import os, subprocess, sys, time\n"
        "code = 'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print(\"CHILD_READY\", flush=True); time.sleep(60)'\n"
        "child = subprocess.Popen([sys.executable, '-c', code])\n"
        "print(f'READY {os.getpid()} {child.pid}', flush=True)\n"
        + ("sys.exit(0)\n" if leader_exits else "time.sleep(60)\n"))
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    case = inputs / "case_Case1_patient_local_input.txt"
    case.write_text("local process fixture")
    run_dir = tmp_path / "run"
    cmd = [sys.executable, str(script), "--input-dir", "inputs", "--execute", "--run-dir", str(run_dir)]
    if stream:
        cmd.append("--stream")
    parent = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                              start_new_session=True)
    leader = child = None
    try:
        log = run_dir / f"{case.stem}.log"
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            output = log.read_text() if log.exists() else ""
            if "CHILD_READY" in output and "READY " in output:
                line = next(line for line in output.splitlines() if line.startswith("READY "))
                _, leader, child = line.split()
                break
            time.sleep(0.02)
        assert child is not None, "local graph did not start"
        parent.terminate()
        _, _ = parent.communicate(timeout=12)
        assert parent.returncode == 128 + signal.SIGTERM
        for pid in (leader, child):
            state = subprocess.run(["ps", "-p", pid, "-o", "stat="], capture_output=True, text=True)
            assert state.returncode != 0 or state.stdout.strip().startswith("Z")
        saved = json.loads((run_dir / "summary.json").read_text())
        assert saved["cases"][0]["attempt_state"] == "running"
        assert log.read_text() == output
    finally:
        for group in (parent.pid, int(leader) if leader else None):
            if group:
                try:
                    os.killpg(group, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        parent.communicate(timeout=5)
