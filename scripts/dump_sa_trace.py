#!/usr/bin/env python3
"""
Dump specialist deepagent traces from LangGraph SQLite checkpoints.

Examples:
  PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python scripts/dump_sa_trace.py \
    --session a52fd1f2 --agent all --out workspace/traces/mdt_session_a52fd1f2/sa_trace_dump.json

  PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python scripts/dump_sa_trace.py \
    --session mdt_session_a52fd1f2 --agent primary-oncology-specialist --pretty

This reads only the per-SA databases under workspace/traces/sa_traces. It does
not modify checkpoint state.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


DEFAULT_AGENTS = [
    "imaging-specialist",
    "primary-oncology-specialist",
    "molecular-pathology-specialist",
    "neurosurgery-specialist",
    "radiation-oncology-specialist",
    "oncology-pharmacy-specialist",
    "evidence-auditor",
]


def _resolve_thread_id(db_path: Path, session: str, agent: str) -> str:
    """Resolve actual frozen-run IDs before applying the legacy prefix."""
    expected = f"/{agent}"
    try:
        with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            threads = [row[0] for row in conn.execute("select distinct thread_id from writes where thread_id like ?", (f"%{expected}",))]
    except sqlite3.OperationalError as exc:
        if "no such table: writes" not in str(exc):
            raise
        # A still-initializing SA may have a zero-byte/empty SQLite file.
        # Let dump_agent return its ordinary read error instead of aborting all agents.
        return f"{session}/{agent}"
    candidates = [f"{session}/{agent}"]
    if not session.startswith("mdt_session_"):
        candidates.append(f"mdt_session_{session}/{agent}")
    for candidate in candidates:
        if candidate in threads:
            return candidate
    raise ValueError(f"Could not resolve thread for {session}/{agent}; available: {sorted(threads)}")


def _thread_id(session: str, agent: str) -> str:
    session_id = session if session.startswith("mdt_session_") else f"mdt_session_{session}"
    return f"{session_id}/{agent}"


def _db_path(trace_dir: Path, agent: str) -> Path:
    return trace_dir / "sa_traces" / f"{agent.replace('-', '_')}.db"


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    if isinstance(value, tuple):
        return [_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if hasattr(value, "model_dump"):
        return _jsonable(value.model_dump())
    if hasattr(value, "dict"):
        return _jsonable(value.dict())
    return str(value)


def _message_to_record(message: Any) -> dict[str, Any]:
    content = getattr(message, "content", None)
    tool_calls = getattr(message, "tool_calls", None) or []
    invalid_tool_calls = getattr(message, "invalid_tool_calls", None) or []
    return {
        "type": type(message).__name__,
        "name": getattr(message, "name", None),
        "id": getattr(message, "id", None),
        "content": _jsonable(content),
        "tool_calls": _jsonable(tool_calls),
        "invalid_tool_calls": _jsonable(invalid_tool_calls),
        "tool_call_id": getattr(message, "tool_call_id", None),
        "additional_kwargs": _jsonable(getattr(message, "additional_kwargs", {}) or {}),
        "response_metadata": _jsonable(getattr(message, "response_metadata", {}) or {}),
    }


def _load_rows(db_path: Path, thread_id: str) -> list[sqlite3.Row]:
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True,
                                check_same_thread=False)) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute(
        """
        select rowid, checkpoint_id, task_id, idx, channel, type, value
        from writes
        where thread_id=?
        order by rowid asc
        """,
        (thread_id,),
        ).fetchall()


def dump_agent(session: str, agent: str, trace_dir: Path) -> dict[str, Any]:
    from langgraph.checkpoint.sqlite import SqliteSaver

    db_path = _db_path(trace_dir, agent)
    thread_id = f"{session}/{agent}"
    result: dict[str, Any] = {
        "agent": agent,
        "thread_id": thread_id,
        "db_path": str(db_path),
        "exists": db_path.exists(),
        "messages": [],
        "structured_responses": [],
        "writes_summary": {},
        "tool_calls": [],
        "errors": [],
    }
    if not db_path.exists():
        result["errors"].append(f"database not found: {db_path}")
        return result

    try:
        thread_id = _resolve_thread_id(db_path, session, agent)
        result["thread_id"] = thread_id
        # Only the serializer is needed below; no connection is retained.
        with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True,
                                    check_same_thread=False)) as conn:
            saver = SqliteSaver(conn)
        rows = _load_rows(db_path, thread_id)
        if not rows:
            result["errors"].append(f"no writes for resolved thread_id: {thread_id}")
    except Exception as exc:
        result["errors"].append(f"failed to resolve/open/read db: {exc}")
        return result

    result["writes_summary"] = dict(Counter(str(row["channel"]) for row in rows))
    seen_message_ids: set[str] = set()
    seen_structured = set()

    for row in rows:
        typ = row["type"]
        value = row["value"]
        if value is None:
            continue
        try:
            obj = saver.serde.loads_typed((typ, value))
        except Exception as exc:
            result["errors"].append(
                f"deserialize failed rowid={row['rowid']} channel={row['channel']}: {exc}"
            )
            continue

        channel = row["channel"]
        if channel == "messages":
            sequence = obj if isinstance(obj, list) else [obj]
            for message in sequence:
                rec = _message_to_record(message)
                dedup_key = str(rec.get("id") or f"{row['rowid']}:{len(result['messages'])}")
                if dedup_key in seen_message_ids:
                    continue
                seen_message_ids.add(dedup_key)
                result["messages"].append(rec)
                for call in rec.get("tool_calls") or []:
                    result["tool_calls"].append({
                        "message_id": rec.get("id"),
                        "message_type": rec.get("type"),
                        "name": call.get("name") if isinstance(call, dict) else None,
                        "args": call.get("args") if isinstance(call, dict) else None,
                        "id": call.get("id") if isinstance(call, dict) else None,
                    })
        elif channel == "structured_response":
            payload = _jsonable(obj)
            key = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
            if key in seen_structured:
                continue
            seen_structured.add(key)
            result["structured_responses"].append(payload)

    result["message_count"] = len(result["messages"])
    result["tool_call_count"] = len(result["tool_calls"])
    result["structured_response_count"] = len(result["structured_responses"])
    result["tool_call_names"] = dict(Counter(
        call.get("name") or "unknown" for call in result["tool_calls"]
    ))
    return result


def dump_session(session: str, agents: list[str], trace_dir: Path) -> dict[str, Any]:
    selected = DEFAULT_AGENTS if agents == ["all"] else agents
    return {
        "session": session if session.startswith("mdt_session_") else f"mdt_session_{session}",
        "trace_dir": str(trace_dir),
        "agents": [dump_agent(session, agent, trace_dir) for agent in selected],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Dump per-SA deepagent checkpoint traces.")
    parser.add_argument("--session", "-s", required=True, help="Session id, with or without mdt_session_ prefix.")
    parser.add_argument(
        "--agent",
        "-a",
        action="append",
        default=None,
        help="Agent name to dump. Repeatable. Use 'all' for all default SAs.",
    )
    parser.add_argument(
        "--trace-dir",
        default="workspace/traces",
        help="Trace directory containing sa_traces/ (default: workspace/traces).",
    )
    parser.add_argument("--out", "-o", help="Optional JSON output path.")
    parser.add_argument("--pretty", action="store_true", help="Pretty-print full JSON to stdout.")
    args = parser.parse_args()

    agents = args.agent or ["all"]
    data = dump_session(args.session, agents, Path(args.trace_dir))

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Wrote {out_path}")

    for agent in data["agents"]:
        print(
            f"{agent['agent']}: messages={agent.get('message_count', 0)} "
            f"structured={agent.get('structured_response_count', 0)} "
            f"tools={agent.get('tool_call_count', 0)} {agent.get('tool_call_names', {})}"
        )
        for err in agent.get("errors", [])[:3]:
            print(f"  warning: {err}")

    if args.pretty:
        print(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
