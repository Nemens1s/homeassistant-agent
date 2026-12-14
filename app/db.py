"""The one way this app opens SQLite.

Every connection is autocommit (`isolation_level=None`): each statement is
its own transaction, so a connection never sits on a stale read snapshot.
The checkpoint and telemetry files are shared by several connections; in
the implicit-transaction mode a "database is locked" failure left the
transaction open and every later write on that connection failed too.
Writes that must land together use `transaction()`. The LangGraph
checkpointer opens its own aiosqlite connection and is not covered here.
See ADR 0009.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager

BUSY_TIMEOUT_S = 5.0


def connect(path: str, *, schema: str | None = None,
            check_same_thread: bool = False,
            timeout: float = BUSY_TIMEOUT_S) -> sqlite3.Connection:
    """Open `path` (":memory:" or "" for an in-memory DB) with the shared
    settings: autocommit, a busy timeout (5 s, SQLite's default), WAL for
    files, foreign keys on, and `schema` run with `executescript`. Several
    callers run on the event loop, where a lock wait stalls the whole app,
    so raise `timeout` only for a store that runs off the loop. Raises on
    failure; each caller decides whether that turns its feature off."""
    target = path or ":memory:"
    conn = sqlite3.connect(target, check_same_thread=check_same_thread,
                           isolation_level=None, timeout=timeout)
    try:
        if target != ":memory:":
            conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        if schema:
            conn.executescript(schema)
    except Exception:
        conn.close()
        raise
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Group several writes: BEGIN IMMEDIATE, then COMMIT, or ROLLBACK on
    any error so the connection is never left inside an open transaction.

    IMMEDIATE takes the write lock up front, so the busy timeout applies.
    A deferred BEGIN that reads first fails at once when it upgrades to a
    write while another connection holds the lock. Never call
    `executescript` inside: it commits the transaction silently."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    try:
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
