"""A short-lived map from HA user_id to the person entity that carries it.

Built from one full state read and kept for a TTL, so resolving the speaker
of a voice turn costs a dict lookup instead of a state dump per request.
Person entities change rarely; a minute of staleness matches the websocket
registry cache. A failed read is not cached. Not a tool module — registers
nothing.
"""

from __future__ import annotations

import time
from typing import Callable

PERSON_MAP_TTL_S = 60.0


class PersonMap:
    def __init__(self, ttl: float = PERSON_MAP_TTL_S, clock: Callable[[], float] = time.monotonic) -> None:
        self._ttl = ttl
        self._clock = clock
        self._built_at: float | None = None
        self._people: dict[str, tuple[str, str]] = {}

    async def get(self, rest) -> dict[str, tuple[str, str]]:
        """user_id → (friendly name, person entity_id). Raises when the
        state read fails; callers fail open."""
        now = self._clock()
        if self._built_at is not None and now - self._built_at < self._ttl:
            return self._people
        states = await rest.list_states()
        self._people = people_by_user(states)
        self._built_at = now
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
