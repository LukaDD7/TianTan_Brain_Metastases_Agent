"""Readers must see committed WAL while its writer remains open."""
import sqlite3

import pytest

from scripts.dump_sa_trace import _load_rows, _resolve_thread_id
from scripts.query_session_state import resolve_session_thread_id


@pytest.mark.parametrize("filename", ["session.db", "session #1?trace.db"])
def test_readers_see_active_wal_and_remain_readonly(tmp_path, filename):
    db = tmp_path / filename
    writer = sqlite3.connect(db)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.executescript("CREATE TABLE checkpoints(thread_id TEXT);"
                             "CREATE TABLE writes(thread_id TEXT, checkpoint_id TEXT, task_id TEXT,"
                             "idx INTEGER, channel TEXT, type TEXT, value BLOB);")
        writer.execute("INSERT INTO checkpoints VALUES ('frozen-case')")
        writer.execute("INSERT INTO writes VALUES (?, 'cp', 'task', 0, 'messages', 'json', ?)",
                       ("frozen-case/imaging-specialist", b'[]'))
        writer.commit()
        # Writer stays open: there is deliberately no final checkpoint/close.
        assert resolve_session_thread_id(str(db), "frozen-case") == "frozen-case"
        assert _resolve_thread_id(db, "frozen-case", "imaging-specialist") == "frozen-case/imaging-specialist"
        rows = _load_rows(db, "frozen-case/imaging-specialist")
        assert len(rows) == 1
        assert rows[0]["channel"] == "messages"
        assert writer.execute("SELECT count(*) FROM writes").fetchone()[0] == 1
        with pytest.raises(ValueError, match="Could not resolve"):
            resolve_session_thread_id(str(db), "wrong-case")
        with pytest.raises(ValueError, match="Could not resolve"):
            _resolve_thread_id(db, "wrong-case", "imaging-specialist")
    finally:
        writer.close()


def test_inspection_does_not_create_missing_database(tmp_path):
    path = tmp_path / "missing.db"
    with pytest.raises(sqlite3.OperationalError):
        resolve_session_thread_id(str(path), "unknown")
    assert not path.exists()


def test_all_trace_agents_cover_the_specialist_registry():
    from core.sa_configs import SA_CONFIGS
    from scripts.dump_sa_trace import DEFAULT_AGENTS
    assert set(DEFAULT_AGENTS) == set(SA_CONFIGS)
    assert len(DEFAULT_AGENTS) == len(set(DEFAULT_AGENTS))


def test_all_trace_dump_isolates_an_unrelated_optional_agent_database(tmp_path):
    from scripts.dump_sa_trace import dump_session, DEFAULT_AGENTS
    folder = tmp_path / "sa_traces"
    folder.mkdir()
    db = folder / "oncology_pharmacy_specialist.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE writes(thread_id TEXT)")
        conn.execute("INSERT INTO writes VALUES ('another-session/oncology-pharmacy-specialist')")
    result = dump_session("requested-session", ["all"], tmp_path)
    assert len(result["agents"]) == len(DEFAULT_AGENTS)
    pharmacy = next(r for r in result["agents"] if r["agent"] == "oncology-pharmacy-specialist")
    assert pharmacy["thread_id"] == "requested-session/oncology-pharmacy-specialist"
    assert pharmacy["messages"] == []
    assert any("Could not resolve" in error for error in pharmacy["errors"])


def test_full_snapshot_reader_preserves_state_without_any_database_write(tmp_path, monkeypatch):
    import scripts.query_session_state as inspector
    from langgraph.checkpoint.sqlite import SqliteSaver
    from langgraph.graph import StateGraph, START, END
    from core.v9_state import MDTState

    db = tmp_path / "snapshot.db"
    graph = StateGraph(MDTState)
    graph.add_node("local", lambda state: {"patient_id": "local-id"})
    graph.add_edge(START, "local")
    graph.add_edge("local", END)
    with SqliteSaver.from_conn_string(str(db)) as saver:
        graph.compile(checkpointer=saver).invoke(
            {"patient_input": "local fixture"}, {"configurable": {"thread_id": "exact"}})

    before = db.read_bytes()
    original_connect = sqlite3.connect
    statements = []

    def monitored_connect(*args, **kwargs):
        assert kwargs.get("uri") is True and "mode=ro" in args[0]
        conn = original_connect(*args, **kwargs)
        conn.set_trace_callback(statements.append)
        return conn

    monkeypatch.setattr(inspector.sqlite3, "connect", monitored_connect)
    snapshot = inspector.read_session_snapshot(str(db), "exact")
    assert snapshot.values["patient_id"] == "local-id"
    assert snapshot.values["patient_input"] == "local fixture"
    assert not any(sql.lstrip().upper().startswith(("CREATE", "INSERT", "UPDATE", "DELETE", "PRAGMA"))
                   for sql in statements)
    assert db.read_bytes() == before
