"""Persistent action audit: SQLite rows for tier-2 tool calls.
Stdout logging remains the live view; this survives addon restarts so
"what did the agent do last Tuesday" has an answer. A failing audit write
is logged and swallowed — the action already happened and the envelope
must still reach the model. A database that cannot be opened turns the
audit off with one warning instead of stopping startup, for the same
reason (ADR 0009). Rows older than `audit_retention_days` are
deleted daily by app/retention.py."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from datetime import datetime, timedelta, timezone

from app.db import connect

log = logging.getLogger("agent.audit")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    tool TEXT NOT NULL,
    entity_id TEXT,
    domain TEXT,
    service TEXT,
    params_json TEXT,
    status TEXT NOT NULL,
    error_code TEXT,
    duration_ms INTEGER
)
"""


class AuditSink:
    def __init__(self, db_path: str):
        self._conn: sqlite3.Connection | None = None
        self._lock = asyncio.Lock()
        if not db_path:
            return
        try:
            self._conn = connect(db_path, schema=_SCHEMA)
        except Exception:
            log.warning("audit: database unavailable at %s — audit log off", db_path, exc_info=True)

    @property
    def available(self) -> bool:
        return self._conn is not None

    async def record(self, *, thread_id: str, tool: str, entity_id: str,
                     domain: str, service: str, params_json: str,
                     status: str, error_code: str | None, duration_ms: int) -> None:
        if self._conn is None:
            return
        row = (datetime.now(timezone.utc).isoformat(timespec="seconds"),
               thread_id, tool, entity_id, domain, service, params_json,
               status, error_code, duration_ms)
        try:
            async with self._lock:
                await asyncio.to_thread(self._write, row)
        except Exception:
            log.exception("audit write failed (tool=%s)", tool)

    def _write(self, row: tuple) -> None:
        self._conn.execute(
            "INSERT INTO actions (ts, thread_id, tool, entity_id, domain, service,"
            " params_json, status, error_code, duration_ms)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", row)

    async def prune(self, days: int, now: datetime) -> int:
        """Delete rows older than `days` (0 keeps all). Shares the write lock
        and worker thread with record(): one connection, never interleaved."""
        if self._conn is None or days <= 0:
            return 0
        cutoff = (now - timedelta(days=days)).isoformat(timespec="seconds")
        async with self._lock:
            return await asyncio.to_thread(self._delete_before, cutoff)

    def _delete_before(self, cutoff: str) -> int:
        cur = self._conn.execute("DELETE FROM actions WHERE ts < ?", (cutoff,))
        return cur.rowcount

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None
