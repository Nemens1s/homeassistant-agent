# ADR 0009 — SQLite persistence and telemetry plumbing

- Status: accepted · Recorded: 2026-12-09
- Code: `app/memory/store.py`, `app/retention.py`, `app/main.py`, `app/startup.py`, `app/api/chat.py`, `app/telemetry/*`

## Decision
- `NoteStore` uses autocommit. The checkpoint DB is shared; a write from a stale snapshot fails with "database is locked", and in implicit-transaction mode that left the transaction open so every later write failed.
- Notes and the language overlay share the checkpoint DB file.
- Retention: child tables first (FK to `requests`); threads pruned only when durable; the retention task stops before the checkpointer closes. No checkpoints table = nothing ever saved.
- The root `invoke_agent` span is made CURRENT across the whole stream so child spans share its trace id; otherwise orphan spans become phantom empty `requests` rows. Manual `.end()` in `finally`.
- The SQLite exporter sorts root spans first in a batch to avoid stubs; a child exported before its parent creates a stub later promoted.
- A second DB connection serves labels/snapshots (the exporter's is owned by BatchSpanProcessor).
- LangSmith env vars are cleared: nothing leaves the LAN.
- Thumbs-down without a correction is not exported — nothing to assert.
- Request context resolution records `gosling.context.duration_ms` and `gosling.context.status` (`resolved` / `timeout` / `error`) on the root span, so a timeout is not mistaken for a lookup that found nobody.
