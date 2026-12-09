# ADR 0005 — Structural read-only guarantee; menu-only writes

- Status: accepted · Recorded: 2026-12-09
- Code: `app/ha/websocket.py`, `app/ha/rest.py`, `app/constants.py`, `app/config.py`, `app/tools/memory/*`, `app/tools/read/list_actions.py`

## Decision
- The WS client may send only allowlisted message types; the WS API can mutate HA, so restricting types makes read-only structural like REST. `entity_registry/get_entries` is allowed (read-only; the only command that returns aliases). UI-management commands are a separate list, not agent tools.
- The only subscription is `subscribe_trigger`: HA evaluates the trigger server-side, so the client receives exactly the changes it asked for, not the whole event bus.
- REST write domains are a fixed pair (automation, script) when `allow_actions` is on — writes are menu-only (`ai_*`), so this is not user-configurable.
- `ai_` prefixes are the single source of truth for trigger_action (enforcer) and list_actions (menu). A narrower prefix keeps dev/test stubs off the Needle menu.
- The notify script is compared by exact string, so "Script.AI_…" cannot slip onto trigger_action or the fast path; notifications go through `notify_user` only.
- Scheduling tools are READ tier: agent-local state, never HA. They refuse below tier 2 anyway — a scheduled task fires into a run that needs ACTION tier and would otherwise silently do nothing.
- `max_tier` is derived from `allow_actions`; tiers are internal.
