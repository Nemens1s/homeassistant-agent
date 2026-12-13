"""A short-lived map from HA user_id to the person entity that carries it.

Built from one full state read and kept for a TTL, so resolving the speaker
of a voice turn costs a dict lookup instead of a state dump per request.
Person entities change rarely; a minute of staleness matches the websocket
registry cache. A failed read is not cached. Not a tool module — registers
nothing.

One read at a time: concurrent misses share the read in flight. The read
runs as its own task and callers wait on it through `asyncio.shield`, so a
caller's timeout abandons the wait, not the read — a slow home still fills
the map for the next request.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable

log = logging.getLogger("agent")

PERSON_MAP_TTL_S = 60.0


class PersonMap:
    def __init__(self, rest: Any, ttl: float = PERSON_MAP_TTL_S,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._rest = rest
        self._ttl = ttl
        self._clock = clock
        self._built_at: float | None = None
        self._people: dict[str, tuple[str, str]] = {}
        self._read: asyncio.Task | None = None

    async def get(self) -> dict[str, tuple[str, str]] | None:
        """user_id → (friendly name, person entity_id), or None when the
        state read failed."""
        if self._built_at is not None and self._clock() - self._built_at < self._ttl:
            return self._people
        if self._read is None:
            self._read = asyncio.create_task(self._load())
        return await asyncio.shield(self._read)

    async def _load(self) -> dict[str, tuple[str, str]] | None:
        """Never raises: nobody may be left to retrieve the exception."""
        try:
            states = await self._rest.list_states()
        except Exception:
            log.debug("person map: state read failed", exc_info=True)
            return None
        finally:
            self._read = None
        self._people = people_by_user(states)
        self._built_at = self._clock()
        return self._people


def people_by_user(states: list[dict]) -> dict[str, tuple[str, str]]:
    """The first person entity per user_id wins, as the old linear scan did."""
    people = {}
    for state in states:
        entity_id = state.get("entity_id", "")
        if not entity_id.startswith("person."):
            continue
        attributes = state.get("attributes") or {}
        user_id = attributes.get("user_id")
        if not user_id or user_id in people:
            continue
        friendly_name = attributes.get("friendly_name") or entity_id
        people[user_id] = (friendly_name, entity_id)
    return people
