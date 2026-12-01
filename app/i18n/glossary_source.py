"""Build the glossary from Home Assistant's own registries.

Every area and entity in HA already has a name and a list of aliases, edited
in the HA UI and used by Assist for voice matching. They are the single
source for the names the language layer protects; there is no glossary file.

HA does not tag aliases by language, so each one is guessed from its script:
Cyrillic text goes under a configured Cyrillic-script language, Estonian
letters under Estonian, and anything else — plain Latin — under every
configured language, so it is still masked whatever the user speaks.
"""

from __future__ import annotations

import logging
import re

from app.i18n.glossary import Glossary, GlossaryEntry
from app.tools.helpers.lookups import area_spellings

log = logging.getLogger("agent.i18n")

# Names shorter than this mask too much ordinary text ("TV" inside words).
MIN_NAME_LENGTH = 3

_CYRILLIC_RE = re.compile(r"[\u0400-\u04FF]")
_ESTONIAN_RE = re.compile(r"[õäöüÕÄÖÜ]")

# Languages written in Cyrillic, in the order they are tried.
_CYRILLIC_LANGUAGES = ("ru", "uk", "be", "bg", "sr", "mk")


def guess_language(name: str, languages: list[str]) -> str | None:
    """The configured language *name* is written in, or None when its script
    does not tell (plain Latin letters)."""
    if _CYRILLIC_RE.search(name):
        for language in _CYRILLIC_LANGUAGES:
            if language in languages:
                return language
        return None
    if _ESTONIAN_RE.search(name) and "et" in languages:
        return "et"
    return None


def _entry(entry_id: str, names: list[str], languages: list[str]) -> GlossaryEntry | None:
    """One entry from every name of a thing; None when none is long enough.

    Language-tagged names come first in each list, so `native()` restores a
    real native name before an untagged Latin one.
    """
    tagged: dict[str, list[str]] = {}
    untagged: list[str] = []
    seen = set()
    for name in names:
        name = " ".join((name or "").split())
        if len(name) < MIN_NAME_LENGTH or name.lower() in seen:
            continue
        seen.add(name.lower())
        language = guess_language(name, languages)
        if language is None:
            untagged.append(name)
        else:
            tagged.setdefault(language, []).append(name)
    if not tagged and not untagged:
        return None

    # The canonical English form: the first untagged name, else the first name.
    if untagged:
        english = untagged[0]
    else:
        english = next(iter(tagged.values()))[0]

    forms: dict[str, list[str]] = {}
    all_languages = list(languages)
    if "en" not in all_languages:
        all_languages.append("en")
    for language in all_languages:
        language_forms = list(tagged.get(language, []))
        for name in untagged:
            language_forms.append(name)
        if language_forms:
            forms[language] = language_forms
    for language, language_forms in tagged.items():
        if language not in forms:
            forms[language] = list(language_forms)
    return GlossaryEntry(id=entry_id, en=english, forms=forms)


def _skipped(registry_entry: dict) -> bool:
    """Diagnostic/config, disabled and hidden entities are never named."""
    if registry_entry.get("entity_category"):
        return True
    if registry_entry.get("disabled_by") or registry_entry.get("hidden_by"):
        return True
    return False


def build_glossary(
    areas: list[dict], entities: list[dict], states: list[dict], languages: list[str]
) -> Glossary:
    """A glossary of every area and every user-facing entity.

    *areas* / *entities* are the area and entity registry lists, *states* the
    REST state list (friendly names, and entities with no registry entry).
    """
    entries: list[GlossaryEntry] = []
    for area in areas or []:
        area_id = area.get("area_id")
        if not area_id:
            continue
        entry = _entry(area_id, area_spellings(area), languages)
        if entry is not None:
            entries.append(entry)

    friendly: dict[str, str] = {}
    for state in states or []:
        entity_id = state.get("entity_id")
        name = (state.get("attributes") or {}).get("friendly_name")
        if entity_id and isinstance(name, str):
            friendly[entity_id] = name

    registered = set()
    for registry_entry in entities or []:
        entity_id = registry_entry.get("entity_id")
        if not entity_id:
            continue
        registered.add(entity_id)
        if _skipped(registry_entry):
            continue
        name = (friendly.get(entity_id) or registry_entry.get("name")
                or registry_entry.get("original_name") or "")
        if name == entity_id:
            continue
        names = [name]
        for alias in registry_entry.get("aliases") or []:
            if isinstance(alias, str):
                names.append(alias)
        entry = _entry(entity_id, names, languages)
        if entry is not None:
            entries.append(entry)

    for entity_id, name in friendly.items():
        if entity_id in registered or name == entity_id:
            continue
        entry = _entry(entity_id, [name], languages)
        if entry is not None:
            entries.append(entry)

    return Glossary(entries)


async def load_glossary(ws, rest, languages: list[str]) -> Glossary | None:
    """Read the registries and build a glossary; None when HA cannot be read
    (the caller keeps what it has — fail open)."""
    if ws is None or not ws.connected:
        return None
    try:
        areas = await ws.request_cached("config/area_registry/list")
        entities = await ws.request_cached("config/entity_registry/list")
        states = await rest.list_states()
    except Exception:
        log.warning("glossary: could not read the HA registries", exc_info=True)
        return None
    return build_glossary(areas, entities, states, languages)
