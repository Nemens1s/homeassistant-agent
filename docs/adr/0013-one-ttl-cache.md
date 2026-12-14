# ADR 0013 — One shared TTL cache

- Status: accepted · Recorded: 2026-12-14
- Code: `app/cache.py`, `app/tools/helpers/person_map.py`, `app/needle/menu.py`, `app/agent/middleware/watched_entities.py`, `app/agent/middleware/action_match_middleware.py`, `app/ha/rest.py`, `app/ha/websocket.py`

## Context
Six short-lived caches were written by hand, and each had only some of the right behaviour. Some let concurrent misses each fetch. One cached a block made of failed reads for its full TTL. Some took the timestamp before the fetch, so the TTL shrank by the fetch time. Only one could be tested with a fake clock. The same gaps kept coming up in reviews.

## Decision
- Every TTL cache in `app/` is a `TtlCache` (`app/cache.py`). It can be keyed or hold one value.
- Concurrent misses share one load. The load runs as its own task and callers await it through `asyncio.shield`, so a caller that times out stops waiting but the load still finishes and fills the cache.
- A failure is never cached: the load raised, or `is_ok` rejected the value (for example, a person map that could not be read). A watched-entities block where no entity was read is kept only for a few seconds, separately, so a slow or down home costs one read every few seconds, not one on every model call.
- The timestamp is taken after the load. `clear()` (on a websocket disconnect) also stops a load already in flight from filling the cache, and keeps a reference to that load until it finishes.
- The clock can be injected, including through `RestClient` and `WebSocketClient`, so tests don't sleep.
- A failure backoff is not a cache: the action matcher keeps a `_failed_at` timestamp read through an injected clock. It relies on `MenuProvider`, which already shares one in-flight fetch between callers.
- Watched entities are read with one `list_states()` filtered by id. Against a live home (about 480 entities), that took about 10 ms, against about 60 ms for 30 parallel `get_state` calls and about 125 ms for 30 sequential ones.

## Consequences
A new short-lived cache uses `TtlCache`. `git grep -n "monotonic() -" app` should find only timing code. A cache with different needs, such as serving stale values while refreshing, adds that option to `TtlCache` instead of writing its own cache.
