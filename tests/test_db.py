import sqlite3
import threading
from datetime import datetime, timedelta, timezone

import pytest

from app.audit import AuditSink
from app.db import connect, transaction
from app.i18n.store import LangOverlay
from app.memory.store import NoteStore
from app.retention import ThreadActivity

NOW = datetime(2026, 12, 14, 12, 0, tzinfo=timezone.utc)


def _lock_holder(path):
    holder = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    holder.execute("BEGIN IMMEDIATE")
    return holder


def test_connect_settings(tmp_path):
    conn = connect(str(tmp_path / "x.db"), schema="CREATE TABLE t (a INTEGER);")
    assert conn.isolation_level is None
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 0
    conn.close()


def test_connect_in_memory_for_empty_path():
    conn = connect("")
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "memory"
    conn.close()


def test_transaction_rolls_back_on_error(tmp_path):
    conn = connect(str(tmp_path / "x.db"), schema="CREATE TABLE t (a INTEGER);")
    with pytest.raises(RuntimeError):
        with transaction(conn):
            conn.execute("INSERT INTO t VALUES (1)")
            raise RuntimeError("boom")
    assert not conn.in_transaction
    assert conn.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 0
    conn.close()


def _count(path, table):
    conn = sqlite3.connect(path)
    try:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        conn.close()


def _audit_write(path):
    sink = AuditSink(path)

    def write():
        sink._write(("ts", "t", "tool", "", "", "", "{}", "ok", None, 0))

    return sink, write, "actions"


def _overlay_write(path):
    overlay = LangOverlay(path)

    def write():
        overlay.record("t", "xx", "orig", "en", None, None)

    return overlay, write, "lang_overlay"


def _note_write(path):
    store = NoteStore(path)

    def write():
        store.add_time_note(
            fire_at_local=NOW, expires_at_local=NOW + timedelta(hours=1),
            instruction="x", instruction_original=None, kind="once", language="en",
            now=NOW, source_thread_id=None)

    return store, write, "memory_notes"


def _activity_write(path):
    activity = ThreadActivity(path)
    sqlite3.connect(path).executescript(
        "CREATE TABLE checkpoints (thread_id TEXT, checkpoint_id TEXT);"
        "INSERT INTO checkpoints VALUES ('t', 'c1');")

    def write():
        activity.stale_threads(30, NOW)

    return activity, write, "thread_activity"


@pytest.mark.parametrize("make", [_audit_write, _overlay_write, _note_write, _activity_write])
def test_failed_write_under_lock_does_not_wedge_later_writes(tmp_path, make):
    path = str(tmp_path / "shared.db")
    store, write, table = make(path)
    store._conn.execute("PRAGMA busy_timeout=50")
    holder = _lock_holder(path)
    try:
        write()
    except sqlite3.OperationalError:
        pass
    assert not store._conn.in_transaction
    holder.execute("ROLLBACK")
    holder.close()
    assert _count(path, table) == 0
    write()
    assert not store._conn.in_transaction
    assert _count(path, table) == 1
    store.close()


def test_overlay_write_waits_for_a_lock_released_in_time(tmp_path):
    path = str(tmp_path / "shared.db")
    overlay = LangOverlay(path)
    overlay._conn.execute("PRAGMA busy_timeout=5000")
    holder = _lock_holder(path)
    release = threading.Timer(0.3, lambda: holder.execute("ROLLBACK"))
    release.start()
    overlay.record("t", "xx", "orig", "en", None, None)
    release.join()
    holder.close()
    assert _count(path, "lang_overlay") == 1
    overlay.close()


def test_transaction_commits(tmp_path):
    conn = connect(str(tmp_path / "x.db"), schema="CREATE TABLE t (a INTEGER);")
    with transaction(conn):
        conn.execute("INSERT INTO t VALUES (1)")
        conn.execute("INSERT INTO t VALUES (2)")
    assert not conn.in_transaction
    assert _count(str(tmp_path / "x.db"), "t") == 2
    conn.close()


def test_audit_fails_open_when_db_cannot_open(tmp_path, caplog):
    with caplog.at_level("WARNING", logger="agent.audit"):
        sink = AuditSink(str(tmp_path / "missing" / "audit.db"))
    assert sink.available is False
    assert any("audit log off" in r.getMessage() for r in caplog.records)
    sink.close()


async def test_disabled_audit_record_and_prune_are_noops(tmp_path):
    sink = AuditSink(str(tmp_path / "missing" / "audit.db"))
    await sink.record(thread_id="t", tool="x", entity_id="", domain="", service="",
                      params_json="{}", status="ok", error_code=None, duration_ms=0)
    assert await sink.prune(30, NOW) == 0


def test_thread_activity_raises_so_startup_can_turn_it_off(tmp_path):
    with pytest.raises(sqlite3.OperationalError):
        ThreadActivity(str(tmp_path / "missing" / "ckpt.db"))
