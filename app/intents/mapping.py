"""The table from a matched HassIL intent to one `ai_*` action.

The table is home-specific (it mirrors the household's `ai_*` scripts), so
it is a user-supplied YAML file, not code. Each rule:

    - intent: HassTurnOn          # required
      domain: light               # optional: the matched domain must equal it
      name: vacuum.robot          # optional: the matched entity must equal it
      action: script.ai_action_lights_on   # required, an ai_* entity_id
      params:                     # optional
        room: "{area}"            # "{slot}" is filled from the match
        mode: quick               # anything else is passed as is

A param whose slot the match did not fill makes the rule not apply. A match
fires only when exactly one rule applies. Never raises on a bad file: a
broken rule is logged and skipped.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from app.constants import AI_AUTOMATION_PREFIX, AI_SCRIPT_PREFIX

log = logging.getLogger("agent.intents")

_PLACEHOLDER_RE = re.compile(r"^\{(\w+)\}$")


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


def _rule(raw, index: int) -> MappingRule | None:
    if not isinstance(raw, dict):
        log.warning("hassil: mapping rule %d is not a mapping; skipped", index)
        return None
    intent = raw.get("intent")
    action = raw.get("action")
    if not isinstance(intent, str) or not isinstance(action, str):
        log.warning("hassil: mapping rule %d needs `intent` and `action`; skipped", index)
        return None
    action = action.strip().lower()
    if not (action.startswith(AI_SCRIPT_PREFIX) or action.startswith(AI_AUTOMATION_PREFIX)):
        log.warning("hassil: mapping rule %d: %s is not an ai_* action; skipped", index, action)
        return None
    for key in ("domain", "name"):
        value = raw.get(key)
        if value is not None and not isinstance(value, str):
            log.warning("hassil: mapping rule %d: `%s` must be one string; skipped", index, key)
            return None
    params = raw.get("params") or {}
    if not isinstance(params, dict):
        log.warning("hassil: mapping rule %d: `params` is not a mapping; skipped", index)
        return None
    return MappingRule(
        intent=intent.strip(),
        action=action,
        domain=raw.get("domain") or None,
        name=raw.get("name") or None,
        params=dict(params),
    )


def parse_mapping(raw) -> list[MappingRule]:
    """The rules in an already loaded YAML document."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        log.warning("hassil: the mapping file must be a list of rules; nothing loaded")
        return []
    rules = []
    for index, item in enumerate(raw):
        rule = _rule(item, index)
        if rule is not None:
            rules.append(rule)
    return rules


def load_mapping(path: str) -> list[MappingRule]:
    """The rules in *path*; empty (and a warning) when it is missing or broken."""
    file = Path(path)
    if not file.exists():
        log.warning("hassil: no mapping file at %s — nothing will match", path)
        return []
    try:
        raw = yaml.safe_load(file.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        log.warning("hassil: could not read %s — nothing will match", path, exc_info=True)
        return []
    return parse_mapping(raw)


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
