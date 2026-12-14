"""The one sentence that confirms an action ran, for every no-LLM reply path.

trigger_action puts it in its ok envelope (`data.confirmation`); the fast
path, the action matcher, the HassIL tier, the templated agent reply, the
degraded router and the event runner all read it through
`confirmation_of`.

Wording, in order: the action's `SAY:` template from its HA description
(placeholders are the script's field names), else `Ran <Action name>,
<values>.` The sentence is short, with no dash or parentheses, so it reads
well through TTS and lang-mt. It never holds a raw id: a value is said only
when it is an area id (said as the area's name), one of the field's own
options, a number, a yes/no, or a short phrase with no id in it. Anything
else, such as a long message the model passed, is left out.
"""

from __future__ import annotations

import re
import string

from app.constants import AI_ACTION_ALIAS_PREFIX
from app.ha.websocket import ws_is_ready
from app.tools.helpers.entity_ids import ID_LIKE_IN_TEXT

_HEX_ID = re.compile(r"\b[0-9a-fA-F]{12,}\b")
_SNAKE_CASE = re.compile(r"^[a-z0-9]+(_[a-z0-9]+)+$")
_MAX_FREE_TEXT_CHARS = 30
_MAX_FREE_TEXT_WORDS = 4
_UNITS = (
    (re.compile(r"%|\bpercent(age)?\b", re.IGNORECASE), "percent", "percent"),
    (re.compile(r"°\s*[CF]\b|\bdegrees?\b", re.IGNORECASE), "degree", "degrees"),
    (re.compile(r"\bminutes?\b", re.IGNORECASE), "minute", "minutes"),
    (re.compile(r"\bseconds?\b", re.IGNORECASE), "second", "seconds"),
    (re.compile(r"\bhours?\b", re.IGNORECASE), "hour", "hours"),
)
_FALLBACK = "The action ran."


def display_action_name(name: str, entity_id: str = "") -> str:
    """An action's name as said to the user: AI_ACTION_ALIAS_PREFIX stripped,
    else a name made from the entity_id's object id."""
    if name:
        if name.lower().startswith(AI_ACTION_ALIAS_PREFIX.lower()):
            return name[len(AI_ACTION_ALIAS_PREFIX):].strip()
        return name
    local = entity_id.split(".", 1)[-1]
    for prefix in ("ai_action_", "ai_"):
        if local.startswith(prefix):
            local = local[len(prefix):]
            break
    return local.replace("_", " ").title()


def _unit(field_description: str) -> tuple[str, str] | None:
    """(singular, plural) when the description names exactly one unit."""
    found = []
    for pattern, singular, plural in _UNITS:
        if pattern.search(field_description or ""):
            found.append((singular, plural))
    if len(found) != 1:
        return None
    return found[0]


def _number_text(value) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _holds_an_id(text: str) -> bool:
    return bool(ID_LIKE_IN_TEXT.search(text) or _HEX_ID.search(text))


def humanise_value(value, areas: dict[str, str], field_schema: dict | None = None) -> str:
    """One param value as words, or "" when it must not be said."""
    schema = field_schema or {}
    if isinstance(value, bool):
        if value:
            return "on"
        return "off"
    if isinstance(value, (int, float)):
        text = _number_text(value)
        unit = _unit(schema.get("description") or "")
        if unit is None:
            return text
        if value == 1:
            return f"{text} {unit[0]}"
        return f"{text} {unit[1]}"
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if text in areas:
        return areas[text]
    if _holds_an_id(text):
        return ""
    is_option = text in (schema.get("enum") or [])
    if not is_option:
        if len(text) > _MAX_FREE_TEXT_CHARS or len(text.split()) > _MAX_FREE_TEXT_WORDS:
            return ""
    if _SNAKE_CASE.match(text):
        return text.replace("_", " ").title()
    return text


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
                       fields: dict[str, dict] | None = None) -> str:
    """The confirmation sentence. *name* is a display name, never an id;
    *fields* is the script's JSON-Schema `properties`."""
    areas = areas or {}
    fields = fields or {}
    values = {}
    for key, value in (params or {}).items():
        values[key] = humanise_value(value, areas, fields.get(key))
    if template:
        rendered = _from_template(template, values)
        if rendered is not None:
            return _finish(rendered)
    label = display_action_name(name)
    if not label:
        return _FALLBACK
    parts = ["Ran " + label]
    for value in values.values():
        if value:
            parts.append(value)
    return _finish(", ".join(parts))


def confirmation_of(envelope: dict, name: str, params: dict | None = None) -> str:
    """An ok trigger_action envelope's confirmation, else one built from
    *name* and *params* (an envelope from before the field existed)."""
    confirmation = (envelope.get("data") or {}).get("confirmation")
    if confirmation:
        return confirmation
    return build_confirmation(name, params)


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


def _menu_item(ctx, entity_id: str):
    """The action's menu item from the shared menu's last fetch. Never
    fetches: the action already ran, and a menu rebuild costs one HA call
    per action. Before the first fetch the wording is just generic."""
    menu_provider = getattr(ctx, "action_menu", None)
    if menu_provider is None:
        return None
    menu = menu_provider.cached()
    if menu is None:
        return None
    for item in menu.items:
        if item.entity_id == entity_id:
            return item
    return None


async def confirm_action(ctx, entity_id: str, name: str, params: dict | None = None) -> str:
    """The confirmation for *entity_id* run with *params*. Never raises: a
    missing menu or area registry only makes the wording more generic."""
    item = _menu_item(ctx, entity_id)
    template = ""
    fields = {}
    if item is not None:
        template = item.say
        fields = (item.parameters or {}).get("properties") or {}
    areas = await _area_names(ctx)
    label = display_action_name(name, entity_id)
    return build_confirmation(label, params, template, areas, fields)
