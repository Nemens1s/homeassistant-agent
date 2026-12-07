"""Which `ai_*` action a matched HassIL intent runs.

The rules live in Home Assistant, in the description of each `ai_*` script
or automation, one `INTENT:` clause per intent the action answers:

    description: >-
      Turns on the lights in a room.
      INTENT: HassTurnOn domain=light room={area}

After the intent name come `key=value` pairs, up to the first word without
an `=`:
  domain=…  the matched domain must equal it (light, vacuum, …)
  name=…    the matched entity must be this entity_id; only entities some
            rule names are matchable by name at all
  anything else is a script field: "{slot}" is filled from the match
  ({area}, {brightness}, …), any other value is passed as is.

A field whose slot the match did not fill makes the rule not apply. A match
fires only when exactly one rule applies. Never raises: a malformed clause
is logged and skipped.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from app.constants import INTENT_MARKER

log = logging.getLogger("agent.intents")

_PLACEHOLDER_RE = re.compile(r"^\{(\w+)\}$")
# The marker, the intent name, then key=value pairs up to the first word
# without "=" (HA folds a multi-line description into one line).
_CLAUSE_RE = re.compile(
    re.escape(INTENT_MARKER) + r"\s*(Hass\w+)((?:\s+[\w-]+=\S+)*)"
)
_PAIR_RE = re.compile(r"([\w-]+)=(\S+)")
# What strip_intent_clauses removes: the marker and its whole clause, even a
# malformed one (no Hass… name), so none of it reaches Needle.
_STRIP_RE = re.compile(re.escape(INTENT_MARKER) + r"\s*\S*((?:\s+[\w-]+=\S+)*)")


@dataclass(frozen=True)
class MappingRule:
    intent: str
    action: str
    domain: str | None = None
    name: str | None = None
    params: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Resolved:
    """The action a match resolved to, with its filled params."""

    rule: MappingRule
    params: dict


def parse_intent_clauses(description: str, action: str) -> list[MappingRule]:
    """The rules the `INTENT:` clauses of *action*'s HA description declare."""
    rules = []
    if not description or INTENT_MARKER not in description:
        return rules
    found = 0
    for clause in _CLAUSE_RE.finditer(description):
        found += 1
        domain = None
        name = None
        params = {}
        for key, value in _PAIR_RE.findall(clause.group(2)):
            if key == "domain":
                domain = value
            elif key == "name":
                name = value.lower()
            else:
                params[key] = value
        rules.append(MappingRule(intent=clause.group(1), action=action,
                                 domain=domain, name=name, params=params))
    if found < description.count(INTENT_MARKER):
        log.warning("hassil: %s has an %s clause without a Hass… intent name; skipped",
                    action, INTENT_MARKER)
    return rules


def strip_intent_clauses(description: str) -> str:
    """*description* without its `INTENT:` clauses (they are for the agent)."""
    if not description or INTENT_MARKER not in description:
        return description
    return " ".join(_STRIP_RE.sub(" ", description).split())


def slot_value(value):
    """Whole numbers as ints: a script field wants 50, not 50.0."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _fill(params: dict, slots: dict) -> dict | None:
    """*params* with every "{slot}" filled; None when a slot is missing."""
    filled = {}
    for key, value in params.items():
        placeholder = _PLACEHOLDER_RE.match(value) if isinstance(value, str) else None
        if placeholder is None:
            filled[key] = value
            continue
        slot = placeholder.group(1)
        if slots.get(slot) is None:
            return None
        filled[key] = slot_value(slots[slot])
    return filled


def _applies(rule: MappingRule, intent: str, slots: dict) -> bool:
    if rule.intent != intent:
        return False
    if rule.domain is not None and slots.get("domain") != rule.domain:
        return False
    if rule.name is not None and slots.get("name") != rule.name:
        return False
    return True


def resolve(rules: list[MappingRule], intent: str, slots: dict) -> Resolved | None:
    """The one rule this match resolves to, or None (no rule, or several)."""
    found = []
    for rule in rules:
        if not _applies(rule, intent, slots):
            continue
        params = _fill(rule.params, slots)
        if params is None:
            continue
        found.append(Resolved(rule, params))
    if len(found) != 1:
        return None
    return found[0]
