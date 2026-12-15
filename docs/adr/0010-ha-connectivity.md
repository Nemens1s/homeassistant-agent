# ADR 0010 — Home Assistant connectivity and boot behaviour

- Status: accepted · Recorded: 2026-12-09
- Code: `app/ha/websocket.py`, `app/ha/rest.py`, `app/main.py`, `app/startup.py`, `app/api/actions.py`

## Decision
- Desired subscriptions survive reconnects; `_active` maps only the current connection's ids. Resubscription iterates the live list by index so a `subscribe()` landing mid-send isn't lost. Event handlers run as tasks so a slow one never blocks the reader.
- The WS client is kept when HA is down at boot: it reconnects in the background, so tools degrade only until HA is up, not until restart. Availability probes and the glossary re-run on a cadence (glossary retries sooner until its first success; a repeated failure's traceback is logged once). Without the websocket, REST refreshes are skipped.
- `ai_*` script configs are cached briefly: list_actions, check_action and the fast-path menu each read every script per turn; the menu already tolerates that staleness. Script configs and `request_cached` registries use the shared `TtlCache` (ADR 0013).
- The fast path is built from the tool registry `startup.build_tools` just loaded, and stays off when that registry has no `trigger_action` (ADR 0014).
- `agent.*` loggers get a stdout handler: uvicorn configures only its own, so tool audit lines were silently dropped. Idempotent across repeated `create_app`.
- Static frontend mounted last so `/api/*` wins; the frontend uses relative fetch paths because HA ingress serves under a prefix.
