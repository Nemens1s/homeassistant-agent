# ADR 0009 — SQLite persistence and telemetry plumbing

- Status: accepted · Recorded: 2026-12-09
- Code: `app/db.py`, `app/audit.py`, `app/i18n/store.py`, `app/memory/store.py`, `app/retention.py`, `app/main.py`, `app/startup.py`, `app/api/chat.py`, `app/telemetry/*`

## Decision
- Every SQLite connection the app opens itself comes from `app.db.connect`: autocommit, WAL for files, `foreign_keys=ON`. The LangGraph checkpointer is the exception: it opens its own aiosqlite connection (implicit transactions, 5 s timeout) on the shared checkpoint DB. In implicit-transaction mode a "database is locked" failure left the transaction open so every later write failed; autocommit avoids that.
- Busy timeout is 5 s. The overlay, thread activity and telemetry snapshot connection run on the event loop, and the checkpointer holds the write lock across an `await`, so a longer wait only freezes the app longer. `NoteStore` keeps 10 s.
- Writes that must land together (exporter batch, telemetry prune, thread-activity refresh, overlay row + trim, schema version bump) use `app.db.transaction`, which opens with `BEGIN IMMEDIATE` so a read-then-write waits for the lock instead of failing at once. The exporter aborts the whole batch on the first SQLite error. Migrations run only when the stored version is behind; they are not atomic (`executescript` commits).
- Opening a store fails open everywhere: notes, overlay, audit and thread activity log once and turn their feature off. The audit log too — a failing audit write is already swallowed (the action happened), so an unopenable audit DB must not stop startup; `/api/health` reports `audit: false` so it is not silent, and the stdout log stays the live record.
- Notes and the language overlay share the checkpoint DB file.
- Retention: child tables first (FK to `requests`); threads pruned only when durable; the retention task stops before the checkpointer closes. No checkpoints table = nothing ever saved.
- The root `invoke_agent` span is made CURRENT across the whole stream so child spans share its trace id; otherwise orphan spans become phantom empty `requests` rows. Manual `.end()` in `finally`.
- The SQLite exporter sorts root spans first in a batch to avoid stubs; a child exported before its parent creates a stub later promoted.
- A second DB connection serves labels/snapshots (the exporter's is owned by BatchSpanProcessor).
- LangSmith env vars are cleared: nothing leaves the LAN.
- Thumbs-down without a correction is not exported — nothing to assert.
- Request context resolution records `gosling.context.duration_ms` and `gosling.context.status` (`resolved` / `timeout` / `error`) on the root span, so a timeout is not mistaken for a lookup that found nobody.
