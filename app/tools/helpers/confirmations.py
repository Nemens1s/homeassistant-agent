"""The one sentence that confirms an action ran, for every no-LLM reply path.

trigger_action puts it in its ok envelope (`data.confirmation`); the fast
path, the action matcher, the HassIL tier, the templated agent reply, the
degraded router and the event runner all read it from there.

Wording, in order: the action's `SAY:` template from its HA description
(placeholders are the script's field names), else `<Action name>, <values>.`
The sentence is short, present tense, with no dash or parentheses, so it
reads well through TTS and lang-mt, and it never holds an entity_id or a
snake_case value: area ids become area names, other ids are dropped.
"""

from __future__ import annotations

import re
import string

from app.ha.websocket import ws_is_ready

ALIAS_PREFIX = "AI Action:"

_ENTITY_ID = re.compile(r"^[a-z_]+\.[a-z0-9_]+$")
_SNAKE_CASE = re.compile(r"^[a-z0-9]+(_[a-z0-9]+)+$")
_UNITS = (
    ("%", "percent"),
    ("°c", "degrees"),
    ("°f", "degrees"),
    ("percent", "percent"),
    ("degrees", "degrees"),
    ("minutes", "minutes"),
    ("seconds", "seconds"),
)
_FALLBACK = "The action ran."


def display_action_name(name: str, entity_id: str = "") -> str:
    """An action's name as said to the user: the "AI Action:" alias prefix
    stripped, else a name made from the entity_id's object id."""
    if name:
        if name.lower().startswith(ALIAS_PREFIX.lower()):
            return name[len(ALIAS_PREFIX):].strip()
        return name
    local = entity_id.split(".", 1)[-1]
    for prefix in ("ai_action_", "ai_"):
        if local.startswith(prefix):
            local = local[len(prefix):]
            break
    return local.replace("_", " ")


def _unit(field_description: str) -> str:
    lowered = (field_description or "").lower()
    for marker, word in _UNITS:
        if marker in lowered:
            return word
    return ""


def humanise_value(value, areas: dict[str, str], field_description: str = "") -> str:
    """One param value as words, or "" when it must not be said."""
    if isinstance(value, bool):
        return ""
    if isinstance(value, (int, float)):
        unit = _unit(field_description)
        if unit:
            return f"{value} {unit}"
        return str(value)
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if text in areas:
        return areas[text]
    if _ENTITY_ID.match(text):
        return ""
    if _SNAKE_CASE.match(text):
        return text.replace("_", " ").title()
    return text


def _sentence_case(name: str) -> str:
    """"Lights On" -> "Lights on"; a name with any lowercase word is kept."""
    words = name.split()
    for word in words:
        if not word[:1].isupper():
            return name
    if len(words) < 2:
        return name
    rest = []
    for word in words[1:]:
        if word.isupper():
            rest.append(word)
        else:
            rest.append(word.lower())
    return " ".join([words[0]] + rest)


def _finish(text: str) -> str:
    text = " ".join(text.split()).rstrip(" ,;:")
    if not text:
        return _FALLBACK
    text = text[0].upper() + text[1:]
    if text[-1] not in ".!?":
        text += "."
    return text


def _from_template(template: str, values: dict[str, str]) -> str | None:
    """*template* with its placeholders filled, or None when one has no value."""
    filled = []
    try:
        parsed = list(string.Formatter().parse(template))
    except ValueError:
        return None
    for literal, field_name, _spec, _conversion in parsed:
        filled.append(literal)
        if field_name is None:
            continue
        value = values.get(field_name, "")
        if not value:
            return None
        filled.append(value)
    return "".join(filled)


def build_confirmation(name: str, params: dict | None = None, template: str = "",
                       areas: dict[str, str] | None = None,
                       field_descriptions: dict[str, str] | None = None) -> str:
    """The confirmation sentence. *name* is a display name, never an id."""
    areas = areas or {}
    field_descriptions = field_descriptions or {}
    values = {}
    for key, value in (params or {}).items():
        values[key] = humanise_value(value, areas, field_descriptions.get(key, ""))
    if template:
        rendered = _from_template(template, values)
        if rendered is not None:
            return _finish(rendered)
    parts = []
    label = _sentence_case(display_action_name(name))
    if label:
        parts.append(label)
    for value in values.values():
        if value:
            parts.append(value)
    if not parts:
        return _FALLBACK
    return _finish(", ".join(parts))


async def _area_names(ctx) -> dict[str, str]:
    ws = getattr(ctx, "ws", None)
    if not ws_is_ready(ws):
        return {}
    try:
        areas = await ws.request_cached("config/area_registry/list")
    except Exception:
        return {}
    names = {}
    for area in areas or []:
        if area.get("area_id") and area.get("name"):
            names[area["area_id"]] = area["name"]
    return names


async def _menu_item(ctx, entity_id: str):
    menu_provider = getattr(ctx, "action_menu", None)
    if menu_provider is None:
        return None
    try:
        menu = await menu_provider.get()
    except Exception:
        return None
    for item in menu.items:
        if item.entity_id == entity_id:
            return item
    return None


async def confirm_action(ctx, entity_id: str, name: str, params: dict | None = None) -> str:
    """The confirmation for *entity_id* run with *params*. Never raises: a
    missing menu or area registry only makes the wording more generic."""
    item = await _menu_item(ctx, entity_id)
    template = ""
    field_descriptions = {}
    if item is not None:
        template = item.say
        properties = (item.parameters or {}).get("properties") or {}
        for key, schema in properties.items():
            field_descriptions[key] = (schema or {}).get("description") or ""
    areas = await _area_names(ctx)
    label = display_action_name(name, entity_id)
    return build_confirmation(label, params, template, areas, field_descriptions)
