# ADR 0004 — Health checks and LLM outage semantics

- Status: accepted · Recorded: 2026-12-09
- Code: `app/api/system.py`, `app/agent/llm.py`, `app/agent/llm_health.py`, `app/health.py`, `app/agent/streaming.py`, `app/api/chat.py`

## Decision
- `/api/health` is ALWAYS HTTP 200. The Supervisor watchdog restarts the add-on on any other status; a 503 during an LLM outage would restart-loop the add-on while degraded mode is what should answer. The body carries the real state; trackers are read, never probed, there.
- LLM client timeouts: 300 s read (modest hardware), 3 s connect (a powered-off host must fail in seconds; never httpx defaults). One retry — the SDK default (2 with backoff) turns an outage into minutes.
- Outage = `httpx.TransportError` / `APIConnectionError` (incl. timeouts) / 5xx. A 401 from a key-protected server is a live server. llama.cpp's 503 "Loading model" stays down. Bad output is not an outage; a bug propagates and does not mark the LLM down.
- `ServiceHealth`: a passive `mark_down` wakes the loop to re-probe now. The probe's own failure does not (tight loop). unknown → up is the first probe, not a recovery. The wake event is created in `start()`, so constructing a tracker needs no running loop.
- After a failed model call, the text is NOT re-run through the degraded router: an action may already have run, and re-routing could fire it twice.
- The stream ends with an explanation, not a cut — the browser would only show a network error. Non-outage failures return a spoken-friendly message (Assist speaks it instead of an error tone).
- An `auto` provider unidentified at boot is re-resolved once; an explicit provider never changes. In-flight runs finish on the old agent.
