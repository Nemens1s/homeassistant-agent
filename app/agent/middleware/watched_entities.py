from __future__ import annotations

import time

WATCHED_ENTITIES_CAP = 30


class WatchedEntitiesContext:
    """Builds the <home_context> block listing the user's watched entities
    (id, name, state), so the model skips search round-trips. It attaches
    nothing itself: PerCallLinesMiddleware awaits context_block() and puts the
    block first among the per-call lines on the latest user turn.

    Only the async path gets the block: the REST client is async, and every
    caller (HTTP endpoints, the CLI's astream, the event runner) runs the
    agent async. The eval runner calls context_block() itself for its plain
    (direct model) runs."""

    def __init__(self, rest, entity_ids, cap: int = WATCHED_ENTITIES_CAP, ttl_s: float = 20.0):
        self._rest = rest
        self._ids = list(entity_ids)
        self._cap = cap
        self._ttl_s = ttl_s
        self._cached_block = None
        self._cached_at = 0.0

    async def _block(self) -> str:
        now = time.monotonic()
        if self._cached_block is not None and now - self._cached_at < self._ttl_s:
            return self._cached_block
        lines = ["<home_context>",
                 "Watched devices (use these entity_ids directly; no need to search):"]
        for eid in self._ids:
            try:
                s = await self._rest.get_state(eid)
            except Exception:
                lines.append(f"- {eid}")
                continue
            name = s.get("attributes", {}).get("friendly_name", "")
            lines.append(f'- {eid} "{name}" = {s.get("state", "")}')
        lines.append("</home_context>")
        self._cached_block = "\n".join(lines)
        self._cached_at = now
        return self._cached_block

    async def context_block(self) -> str:
        """The <home_context> block, or "" when there is nothing to attach
        (no watched entities, or more than the cap)."""
        if not self._ids or len(self._ids) > self._cap:
            return ""
        return await self._block()
