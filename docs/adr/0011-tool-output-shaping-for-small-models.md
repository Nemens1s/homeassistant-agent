# ADR 0011 — Tool schemas and output shaped for a small model

- Status: accepted · Recorded: 2026-12-09
- Code: `app/tools/read/*`, `app/tools/memory/*`, `app/tools/helpers/timerange.py`, `app/tools/adapter.py`

## Decision
- Enumerated parameters are Literals (JSON-schema enums) with short lists: every extra value is a choice a small model can get wrong. Uncommon values are omitted on purpose; extend when a real query needs one.
- Scheduling tools accept 6pm / 18.00 / 18:00h rather than bouncing `invalid_params` for another full model call.
- `get_areas` topology lists device names, never entity ids (too many for large installs).
- `get_entity_state`: capabilities are listed after live scalar values; scalars get the attribute slots first.
- `search_entities` drops filler words ("the" is in "weather"), caps before building rows, and includes diagnostic entities so a match shows its area. A group must not hide its members.
- `get_battery_status` returns an alias legend so "<name>'s battery" maps to a person.
- Device and area filters intersect.
- A tool may derive its schema from runtime context (e.g. `load_skill`'s enum from files) with a static fallback.
- Error suggestions are best-effort and never mask the real error; the adapter is the terminal guard — nothing escapes into the agent loop.
- Degraded commands use a fresh loop guard per call: two identical commands in a row must both run.
