"""The HassIL tier: template matching of the user's own words, before any
translation or model. Design: docs/superpowers/specs/2026-12-02-hassil-tier-design.md."""

from __future__ import annotations

import logging

from app.constants import AI_AUTOMATION_PREFIX, AI_SCRIPT_PREFIX
from app.degraded.formatters import display_action_name
from app.i18n.glossary_source import friendly_names
from app.intents.mapping import load_mapping
from app.intents.matcher import HassilMatch, HassilMatcher

log = logging.getLogger("agent.intents")

__all__ = ["HassilMatch", "HassilMatcher", "build_hassil_matcher", "hassil_active",
           "hassil_runs", "menu_actions", "refresh_actions", "refresh_names"]


def hassil_active(settings) -> bool:
    """Whether the matcher is built at all."""
    return bool(settings.hassil_enabled) and settings.max_tier >= 2


def hassil_runs(settings, enabled_tools) -> bool:
    """The one predicate both halves of the tier use: the HTTP edge matches
    only when it holds, and the agent carries HassilMiddleware only when it
    holds, so a matched call always has a middleware to run it.
    *enabled_tools* None means every tool."""
    if not hassil_active(settings):
        return False
    return enabled_tools is None or "trigger_action" in enabled_tools


def build_hassil_matcher(settings) -> HassilMatcher | None:
    """The matcher for *settings*, or None when the tier is off or the
    mapping has no rules. Its slot lists start empty; the refresh fills them
    from HA.

    With the language layer off only English is matched: a match in another
    language would get an English reply tagged with that language, and no
    record of what the user actually said."""
    if not hassil_active(settings):
        return None
    rules = load_mapping(settings.hassil_mapping_path)
    if not rules:
        log.warning("hassil: no mapping rules; the tier is off")
        return None
    languages = list(settings.languages)
    if not settings.language_layer_enabled:
        languages = ["en"]
    return HassilMatcher(languages, rules)


def menu_actions(states: list[dict], exclude: str = "") -> dict[str, str]:
    """{entity_id: display name} of every ai_* action trigger_action may
    run, except automations that are turned off (as the action matcher's
    menu does)."""
    actions = {}
    for state in states or []:
        if not isinstance(state, dict):
            continue
        entity_id = state.get("entity_id") or ""
        if entity_id == exclude:
            continue
        if not (entity_id.startswith(AI_SCRIPT_PREFIX)
                or entity_id.startswith(AI_AUTOMATION_PREFIX)):
            continue
        if entity_id.startswith("automation.") and state.get("state") == "off":
            continue
        name = (state.get("attributes") or {}).get("friendly_name") or ""
        actions[entity_id] = display_action_name(name, entity_id)
    return actions


def refresh_actions(matcher: HassilMatcher, states: list[dict], notify_action: str = "") -> None:
    """Point the matcher at the current ai_* menu, read from *states*."""
    matcher.set_actions(menu_actions(states, exclude=notify_action))


def refresh_names(matcher: HassilMatcher, states: list[dict], glossary) -> None:
    """Point the matcher at the current area and entity names."""
    matcher.set_glossary(glossary, friendly_names(states))
