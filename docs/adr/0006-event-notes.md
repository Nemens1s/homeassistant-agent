# ADR 0006 — Event-triggered notes fire at most once and mostly without the LLM

- Status: accepted · Recorded: 2026-12-09
- Code: `app/events/listener.py`, `app/events/runner.py`, `app/memory/store.py`, `app/events/clock.py`, `app/startup.py`

## Decision
- A note is marked fired BEFORE the run: a crash mid-run must not fire it twice.
- The AI-actions switch is checked before marking: with it off, notes stay pending (and may still fire before expiry) and no LLM runs.
- Restart noise (to/from unavailable/unknown) is not a transition; `to: None` means real state changes only, attribute-only updates ignored.
- Due time uses `<=`: a tick missed during a reconnect fires on the next one. Clock values are stored so string order == time order. A time note this late expires (`ge=1`; 0 would expire on its own tick).
- State match: `to_state` holds `|`-separated states (any-of), wrapped in `|` on both sides so only whole states match. Enum labels ("Segment cleaning") and fixed-domain UI labels ("Returning to dock") are mapped to raw states; `any` is an explicit choice (a small model left it empty and the note fired on any change).
- Direct path: a saved action/reminder runs without the LLM. Suppression is decided in the runner, sentence by sentence. The confirmation is trigger_action's `confirmation` sentence (ADR 0003); the reminder sentence is unchanged. A fresh loop guard per task (two tasks with the same action both run). One failing task never stops the others or reaches the listener.
- LLM fallback: one `events` thread; earlier `[EVENT]` messages are done and never acted on again. A task's whitespace is collapsed so it can't start a line that looks like a harness instruction. Oldest task's language is the batch language.
