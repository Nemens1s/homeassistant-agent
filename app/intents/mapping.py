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
fires only when exactly one rule applies. Never raises and never logs (the
menu is re-read often): a broken clause becomes a rule with `problem` set,
which never fires and which the HassIL refresh reports once per change.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.constants import INTENT_MARKER

_PLACEHOLDER_RE = re.compile(r"^\{(\w+)\}$")
# The marker, the intent name, then key=value pairs up to the first word
# without "=" (HA folds a multi-line description into one line).
_CLAUSE_RE = re.compile(
    re.escape(INTENT_MARKER) + r"\s*(Hass\w+)((?:\s+[\w-]+=\S+)*)"
)
_PAIR_RE = re.compile(r"([\w-]+)=(\S+)")
# Sentence punctuation after a value ("room={area}.") is not part of it.
_TRAILING_PUNCTUATION = ".,;:!?"
_SLOT_NAME_RE = re.compile(r"^\w+$")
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
    # Why this rule may not fire ("" = it may). Such a rule still counts when
    # deciding whether a match is ambiguous.
    problem: str = ""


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
        problem = ""
        for key, value in _PAIR_RE.findall(clause.group(2)):
            value = value.rstrip(_TRAILING_PUNCTUATION)
            if "{" in value or "}" in value:
                placeholder = _PLACEHOLDER_RE.match(value)
                if placeholder is None or not _SLOT_NAME_RE.match(placeholder.group(1)):
                    problem = f"malformed value {key}={value}"
            if key == "domain":
                domain = value
            elif key == "name":
                name = value.lower()
            else:
                params[key] = value
        rules.append(MappingRule(intent=clause.group(1), action=action, domain=domain,
                                 name=name, params=params, problem=problem))
    if found < description.count(INTENT_MARKER):
        # No intent name: it can never match (intent ""), but it is reported.
        rules.append(MappingRule(intent="", action=action,
                                 problem=f"an {INTENT_MARKER} clause without a Hass… intent name"))
    return rules


def check_fields(rule: MappingRule, parameters: dict) -> str:
    """Why *rule* cannot run against an action that takes *parameters* (the
    menu's JSON-schema of its fields; automations take none), or ""."""
    declared = set((parameters or {}).get("properties") or {})
    unknown = []
    for key in rule.params:
        if key not in declared:
            unknown.append(key)
    if unknown:
        return "unknown field(s) " + ", ".join(sorted(unknown))
    missing = []
    for key in (parameters or {}).get("required") or []:
        if key not in rule.params:
            missing.append(key)
    if missing:
        return "missing required field(s) " + ", ".join(sorted(missing))
    return ""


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


def _uses_slot(rule: MappingRule, slot: str) -> bool:
    for value in rule.params.values():
        if value == "{" + slot + "}":
            return True
    return False


def _applies(rule: MappingRule, intent: str, slots: dict, entity_areas: dict) -> bool:
    if rule.intent != intent:
        return False
    if rule.domain is not None and slots.get("domain") != rule.domain:
        return False
    if rule.name is not None and slots.get("name") != rule.name:
        return False
    # A room the sentence names must not be dropped: a rule that passes no
    # {area} on applies only when its named entity is in that room ("the
    # bedroom fan in the kitchen" is not the bedroom fan).
    area = slots.get("area")
    if area is not None and not _uses_slot(rule, "area"):
        if rule.name is None or entity_areas.get(rule.name) != area:
            return False
    return True


def resolve(rules: list[MappingRule], intent: str, slots: dict,
            entity_areas: dict | None = None) -> Resolved | None:
    """The one rule this match resolves to, or None (no rule, or several).
    *entity_areas* maps entity ids to their area ids."""
    entity_areas = entity_areas or {}
    found = []
    for rule in rules:
        if not _applies(rule, intent, slots, entity_areas):
            continue
        params = _fill(rule.params, slots)
        if params is None:
            continue
        found.append(Resolved(rule, params))
    if len(found) != 1:
        return None
    return found[0]
