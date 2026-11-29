#!/usr/bin/env python3
"""
scripts/query_session_state.py — TiantanBM MDT Session State Inspector

Usage:
  PYTHONPATH=. /opt/anaconda3/envs/tiantan_mac/bin/python scripts/query_session_state.py --session 7c9d79e3

This script uses the official compiled LangGraph checkpointer API to load the
deserialized state values from `workspace/traces/mdt_sessions.db` for a given
session thread ID, eliminating the need to parse binary pickle blocks manually.
"""

import sys
import os
import argparse
import contextlib
import io
import json
import sqlite3
from pathlib import Path

# Enforce project root on PATH
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from core.v9_orchestrator_graph import build_v9_mdt_graph, infer_patient_identity


def resolve_session_thread_id(db_path: str, session_id: str) -> str:
    """Resolve frozen-run IDs before applying the legacy session prefix."""
    expected = session_id if session_id.startswith("mdt_session_") else f"mdt_session_{session_id}"
    # A live checkpointer commits into WAL; immutable readers silently miss it.
    with contextlib.closing(sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        threads = [row[0] for row in conn.execute("select distinct thread_id from checkpoints")]
    for candidate in (session_id, expected):
        if candidate in threads:
            return candidate
    raise ValueError(f"Could not resolve {session_id}; available threads: {sorted(threads)}")


def read_session_snapshot(db_path: str, thread_id: str):
    """Apply graph reducers/pending writes using a physically read-only saver."""
    from langgraph.checkpoint.sqlite import SqliteSaver

    class ReadOnlySqliteSaver(SqliteSaver):
        def setup(self):
            # Inspection requires an existing schema; never initialize/migrate it.
            pass

    with contextlib.closing(sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro",
                                           uri=True, check_same_thread=False)) as conn:
        app = build_v9_mdt_graph(db_path=None)
        app.checkpointer = ReadOnlySqliteSaver(conn)
        return app.get_state({"configurable": {"thread_id": thread_id}})


def format_separator(title: str, char: str = "=", width: int = 80) -> str:
    padding = (width - len(title) - 2) // 2
    left = char * padding
    right = char * (width - len(title) - 2 - padding)
    return f"\n{left} {title} {right}\n"


def _find_matching_patient_file(patient_input: str) -> str:
    text = (patient_input or "").strip()
    if not text:
        return ""
    patterns = ("**/case_*_patient_*_input.txt", "**/patient_*_input.txt")
    for pattern in patterns:
        for path in (_PROJECT_ROOT / "patient_input").glob(pattern):
            try:
                if path.read_text(encoding="utf-8").strip() == text:
                    return str(path.relative_to(_PROJECT_ROOT))
            except Exception:
                continue
    return ""


def query_and_print_session(session_id: str, db_path: str):
    # Resolve the actual frozen-run ID before applying the legacy prefix.
    thread_id = resolve_session_thread_id(db_path, session_id)

    print(f"🔍 Loading session '{thread_id}' from SQLite: {db_path}...")

    if not Path(db_path).exists():
        print(f"❌ Error: Database file not found at {db_path}")
        sys.exit(1)

    try:
        state = read_session_snapshot(db_path, thread_id)
    except Exception as e:
        print(f"❌ Error while fetching state from checkpointer: {e}")
        sys.exit(1)

    if not state.values:
        print(f"❌ Warning: No state values found for thread ID: {thread_id}")
        print("This might happen if the session ID is incorrect or wasn't persisted properly.")
        sys.exit(1)

    vals = state.values

    inferred_source = vals.get("patient_source_file") or _find_matching_patient_file(vals.get("patient_input", ""))
    inferred_identity = infer_patient_identity(
        patient_input=vals.get("patient_input", ""),
        source_file=inferred_source or None,
    )
    patient_id = vals.get("patient_id") or inferred_identity.get("patient_id")
    visit_label = vals.get("patient_visit_label") or inferred_identity.get("patient_visit_label")
    source_file = vals.get("patient_source_file") or inferred_identity.get("patient_source_file")
    print(format_separator("0. PATIENT IDENTITY", "#"))
    print(f"🧾 Patient ID       : {patient_id or 'N/A'}")
    print(f"🏷️  Case Label       : {visit_label or 'N/A'}")
    print(f"📄 Source File      : {source_file or 'N/A'}")
    if not vals.get("patient_id") and patient_id:
        print("ℹ️  Identity was inferred from the persisted patient_input; older sessions may not store it as a state key.")

    # ── 1. Patient Input ──────────────────────────────────────────────────────
    print(format_separator("1. PATIENT INPUT", "#"))
    print(vals.get("patient_input", "N/A").strip())

    # ── 2. Triage & Activated Agents ──────────────────────────────────────────
    print(format_separator("2. TRIAGE FLAGS & ACTIVATED AGENTS", "#"))
    print(f"🏥 Triage Flags: {json.dumps(vals.get('triage_flags', {}), ensure_ascii=False, indent=2)}")
    print(f"🧪 Stage 1 Diagnostic Agents: {vals.get('stage_1_agents', [])}")
    print(f"💊 Stage 2 Therapeutic Agents: {vals.get('stage_2_agents', [])}")

    # ── 3. Raw SA Outputs ─────────────────────────────────────────────────────
    print(format_separator("3. RAW SPECIALIST AGENT (SA) OUTPUTS", "#"))
    sa_outputs = vals.get("sa_outputs", [])
    if not sa_outputs:
        print("No raw SA outputs aggregated in this session state.")
    else:
        print(f"Found {len(sa_outputs)} raw SA report(s):")
        for i, entry in enumerate(sa_outputs):
            agent = entry.get("agent", "Unknown")
            path = entry.get("path", "N/A")
            method = entry.get("extraction_method", "N/A")
            token_usage = entry.get("token_usage", {})
            raw_output = entry.get("output", {})

            print(format_separator(f"SA #{i+1}: [{agent}]", "-"))
            print(f"⚙️  Metadata: path={path} | extraction_method={method} | total_tokens={token_usage.get('total_tokens', 'N/A')}")
            print(json.dumps(raw_output, ensure_ascii=False, indent=2))

    # ── 4. Conflict Records & Stats ───────────────────────────────────────────
    print(format_separator("4. CROSS-AGENT CONFLICTS & AGREEMENT STATS", "#"))
    print(f"📐 Kendall's W (Categorical Approx)  : {vals.get('kendall_w_approx', 'N/A')}")
    print(f"📐 Mean Pairwise Cohen's Kappa (κ)   : {vals.get('pairwise_kappa', 'N/A')}")
    print(f"⚖️  Conflicts Detected Count         : {vals.get('conflicts_detected', 0)}")

    conflict_records = vals.get("conflict_records", [])
    if not conflict_records:
        print("\nNo hard conflict_records were produced. Check Kendall's W / Kappa above for agreement strength; this does not imply unanimous KDP consensus.")
    else:
        print(f"\nDetailed Conflict Records ({len(conflict_records)}):")
        print(json.dumps(conflict_records, ensure_ascii=False, indent=2))

    # ── 5. Debate logs ────────────────────────────────────────────────────────
    print(format_separator("5. STRUCTURED DEBATE LOGS", "#"))
    debate_logs = vals.get("debate_logs", [])
    if not debate_logs:
        print("No debate logs recorded for this session.")
    else:
        for entry in debate_logs:
            print(f"💬 {entry}")

    # ── 6. Evidence Audit Results ──────────────────────────────────────────────
    print(format_separator("6. EVIDENCE AUDIT & QUALITY METRICS", "#"))
    print(f"🛡️  EGR (Evidence Grounding Rate)    : {vals.get('egr_score', 'N/A')}")
    print(f"🛡️  Audit Passed Verification        : {vals.get('audit_passed', 'N/A')}")

    audit_res = vals.get("audit_result", {})
    if not audit_res:
        print("\nNo EBM audit results found in this state.")
    else:
        print("\nRaw Auditor Output JSON:")
        print(json.dumps(audit_res, ensure_ascii=False, indent=2))

    # ── 7. Safety Gates ────────────────────────────────────────────────────────
    print(format_separator("7. CLINICAL SAFETY GATES", "#"))
    print(f"🔒 Gate 1 Passed (EBM & Quality)     : {vals.get('gate_1_passed', 'N/A')}")
    print(f"🔒 Gate 2 Passed (Structure)         : {vals.get('gate_2_passed', 'N/A')}")
    print(f"🔒 Gate 3 Passed (15 Safety deads)   : {vals.get('gate_3_passed', 'N/A')}")
    print(f"🚨 Gate 3 Critical Violations        : {vals.get('gate_3_critical_violations', [])}")

    safety_json = vals.get("safety_audit_json")
    if safety_json:
        try:
            print("\nGate 3 Full Safety Audit Report:")
            print(json.dumps(json.loads(safety_json), ensure_ascii=False, indent=2))
        except Exception:
            print(f"\nGate 3 Safety Audit Raw Text: {safety_json}")

    # ── 8. Final Synthesis MDT Report ─────────────────────────────────────────
    print(format_separator("8. FINAL SYNTHESIZED MDT REPORT (9 MODULES)", "#"))
    final_report = vals.get("final_report")
    if not final_report:
        print("❌ Error: No final synthesized report found. MDT may have failed at a safety gate.")
    else:
        try:
            report_dict = json.loads(final_report)
            print(json.dumps(report_dict, ensure_ascii=False, indent=2))
        except Exception:
            print(final_report)

    print(format_separator("INSPECTION END", "#"))


def main():
    parser = argparse.ArgumentParser(
        description="Inspect full state and raw SA outputs of a TiantanBM MDT session from SQLite."
    )
    parser.add_argument(
        "--session", "-s",
        type=str,
        required=True,
        help="Hex session/thread ID (e.g., 7c9d79e3 or mdt_session_7c9d79e3)"
    )
    parser.add_argument(
        "--db", "-d",
        type=str,
        default="workspace/traces/mdt_sessions.db",
        help="Path to SQLite checkpointer database (default: workspace/traces/mdt_sessions.db)"
    )
    parser.add_argument(
        "--out", "-o",
        type=str,
        default=None,
        help=(
            "Output Markdown path. Defaults to "
            "workspace/traces/<session>/session_state.md"
        ),
    )
    parser.add_argument(
        "--print",
        dest="print_stdout",
        action="store_true",
        help="Also print the full inspection to stdout.",
    )
    args = parser.parse_args()

    thread_id = resolve_session_thread_id(args.db, args.session)
    out_path = Path(args.out) if args.out else Path("workspace/traces") / thread_id / "session_state.md"

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        query_and_print_session(args.session, args.db)
    content = buf.getvalue()

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(content, encoding="utf-8")
    print(f"✅ Session state inspection written to: {out_path}")

    if args.print_stdout:
        print(content, end="")


if __name__ == "__main__":
    main()
