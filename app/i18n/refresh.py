"""One rebuild of the registry-derived names: the language layer's glossary
and the HassIL matcher's rules and slot lists. The app's refresh loop
(app/main.py) runs it periodically; dev tooling runs it once."""

from __future__ import annotations

from app.i18n.glossary_source import load_glossary
from app.intents import refresh_actions, refresh_names


async def refresh_glossary_once(language, ws, rest, languages,
                                hassil=None, action_menu=None):
    """One rebuild of the glossary from the HA registries, for the language
    layer and the HassIL matcher's slot lists (*action_menu*: the shared
    every-action menu). Returns the glossary, or None when nothing was read.
    Read errors propagate."""
    states = None
    entity_ids = None
    if hassil is not None:
        states = await rest.list_states()
        await refresh_actions(hassil, action_menu, states)
        if not language.enabled:
            entity_ids = hassil.named_entities
    glossary = await load_glossary(ws, rest, languages, states=states,
                                   entity_ids=entity_ids)
    if glossary is None:
        return None
    if language.enabled:
        language.set_glossary(glossary)
    if hassil is not None:
        await refresh_names(hassil, ws, states, glossary)
    return glossary
