from __future__ import annotations

import logging
import time

from app.cache import MISSING, TtlCache

log = logging.getLogger("agent")

WATCHED_ENTITIES_CAP = 30
FAILED_READ_RETRY_S = 5.0


def _any_read(built: tuple[str, bool]) -> bool:
    return built[1]


class WatchedEntitiesContext:
    """Builds the <home_context> block listing the user's watched entities
    (id, name, state), so the model skips search round-trips. It attaches
    nothing itself: it is a line provider for PerCallLinesMiddleware, whose
    build_lines() puts the block first among the per-call lines.

    One full state read filtered by id: against a live home it is several
    times faster than a get_state per entity, even in parallel. A block in
    which no entity could be read (bare ids only) is kept only for
    retry_s, so a slow or down home costs one read per few seconds, not one
    per model call. Watched ids missing from a successful read are logged
    once per change."""

    def __init__(self, rest, entity_ids, cap: int = WATCHED_ENTITIES_CAP, ttl_s: float = 20.0,
                 clock=time.monotonic, retry_s: float = FAILED_READ_RETRY_S):
        self._rest = rest
        self._ids = list(entity_ids)
        self._cap = cap
        self._cache = TtlCache(ttl_s, clock=clock, is_ok=_any_read)
        self._failed = TtlCache(retry_s, clock=clock)
        self._reported_missing: frozenset[str] = frozenset()

    async def _build(self) -> tuple[str, bool]:
        """The block, and whether any watched entity was read."""
        by_id = {}
        read_ok = True
        try:
            states = await self._rest.list_states()
        except Exception:
            log.debug("watched entities: state read failed", exc_info=True)
            states = []
            read_ok = False
        for state in states:
            by_id[state.get("entity_id", "")] = state
        lines = ["<home_context>",
                 "Watched devices (use these entity_ids directly; no need to search):"]
        any_read = False
        for eid in self._ids:
            state = by_id.get(eid)
            if state is None:
                lines.append(f"- {eid}")
                continue
            any_read = True
            name = (state.get("attributes") or {}).get("friendly_name", "")
            lines.append(f'- {eid} "{name}" = {state.get("state", "")}')
        lines.append("</home_context>")
        if read_ok:
            self._report_missing(by_id)
        return "\n".join(lines), any_read

    def _report_missing(self, by_id: dict) -> None:
        missing = []
        for eid in self._ids:
            if eid not in by_id:
                missing.append(eid)
        missing_set = frozenset(missing)
        if missing_set and missing_set != self._reported_missing:
            log.warning("watched entities: not found in Home Assistant: %s",
                        ", ".join(sorted(missing_set)))
        self._reported_missing = missing_set

    async def context_block(self) -> str:
        """The <home_context> block, or "" when there is nothing to attach
        (no watched entities, or more than the cap)."""
        if not self._ids or len(self._ids) > self._cap:
            return ""
        block = self._failed.peek()
        if block is not MISSING:
            return block
        block, any_read = await self._cache.get(self._build)
        if not any_read:
            self._failed.put(block)
        return block
