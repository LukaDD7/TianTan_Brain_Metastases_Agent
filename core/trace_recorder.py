"""
core/trace_recorder.py — V9 Complete Process Trace Recorder

Uses LangGraph's stream_mode='debug' to capture every node's input and
output delta without full-state serialization (O(N) per run, not O(N²)).

Each MDT run produces:
  - A JSONL trace file: one event per line (task_start, task_result, metadata)
  - A SQLite checkpoint file: full state queryable by thread_id
  - A summary JSON: human-readable final state snapshot

Usage:
    recorder = TraceRecorder(run_id="case_001", run_dir="workspace/traces")
    with recorder:
        for event in graph.stream(initial_state, config, stream_mode='debug'):
            recorder.record(event)
    recorder.save_summary(graph.get_state(config).values)
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional


class TraceRecorder:
    """Records every LangGraph debug event to JSONL + prints live summary."""

    def __init__(self, run_id: str, run_dir: str = "workspace/traces"):
        self.run_id = run_id
        self.run_dir = Path(run_dir)
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.trace_path = self.run_dir / f"{run_id}_trace.jsonl"
        self.summary_path = self.run_dir / f"{run_id}_summary.json"
        self._events: List[Dict] = []
        self._start_time = time.time()
        self._file = None

    def __enter__(self):
        self._file = open(self.trace_path, "w", encoding="utf-8")
        self._write_event({
            "type": "run_start",
            "run_id": self.run_id,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        })
        return self

    def __exit__(self, *args):
        elapsed = round(time.time() - self._start_time, 2)
        self._write_event({
            "type": "run_end",
            "run_id": self.run_id,
            "elapsed_seconds": elapsed,
            "total_events": len(self._events),
        })
        if self._file:
            self._file.close()
        print(f"\n📁 Trace saved: {self.trace_path} ({len(self._events)} events, {elapsed}s)")

    def _write_event(self, event: Dict):
        self._events.append(event)
        if self._file:
            self._file.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")
            self._file.flush()

    def record(self, debug_event: Dict) -> None:
        """Record one event from stream_mode='debug'."""
        t = debug_event.get("type")
        step = debug_event.get("step", "?")
        payload = debug_event.get("payload", {})
        timestamp = debug_event.get("timestamp", datetime.now(timezone.utc).isoformat())

        # Enrich and write
        enriched = {
            "step": step,
            "timestamp": timestamp,
            "type": t,
            "node": payload.get("name", ""),
            "task_id": payload.get("id", ""),
        }

        if t == "task":
            enriched["input_keys"] = list(payload.get("input", {}).keys())
            enriched["triggers"] = list(payload.get("triggers", []))
            self._write_event(enriched)
            # Live print
            node = payload.get("name", "")
            triggers = payload.get("triggers", [])
            print(f"  [{step:>3}] → {node:<35} triggers={triggers}")

        elif t == "task_result":
            result = payload.get("result", {})
            error = payload.get("error")
            enriched["output_delta"] = _summarise_delta(result)
            enriched["output_keys"] = list(result.keys()) if isinstance(result, dict) else []
            enriched["error"] = str(error) if error else None
            self._write_event(enriched)
            # Live print
            node = payload.get("name", "")
            delta_summary = _summarise_delta(result)
            status = "❌ ERROR" if error else "✅"
            print(f"  [{step:>3}]   {node:<35} {status} delta={delta_summary}")

        else:
            # checkpoint, metadata, etc.
            self._write_event(enriched)

    def save_summary(self, final_state: Dict) -> None:
        """Write human-readable final state snapshot with full per-SA provenance."""
        sa_outputs = final_state.get("sa_outputs", [])

        # Per-SA provenance breakdown (path, tools used, token spend)
        sa_details = []
        total_tokens_all = 0
        for rec in sa_outputs:
            usage = rec.get("token_usage") or {}
            total_tokens = usage.get("total_tokens", 0)
            total_tokens_all += total_tokens
            sa_details.append({
                "agent": rec.get("agent"),
                "path": rec.get("path", "unknown"),
                "extraction_method": rec.get("extraction_method", "unknown"),
                "tool_calls_made": rec.get("tool_calls_made", []),
                "tool_call_count": len(rec.get("tool_calls_made", [])),
                "internal_message_count": rec.get("internal_message_count", 0),
                "token_usage": usage,
                "total_tokens": total_tokens,
                "output_keys": list(rec.get("output", {}).keys()) if isinstance(rec.get("output"), dict) else [],
                "has_error": "_error" in (rec.get("output") or {}),
                "has_raw_text": "raw_text" in (rec.get("output") or {}),
            })

        summary = {
            "run_id": self.run_id,
            "elapsed_seconds": round(time.time() - self._start_time, 2),
            "total_events": len(self._events),
            "total_tokens_all_sa": total_tokens_all,
            # Routing
            "triage_flags": final_state.get("triage_flags"),
            "stage_1_agents": final_state.get("stage_1_agents"),
            "stage_2_agents": final_state.get("stage_2_agents"),
            # SA execution
            "sa_outputs_count": len(sa_outputs),
            "sa_agents": [o.get("agent") for o in sa_outputs],
            "sa_details": sa_details,
            # Validation
            "conflicts_detected": final_state.get("conflicts_detected"),
            "kendall_w_approx": final_state.get("kendall_w_approx"),
            "debate_logs_count": len(final_state.get("debate_logs", [])),
            # Audit
            "egr_score": final_state.get("egr_score"),
            "audit_passed": final_state.get("audit_passed"),
            # Gates
            "gate_1_passed": final_state.get("gate_1_passed"),
            "gate_2_passed": final_state.get("gate_2_passed"),
            "gate_3_passed": final_state.get("gate_3_passed"),
            "critical_violations": final_state.get("gate_3_critical_violations"),
            "message_count": len(final_state.get("messages", [])),
        }

        # Final report — extract from 9-module MDTFinalReport schema
        if final_state.get("final_report"):
            try:
                report = json.loads(final_state["final_report"])
                ps = report.get("patient_summary") or {}
                summary["final_report"] = {
                    "patient_summary": (
                        ps.get("primary_diagnosis", "") if isinstance(ps, dict) else str(ps)
                    )[:200],
                    "mdt_consensus": str(report.get("mdt_consensus", ""))[:200],
                    "radiation_plan": str(report.get("radiation_plan", ""))[:200],
                    "overall_confidence": str(report.get("overall_confidence", ""))[:120],
                    "citations_count": len(report.get("claim_citations", [])),
                    "modules_present": [
                        k for k in [
                            "patient_summary", "imaging_assessment", "primary_tumor_assessment",
                            "molecular_profile", "surgical_assessment", "radiation_plan",
                            "systemic_therapy_recommendation", "mdt_consensus",
                            "follow_up_protocol", "overall_confidence",
                        ] if report.get(k)
                    ],
                }
            except Exception:
                pass

        self.summary_path.write_text(
            json.dumps(summary, indent=2, ensure_ascii=False, default=str),
            encoding="utf-8"
        )
        print(f"📋 Summary saved: {self.summary_path}")
        _print_summary_table(summary)


def _summarise_delta(result: Any) -> Dict:
    """Compact representation of a node's output delta for live printing."""
    if not isinstance(result, dict):
        return {"raw": str(result)[:80]}
    out = {}
    for k, v in result.items():
        if isinstance(v, list):
            out[k] = f"[{len(v)} items]"
        elif isinstance(v, str) and len(v) > 60:
            out[k] = v[:60] + "..."
        elif isinstance(v, dict):
            out[k] = f"{{...{len(v)} keys}}"
        else:
            out[k] = v
    return out


def _print_summary_table(s: Dict) -> None:
    W = 65
    print(f"\n{'═'*W}")
    print(f"  Run: {s['run_id']}  ({s['elapsed_seconds']}s, {s['total_events']} events)")
    print(f"{'═'*W}")
    print(f"  triage_flags   : {s['triage_flags']}")
    print(f"  stage_1_agents : {s.get('stage_1_agents')}")
    print(f"  stage_2_agents : {s.get('stage_2_agents')}")
    print(f"  total_tokens   : {s.get('total_tokens_all_sa', '?')}")
    print(f"\n  {'AGENT':<32} {'PATH':<12} {'TOOLS':>5} {'MSGS':>4} {'TOKENS':>7}  EXTRACT")
    print(f"  {'-'*32} {'-'*12} {'-'*5} {'-'*4} {'-'*7}  {'-'*10}")
    for sa in s.get("sa_details", []):
        flag = " ⚠" if sa.get("has_error") or sa.get("has_raw_text") else ""
        print(
            f"  {sa['agent']:<32} {sa['path']:<12} {sa['tool_call_count']:>5} "
            f"{sa['internal_message_count']:>4} {sa['total_tokens']:>7}  {sa['extraction_method']}{flag}"
        )
    print(f"\n  conflicts      : {s['conflicts_detected']}  W={s['kendall_w_approx']}")
    print(f"  debate_logs    : {s['debate_logs_count']} entries")
    print(f"  EGR score      : {s['egr_score']}")
    print(f"  audit_passed   : {s['audit_passed']}")
    print(f"  Gate 1/2/3     : {s['gate_1_passed']} / {s['gate_2_passed']} / {s['gate_3_passed']}")
    if s.get("critical_violations"):
        print(f"  ⚠️  Critical    : {s['critical_violations']}")
    if s.get("final_report"):
        r = s["final_report"]
        print(f"\n  REPORT ({len(r.get('modules_present', []))}/10 modules):")
        print(f"    Patient      : {r.get('patient_summary', '')[:80]}")
        print(f"    Consensus    : {r.get('mdt_consensus', '')[:80]}")
        print(f"    Confidence   : {r.get('overall_confidence', '')[:80]}")
        print(f"    Citations    : {r['citations_count']}")
    print(f"{'═'*W}\n")


def make_sqlite_checkpointer(db_path: str) -> Any:
    """
    Create a SqliteSaver for persistent checkpoint storage.

    Uses check_same_thread=False so LangGraph's threading model works correctly.
    Each thread_id is one MDT session; checkpoints accumulate across restarts.
    With LangGraph 1.2, DeltaChannel makes this O(N) instead of O(N²).
    """
    from langgraph.checkpoint.sqlite import SqliteSaver
    conn = sqlite3.connect(db_path, check_same_thread=False)
    saver = SqliteSaver(conn)
    return saver


# ── Per-SA deepagents checkpointer ────────────────────────────────────────────
# Shared connection pool: one connection per SA db_path.
# Each SA uses a separate SQLite DB so their internal steps don't mix.
_SA_CHECKPOINTER_CACHE: Dict[str, Any] = {}


def get_sa_checkpointer(sa_name: str, run_dir: str) -> Any:
    """
    Return a SqliteSaver for a specific SA's internal deepagents trace.

    The SA's internal graph (create_deep_agent) will checkpoint every
    tool call, reasoning step, and message to this SQLite DB, giving
    full transparency into the SA's internal loop.

    DB path: <run_dir>/sa_traces/<sa_name>.db
    thread_id convention: the caller passes the MDT run_id as thread_id
    so SA traces are keyed by run.

    Cached: same connection reused across multiple calls for the same SA.
    """
    from langgraph.checkpoint.sqlite import SqliteSaver

    db_path = os.path.join(run_dir, "sa_traces", f"{sa_name.replace('-', '_')}.db")
    os.makedirs(os.path.dirname(db_path), exist_ok=True)

    if db_path not in _SA_CHECKPOINTER_CACHE:
        conn = sqlite3.connect(db_path, check_same_thread=False)
        _SA_CHECKPOINTER_CACHE[db_path] = SqliteSaver(conn)

    return _SA_CHECKPOINTER_CACHE[db_path]
