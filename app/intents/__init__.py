"""The HassIL tier: template matching of the user's own words, before any
translation or model. Design: docs/superpowers/specs/2026-12-02-hassil-tier-design.md."""

from __future__ import annotations

import logging

from app.constants import AI_AUTOMATION_PREFIX, AI_SCRIPT_PREFIX
from app.degraded.formatters import display_action_name
from app.i18n.glossary_source import friendly_names
from app.intents.matcher import HassilMatch, HassilMatcher

log = logging.getLogger("agent.intents")

__all__ = ["HassilMatch", "HassilMatcher", "build_hassil_matcher", "hassil_active",
           "hassil_runs", "build_menu_provider", "refresh_actions", "refresh_names"]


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
    """The matcher for *settings*, or None when the tier is off. It starts
    with no rules and empty slot lists; the refresh fills them from HA.

    With the language layer off only English is matched: a match in another
    language would get an English reply tagged with that language, and no
    record of what the user actually said."""
    if not hassil_active(settings):
        return None
    languages = list(settings.languages)
    if not settings.language_layer_enabled:
        languages = ["en"]
    return HassilMatcher(languages)


def _every_action(description: str) -> bool:
    return True


def build_menu_provider(rest, ws, notify_action: str = ""):
    """Reads every ai_* action with its HA description (where the INTENT:
    clauses are). Disabled automations stay on it: their rules still count
    when deciding whether a match is ambiguous; refresh_actions keeps them
    from firing."""
    # Imported here: app.needle.menu imports app.intents.mapping.
    from app.needle.menu import MenuProvider

    return MenuProvider(rest, ttl_s=0, prefixes=(AI_AUTOMATION_PREFIX, AI_SCRIPT_PREFIX),
                        ws=ws, exclude=(notify_action,), opt_in=_every_action)


def _turned_off(states: list[dict]) -> set[str]:
    off = set()
    for state in states or []:
        if not isinstance(state, dict):
            continue
        entity_id = state.get("entity_id") or ""
        if entity_id.startswith("automation.") and state.get("state") == "off":
            off.add(entity_id)
    return off


async def refresh_actions(matcher: HassilMatcher, menu_provider, states: list[dict]) -> None:
    """Point the matcher at the rules the ai_* descriptions declare and the
    actions that may fire now. Read errors propagate to the refresh loop."""
    menu = await menu_provider.get(states)
    off = _turned_off(states)
    rules = []
    actions = {}
    for item in menu.items:
        rules.extend(item.intents)
        if item.entity_id not in off:
            actions[item.entity_id] = display_action_name(item.name, item.entity_id)
    matcher.set_menu(rules, actions)


def refresh_names(matcher: HassilMatcher, states: list[dict], glossary) -> None:
    """Point the matcher at the current area and entity names."""
    matcher.set_glossary(glossary, friendly_names(states))
