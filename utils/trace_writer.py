"""
utils/trace_writer.py
WP-9: Local structured trace writer for per-case JSONL audit trail.

Schema (every event):
    trace_id        : str           # uuid4 hex, shared across all spans in one case
    span_id         : str           # uuid4 hex, unique per event
    parent_span_id  : str | None
    case_id         : str           # patient_id
    agent_name      : str | None    # None for phase-level events
    phase           : str           # PhaseName value
    event_type      : str           # "phase_start" | "phase_end" | "agent_start" |
                                    #   "agent_end" | "tool_call" | "error"
    started_at      : str           # ISO8601
    ended_at        : str | None
    input_ref       : str | None    # file path or short descriptor, NOT raw content
    output_ref      : str | None    # file path or short descriptor, NOT raw content
    usage           : dict | None   # {input_tokens, output_tokens, cache_read_tokens}
    error           : str | None
    sdk_trace_id    : str | None    # OpenAI Agents SDK trace id if available

Design notes:
- Append-only JSONL (one JSON object per line, no array wrapping)
- Never writes PHI / raw patient text — input_ref/output_ref are paths or labels only
- Thread-safe via threading.Lock
- run_dir/traces/ created on init if absent
- close() is idempotent
"""

from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _new_id() -> str:
    """Generate a uuid4 hex string (32 hex chars, no dashes)."""
    return uuid.uuid4().hex


def _now_iso() -> str:
    """Current UTC time as ISO 8601 string with timezone."""
    return datetime.now(tz=timezone.utc).isoformat()


class TraceWriter:
    """
    Append-only, thread-safe JSONL writer for per-case execution traces.

    Usage (explicit):
        tw = TraceWriter(run_dir=Path("..."), case_id="patient-001")
        span_id = tw.begin_phase("Triage")
        tw.end_phase(span_id, "Triage")
        tw.close()

    Usage (context manager):
        with TraceWriter(run_dir=Path("..."), case_id="patient-001") as tw:
            span_id = tw.begin_phase("Triage")
            tw.end_phase(span_id, "Triage")
    """

    def __init__(
        self,
        run_dir: Path,
        case_id: str,
        trace_id: str | None = None,
    ) -> None:
        self._run_dir = Path(run_dir)
        self._case_id = case_id
        self._trace_id = trace_id if trace_id else _new_id()

        # Create traces/ subdirectory
        traces_dir = self._run_dir / "traces"
        traces_dir.mkdir(parents=True, exist_ok=True)

        self._trace_file = traces_dir / "local_trace.jsonl"
        self._lock = threading.Lock()
        self._fh = open(self._trace_file, "a", encoding="utf-8")
        self._closed = False

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _build_event(
        self,
        *,
        event_type: str,
        phase: str,
        span_id: str,
        agent_name: str | None = None,
        parent_span_id: str | None = None,
        started_at: str | None = None,
        ended_at: str | None = None,
        input_ref: str | None = None,
        output_ref: str | None = None,
        usage: dict[str, Any] | None = None,
        error: str | None = None,
        sdk_trace_id: str | None = None,
    ) -> dict[str, Any]:
        return {
            "trace_id": self._trace_id,
            "span_id": span_id,
            "parent_span_id": parent_span_id,
            "case_id": self._case_id,
            "agent_name": agent_name,
            "phase": phase,
            "event_type": event_type,
            "started_at": started_at or _now_iso(),
            "ended_at": ended_at,
            "input_ref": input_ref,
            "output_ref": output_ref,
            "usage": usage,
            "error": error,
            "sdk_trace_id": sdk_trace_id,
        }

    def _write(self, event: dict[str, Any]) -> None:
        """Thread-safe append of one JSON line to the trace file."""
        line = json.dumps(event, ensure_ascii=False) + "\n"
        with self._lock:
            if not self._closed:
                self._fh.write(line)
                self._fh.flush()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def begin_phase(
        self,
        phase: str,
        parent_span_id: str | None = None,
    ) -> str:
        """Write a phase_start event. Returns the new span_id."""
        span_id = _new_id()
        event = self._build_event(
            event_type="phase_start",
            phase=phase,
            span_id=span_id,
            parent_span_id=parent_span_id,
        )
        self._write(event)
        return span_id

    def end_phase(
        self,
        span_id: str,
        phase: str,
        *,
        error: str | None = None,
    ) -> None:
        """Write a phase_end event with ended_at set."""
        event = self._build_event(
            event_type="phase_end",
            phase=phase,
            span_id=span_id,
            ended_at=_now_iso(),
            error=error,
        )
        self._write(event)

    def begin_agent(
        self,
        agent_name: str,
        phase: str,
        parent_span_id: str | None = None,
    ) -> str:
        """Write an agent_start event. Returns the new span_id."""
        span_id = _new_id()
        event = self._build_event(
            event_type="agent_start",
            phase=phase,
            span_id=span_id,
            agent_name=agent_name,
            parent_span_id=parent_span_id,
        )
        self._write(event)
        return span_id

    def end_agent(
        self,
        span_id: str,
        agent_name: str,
        phase: str,
        *,
        output_ref: str | None = None,
        usage: dict[str, Any] | None = None,
        error: str | None = None,
        sdk_trace_id: str | None = None,
    ) -> None:
        """Write an agent_end event with ended_at set."""
        event = self._build_event(
            event_type="agent_end",
            phase=phase,
            span_id=span_id,
            agent_name=agent_name,
            ended_at=_now_iso(),
            output_ref=output_ref,
            usage=usage,
            error=error,
            sdk_trace_id=sdk_trace_id,
        )
        self._write(event)

    def log_tool_call(
        self,
        agent_name: str,
        phase: str,
        tool_name: str,
        parent_span_id: str | None = None,
    ) -> None:
        """Write a tool_call event (fire-and-forget, no returned span_id)."""
        span_id = _new_id()
        event = self._build_event(
            event_type="tool_call",
            phase=phase,
            span_id=span_id,
            agent_name=agent_name,
            parent_span_id=parent_span_id,
            # tool_name encoded in input_ref so it's queryable without PHI risk
            input_ref=tool_name,
        )
        self._write(event)

    def log_error(
        self,
        phase: str,
        error: str,
        agent_name: str | None = None,
        parent_span_id: str | None = None,
    ) -> None:
        """Write an error event."""
        span_id = _new_id()
        event = self._build_event(
            event_type="error",
            phase=phase,
            span_id=span_id,
            agent_name=agent_name,
            parent_span_id=parent_span_id,
            error=error,
        )
        self._write(event)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def close(self) -> None:
        """Flush and close the file handle. Idempotent."""
        with self._lock:
            if not self._closed:
                try:
                    self._fh.flush()
                    self._fh.close()
                finally:
                    self._closed = True

    def __enter__(self) -> "TraceWriter":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
