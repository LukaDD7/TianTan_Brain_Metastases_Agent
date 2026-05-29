"""Unit tests for core/trace_recorder.py — uses tmp_path, no real LLM."""
import json
import tempfile
from pathlib import Path
import pytest


class TestTraceRecorder:
    def test_context_manager_creates_trace_file(self, tmp_path):
        from core.trace_recorder import TraceRecorder
        run_dir = tmp_path / "run_001"
        run_dir.mkdir()
        rec = TraceRecorder(run_id="test-run", run_dir=str(run_dir))
        with rec:
            # record() expects LangGraph debug event dict:
            # {"type": "task", "step": N, "payload": {"name": ..., "input": {}, "triggers": []}}
            rec.record({
                "type": "task",
                "step": 1,
                "payload": {"name": "node_triage", "input": {"x": 1}, "triggers": ["start"]},
            })
            rec.record({
                "type": "task_result",
                "step": 1,
                "payload": {"name": "node_triage", "result": {"y": 2}, "error": None},
            })
        # JSONL trace file should exist (named <run_id>_trace.jsonl)
        trace_files = list(run_dir.glob("*.jsonl"))
        assert len(trace_files) == 1

    def test_trace_file_has_correct_jsonl_format(self, tmp_path):
        from core.trace_recorder import TraceRecorder
        run_dir = tmp_path / "run_001b"
        run_dir.mkdir()
        with TraceRecorder(run_id="test-run-fmt", run_dir=str(run_dir)) as rec:
            rec.record({
                "type": "task",
                "step": 1,
                "payload": {"name": "node_triage", "input": {}, "triggers": []},
            })
        trace_file = list(run_dir.glob("*.jsonl"))[0]
        lines = trace_file.read_text().splitlines()
        # Must have at least: run_start event + our event (+ run_end on exit)
        assert len(lines) >= 2
        for line in lines:
            parsed = json.loads(line)
            assert "type" in parsed

    def test_none_update_does_not_crash(self, tmp_path):
        from core.trace_recorder import TraceRecorder
        run_dir = tmp_path / "run_002"
        run_dir.mkdir()
        rec = TraceRecorder(run_id="test-run-2", run_dir=str(run_dir))
        with rec:
            # aggregate nodes may return None or near-empty events
            rec.record({"type": "checkpoint", "step": 0, "payload": {}})
            rec.record({"type": "metadata", "step": "?", "payload": {}})

    def test_run_start_event_written_automatically(self, tmp_path):
        from core.trace_recorder import TraceRecorder
        run_dir = tmp_path / "run_003"
        run_dir.mkdir()
        with TraceRecorder(run_id="test-run-3", run_dir=str(run_dir)):
            pass
        trace_file = list(run_dir.glob("*.jsonl"))[0]
        events = [json.loads(l) for l in trace_file.read_text().splitlines()]
        types = [e["type"] for e in events]
        assert "run_start" in types

    def test_run_end_event_written_on_exit(self, tmp_path):
        from core.trace_recorder import TraceRecorder
        run_dir = tmp_path / "run_004"
        run_dir.mkdir()
        with TraceRecorder(run_id="test-run-4", run_dir=str(run_dir)):
            pass
        trace_file = list(run_dir.glob("*.jsonl"))[0]
        events = [json.loads(l) for l in trace_file.read_text().splitlines()]
        types = [e["type"] for e in events]
        assert "run_end" in types

    def test_save_summary_writes_json(self, tmp_path):
        from core.trace_recorder import TraceRecorder
        run_dir = tmp_path / "run_005"
        run_dir.mkdir()
        rec = TraceRecorder(run_id="test-run-5", run_dir=str(run_dir))
        with rec:
            pass
        # save_summary is called separately with a final_state dict
        rec.save_summary({
            "triage_flags": {"emergent": False},
            "stage_1_agents": ["imaging"],
            "stage_2_agents": [],
            "sa_outputs": [],
            "conflicts_detected": 0,
            "kendall_w_approx": None,
            "debate_logs": [],
            "egr_score": 0.9,
            "audit_passed": True,
            "gate_1_passed": True,
            "gate_2_passed": True,
            "gate_3_passed": True,
            "gate_3_critical_violations": [],
            "messages": [],
            "final_report": None,
        })
        summary_files = list(run_dir.glob("*summary*.json"))
        assert len(summary_files) >= 1
        summary = json.loads(summary_files[0].read_text())
        assert "run_id" in summary
        assert summary["run_id"] == "test-run-5"

    def test_task_event_records_node_name(self, tmp_path):
        from core.trace_recorder import TraceRecorder
        run_dir = tmp_path / "run_006"
        run_dir.mkdir()
        with TraceRecorder(run_id="test-run-6", run_dir=str(run_dir)) as rec:
            rec.record({
                "type": "task",
                "step": 2,
                "payload": {"name": "node_imaging_sa", "input": {"patient_input": "data"}, "triggers": ["triage"]},
            })
        trace_file = list(run_dir.glob("*.jsonl"))[0]
        events = [json.loads(l) for l in trace_file.read_text().splitlines()]
        task_events = [e for e in events if e.get("type") == "task"]
        assert len(task_events) == 1
        assert task_events[0]["node"] == "node_imaging_sa"

    def test_task_result_event_records_output_delta(self, tmp_path):
        from core.trace_recorder import TraceRecorder
        run_dir = tmp_path / "run_007"
        run_dir.mkdir()
        with TraceRecorder(run_id="test-run-7", run_dir=str(run_dir)) as rec:
            rec.record({
                "type": "task_result",
                "step": 2,
                "payload": {
                    "name": "node_imaging_sa",
                    "result": {"sa_outputs": [{"agent": "imaging", "output": {}}]},
                    "error": None,
                },
            })
        trace_file = list(run_dir.glob("*.jsonl"))[0]
        events = [json.loads(l) for l in trace_file.read_text().splitlines()]
        result_events = [e for e in events if e.get("type") == "task_result"]
        assert len(result_events) == 1
        assert "output_delta" in result_events[0]


class TestMakeSqliteCheckpointer:
    def test_returns_sqlite_saver(self, tmp_path):
        from core.trace_recorder import make_sqlite_checkpointer
        db_path = str(tmp_path / "test.db")
        cp = make_sqlite_checkpointer(db_path)
        assert cp is not None

    def test_sqlite_saver_has_put_or_aget(self, tmp_path):
        from core.trace_recorder import make_sqlite_checkpointer
        db_path = str(tmp_path / "test2.db")
        cp = make_sqlite_checkpointer(db_path)
        # SqliteSaver should expose checkpoint interface
        assert hasattr(cp, "put") or hasattr(cp, "aget")

    def test_creates_db_file(self, tmp_path):
        from core.trace_recorder import make_sqlite_checkpointer
        db_path = str(tmp_path / "test3.db")
        make_sqlite_checkpointer(db_path)
        assert Path(db_path).exists()


class TestGetSaCheckpointer:
    def test_returns_checkpointer(self, tmp_path):
        from core.trace_recorder import get_sa_checkpointer
        cp = get_sa_checkpointer("imaging-sa", str(tmp_path))
        assert cp is not None

    def test_creates_sa_traces_dir(self, tmp_path):
        from core.trace_recorder import get_sa_checkpointer
        get_sa_checkpointer("neurosurgery-sa", str(tmp_path))
        assert (tmp_path / "sa_traces").exists()

    def test_caching_returns_same_instance(self, tmp_path):
        from core.trace_recorder import get_sa_checkpointer
        cp1 = get_sa_checkpointer("molecular-sa", str(tmp_path))
        cp2 = get_sa_checkpointer("molecular-sa", str(tmp_path))
        assert cp1 is cp2
