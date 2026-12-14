"""One async TTL cache, keyed or single-value, shared by every short-lived
cache in the app.

- Concurrent misses on one key share one load. The load runs as its own task
  and callers wait on it through `asyncio.shield`, so a caller's timeout
  abandons the wait, not the load: a slow home still fills the cache for the
  next request.
- A failure is never cached: the load raised (every waiter gets the error),
  or `is_ok` rejected the value (every waiter gets the value, uncached).
- The stamp is taken after the load, so the full TTL is fresh time.
- `clear()` drops every entry; a load already in flight then fills nothing,
  but is kept referenced until it finishes (asyncio holds tasks weakly).
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Awaitable, Callable, Hashable

_SINGLE = object()
MISSING = object()


def _retrieve_exception(task: asyncio.Task) -> None:
    """Marks a failed load's exception as seen, so a load nobody waits on
    anymore never logs 'Task exception was never retrieved'."""
    if not task.cancelled():
        task.exception()


class TtlCache:
    def __init__(self, ttl: float, clock: Callable[[], float] = time.monotonic,
                 is_ok: Callable[[Any], bool] | None = None) -> None:
        self._ttl = ttl
        self._clock = clock
        self._is_ok = is_ok
        self._entries: dict[Hashable, tuple[float, Any]] = {}
        self._loads: dict[Hashable, asyncio.Task] = {}
        self._generation = 0
        self._orphans: set[asyncio.Task] = set()

    def peek(self, key: Hashable = _SINGLE, ttl: float | None = None) -> Any:
        """The fresh value under *key*, or MISSING. Never loads."""
        if ttl is None:
            ttl = self._ttl
        entry = self._entries.get(key)
        if entry is None:
            return MISSING
        stamp, value = entry
        if self._clock() - stamp >= ttl:
            return MISSING
        return value

    def last(self, key: Hashable = _SINGLE) -> Any:
        """The last value stored under *key*, however old, or MISSING."""
        entry = self._entries.get(key)
        if entry is None:
            return MISSING
        return entry[1]

    def put(self, value: Any, key: Hashable = _SINGLE) -> None:
        self._entries[key] = (self._clock(), value)

    def clear(self) -> None:
        self._entries.clear()
        for task in self._loads.values():
            self._orphans.add(task)
            task.add_done_callback(self._orphans.discard)
        self._loads.clear()
        self._generation += 1

    async def get(self, load: Callable[[], Awaitable[Any]], key: Hashable = _SINGLE,
                  ttl: float | None = None) -> Any:
        """The fresh value under *key*, else the result of `load()`, which is
        stored only when it succeeds."""
        value = self.peek(key, ttl)
        if value is not MISSING:
            return value
        task = self._loads.get(key)
        if task is None:
            task = asyncio.create_task(self._load(load, key, self._generation))
            task.add_done_callback(_retrieve_exception)
            self._loads[key] = task
        return await asyncio.shield(task)

    async def _load(self, load: Callable[[], Awaitable[Any]], key: Hashable,
                    generation: int) -> Any:
        try:
            value = await load()
        finally:
            if generation == self._generation and self._loads.get(key) is asyncio.current_task():
                del self._loads[key]
        if generation != self._generation:
            return value
        if self._is_ok is not None and not self._is_ok(value):
            return value
        self.put(value, key)
        return value
