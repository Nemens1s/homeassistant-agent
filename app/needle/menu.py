"""The fast-path menu: the set of ai_* automations/scripts Needle may trigger, plus a
stable signature of that id set (used by a backend to cache its compiled
grammar). Fetched from HA REST and cached with a short TTL."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from dataclasses import dataclass, field

from app.cache import MISSING, TtlCache
from app.constants import (
    AI_AUTOMATION_PREFIX,
    AI_SCRIPT_PREFIX,
    EXACT_MATCH_MARKER,
    FAST_PATH_MARKERS,
    INTENT_MARKER,
    SAY_MARKER,
)
from app.ha.websocket import ws_is_ready
from app.intents.mapping import parse_intent_clauses, strip_intent_clauses


@dataclass(frozen=True)
class MenuItem:
    entity_id: str
    name: str
    description: str = ""
    parameters: dict = field(default_factory=dict)
    exact_match: bool = False
    intents: tuple = ()
    say: str = ""
    enabled: bool = True


@dataclass(frozen=True)
class Menu:
    items: tuple[MenuItem, ...]
    signature: str


def _signature(items: list[MenuItem]) -> str:
    parts = []
    for item in items:
        parts.append(item.entity_id + "\x1f" + json.dumps(item.parameters, sort_keys=True))
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def _by_id(item: MenuItem) -> str:
    return item.entity_id



_EXACT_MATCH = re.compile(r"(?<![\w-])" + re.escape(EXACT_MATCH_MARKER) + r"(?![\w-])")


def exact_match_opt_in(ha_description: str) -> bool:
    return bool(_EXACT_MATCH.search(ha_description))


_CLAUSE_ENDS = []
for _marker in (*FAST_PATH_MARKERS, INTENT_MARKER, EXACT_MATCH_MARKER):
    _CLAUSE_ENDS.append(re.escape(_marker))
_CLAUSE_END = "|".join(_CLAUSE_ENDS)
_SAY = re.compile(
    r"(?<![\w-])" + re.escape(SAY_MARKER) + r"[ \t]*(.*?)[ \t]*(?=" + _CLAUSE_END + r"|\n|$)"
)


def say_template(ha_description: str) -> str:
    """The `SAY:` confirmation template: the text after the marker, up to the
    next marker or the end of the line."""
    found = _SAY.search(ha_description or "")
    if found is None:
        return ""
    return found.group(1).strip()


def strip_say_clause(ha_description: str) -> str:
    return _SAY.sub("", ha_description)


def fast_path_opt_in(ha_description: str) -> bool:
    for marker in FAST_PATH_MARKERS:
        if marker in ha_description:
            return True
    return False


def needle_description(ha_description: str) -> str:
    text = strip_intent_clauses(_EXACT_MATCH.sub("", strip_say_clause(ha_description)))
    for marker in FAST_PATH_MARKERS:
        if marker in text:
            return text.split(marker)[-1].strip()
    return text.strip()


def fields_to_parameters(fields: dict) -> dict:
    """HA script `fields:` -> JSON-Schema `parameters` object."""
    properties: dict = {}
    required: list[str] = []
    for name, spec in (fields or {}).items():
        spec = spec or {}
        selector = spec.get("selector") or {}
        schema: dict
        if "select" in selector:
            raw_options = (selector["select"] or {}).get("options", [])
            enum_values = [o["value"] if isinstance(o, dict) else o for o in raw_options]
            schema = {"type": "string", "enum": enum_values}
        elif "number" in selector:
            num = selector["number"] or {}
            schema = {"type": "integer"}
            if "min" in num:
                schema["minimum"] = num["min"]
            if "max" in num:
                schema["maximum"] = num["max"]
        else:
            schema = {"type": "string"}
        if spec.get("description"):
            schema["description"] = spec["description"]
        properties[name] = schema
        if spec.get("required"):
            required.append(name)
    out: dict = {"type": "object", "properties": properties}
    if required:
        out["required"] = required
    return out



async def _no_meta() -> None:
    return None


async def _fetch_automation_meta(rest, unique_id: str) -> tuple[str, dict] | None:
    try:
        config = await rest.get_automation_config(unique_id)
        return config.get("description") or "", {}
    except Exception:
        return None


async def _fetch_script_meta(rest, object_id: str) -> tuple[str, dict] | None:
    try:
        config = await rest.get_script_config(object_id)
        return config.get("description") or "", fields_to_parameters(config.get("fields") or {})
    except Exception:
        return None


async def _entity_unique_ids(ws) -> dict[str, str]:
    """Return {entity_id: unique_id} from the entity registry, or {} on failure."""
    try:
        entries = await ws.request_cached("config/entity_registry/list")
        result = {}
        for entry in entries:
            uid = entry.get("unique_id") or ""
            if uid:
                result[entry["entity_id"]] = uid
        return result
    except Exception:
        return {}


class MenuProvider:
    def __init__(self, rest, ttl_s: int = 60, prefixes=(AI_AUTOMATION_PREFIX,), ws=None,
                 exclude: tuple[str, ...] = (), opt_in=fast_path_opt_in,
                 skip_disabled: bool = False, clock=time.monotonic):
        self._rest = rest
        self._opt_in = opt_in
        self._skip_disabled = skip_disabled
        self._ws = ws
        self._prefixes = tuple(prefixes)
        self._exclude = frozenset(exclude)
        self._cache = TtlCache(ttl_s, clock=clock)
        self._desc_cache: dict[str, str] = {}
        self._params_cache: dict[str, dict] = {}

    def cached(self) -> Menu | None:
        """The last fetched menu, however old, or None before the first
        fetch. Never calls HA."""
        menu = self._cache.last()
        if menu is MISSING:
            return None
        return menu

    async def get(self, states: list[dict] | None = None) -> Menu:
        """The menu, cached for the TTL; concurrent misses share one fetch and
        a failed fetch raises, uncached. *states* is a REST state list the
        caller already has (fetched here when None)."""
        async def load() -> Menu:
            return await self._fetch(states)

        return await self._cache.get(load)

    async def _fetch(self, states: list[dict] | None) -> Menu:
        if states is None:
            states = await self._rest.list_states()
        candidates = []
        for state in states:
            entity_id = state.get("entity_id", "")
            if not entity_id.startswith(self._prefixes):
                continue
            if entity_id in self._exclude:
                continue
            enabled = not (entity_id.startswith("automation.") and state.get("state") == "off")
            if self._skip_disabled and not enabled:
                continue
            attrs = state.get("attributes") or {}
            name = attrs.get("friendly_name") or entity_id
            candidates.append((entity_id, name, enabled))
        eids = []
        for eid, _name, _enabled in candidates:
            eids.append(eid)
        if eids:
            unique_ids = await _entity_unique_ids(self._ws) if ws_is_ready(self._ws) else {}
            tasks = []
            for eid in eids:
                if eid.startswith("script."):
                    tasks.append(_fetch_script_meta(self._rest, eid.split(".", 1)[1]))
                elif eid in unique_ids:
                    tasks.append(_fetch_automation_meta(self._rest, unique_ids[eid]))
                else:
                    tasks.append(_no_meta())
            fetched = await asyncio.gather(*tasks)
            for eid, meta in zip(eids, fetched):
                if meta is None:
                    continue
                desc, params = meta
                self._desc_cache[eid] = desc
                self._params_cache[eid] = params
        items = []
        for entity_id, name, enabled in candidates:
            description = self._desc_cache.get(entity_id, "")
            if not self._opt_in(description):
                continue
            items.append(MenuItem(
                entity_id=entity_id,
                name=name,
                description=needle_description(description),
                parameters=self._params_cache.get(entity_id, {}),
                exact_match=exact_match_opt_in(description),
                intents=tuple(parse_intent_clauses(description, entity_id)),
                say=say_template(description),
                enabled=enabled,
            ))
        items.sort(key=_by_id)
        return Menu(items=tuple(items), signature=_signature(items))


def every_action(description: str) -> bool:
    """An opt-in that takes every action, whatever its description says."""
    return True


def every_action_menu(rest, ws, notify_action: str, prefixes=(AI_AUTOMATION_PREFIX, AI_SCRIPT_PREFIX),
                      ttl_s: int = 60, skip_disabled: bool = False) -> MenuProvider:
    """Every ai_* action under *prefixes* except the notify script (that one
    is notify_user's), with its HA description and fields. One is built at
    startup and shared (ToolContext.action_menu) by the strict action matcher
    and the HassIL tier; disabled automations are kept on it, marked
    `enabled=False`, because HassIL counts their rules for ambiguity."""
    return MenuProvider(rest, ttl_s=ttl_s, prefixes=prefixes, ws=ws,
                        exclude=(notify_action,), opt_in=every_action,
                        skip_disabled=skip_disabled)
