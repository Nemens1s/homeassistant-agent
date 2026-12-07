"""Build the glossary from Home Assistant's own registries.

Every area and entity in HA already has a name and a list of aliases, edited
in the HA UI and used by Assist for voice matching. They are the single
source for the names the language layer protects; there is no glossary file.

HA does not tag aliases by language, so each one is guessed from its letters:
a name is tagged only when its script or its distinctive letters point to
exactly one configured language. Anything else (plain Latin, or letters
several configured languages share) goes under every configured language, so
it is still masked whatever the user speaks.
"""

from __future__ import annotations

import re

from app.ha.websocket import ws_is_ready
from app.i18n.glossary import Glossary, GlossaryEntry
from app.tools.helpers.lookups import area_spellings

# Names shorter than this mask too much ordinary text.
MIN_NAME_LENGTH = 3

# Entities per get_entries request.
_GET_ENTRIES_CHUNK = 200

_CYRILLIC_RE = re.compile(r"[Ѐ-ӿ]")
_CYRILLIC_LANGUAGES = ("ru", "uk", "be", "bg", "sr", "mk", "kk")

# Latin letters that only some languages use, and which ones. A name is
# tagged when the letters it has leave exactly one configured language.
_LATIN_LETTERS: dict[str, tuple[str, ...]] = {
    "ä": ("de", "et", "fi", "sv"),
    "ö": ("de", "et", "fi", "sv", "tr", "hu"),
    "ü": ("de", "et", "tr", "hu"),
    "õ": ("et", "pt"),
    "ß": ("de",),
    "å": ("sv", "no", "da", "fi"),
    "æ": ("no", "da"),
    "ø": ("no", "da"),
    "ñ": ("es",),
    "ç": ("fr", "pt", "tr"),
    "è": ("fr", "it"),
    "ê": ("fr", "pt"),
    "ł": ("pl",),
    "ą": ("pl",),
    "ę": ("pl",),
    "ş": ("tr",),
    "ğ": ("tr",),
    "ő": ("hu",),
    "ű": ("hu",),
    "š": ("et", "lv", "lt", "cs", "sk", "sl", "hr"),
    "ž": ("et", "lv", "lt", "cs", "sk", "sl", "hr"),
}


def guess_language(name: str, languages: list[str]) -> str | None:
    """The one configured language *name* is written in, or None when its
    letters do not single one out."""
    if _CYRILLIC_RE.search(name):
        candidates = set(_CYRILLIC_LANGUAGES)
    else:
        candidates = None
        for letter in name.lower():
            letter_languages = _LATIN_LETTERS.get(letter)
            if letter_languages is None:
                continue
            if candidates is None:
                candidates = set(letter_languages)
            else:
                candidates = candidates & set(letter_languages)
        if candidates is None:
            return None
    configured = []
    for language in languages:
        if language in candidates:
            configured.append(language)
    if len(configured) == 1:
        return configured[0]
    return None


def _native_order(ha_name: str, forms: list[str]) -> list[str]:
    """The HA name first, then the shortest form: replies restore the first
    form, and a dictionary form is usually shorter than its inflections."""
    rest = []
    for form in forms:
        if form != ha_name:
            rest.append(form)
    rest.sort(key=lambda form: (len(form), form.lower()))
    if ha_name in forms:
        return [ha_name] + rest
    return rest


def _entry(entry_id: str, names: list[str], languages: list[str]) -> GlossaryEntry | None:
    """One entry from every name of a thing (the HA name first); None when
    none is long enough.

    The English form is always the HA name: it is what the agent's tools
    resolve (an alias would not match `resolve_area`). Language-tagged names
    come first in each list, so `native()` restores a real native name before
    an untagged one.
    """
    tagged: dict[str, list[str]] = {}
    untagged: list[str] = []
    kept: list[str] = []
    seen = set()
    for name in names:
        name = " ".join((name or "").split())
        if len(name) < MIN_NAME_LENGTH or name.lower() in seen:
            continue
        seen.add(name.lower())
        kept.append(name)
        language = guess_language(name, languages)
        if language is None:
            untagged.append(name)
        else:
            tagged.setdefault(language, []).append(name)
    if not kept:
        return None
    english = kept[0]

    forms: dict[str, list[str]] = {}
    all_languages = list(languages)
    if "en" not in all_languages:
        all_languages.append("en")
    for language in all_languages:
        language_forms = _native_order(english, tagged.get(language, []))
        for name in untagged:
            language_forms.append(name)
        if language_forms:
            forms[language] = language_forms
    english_forms = forms.setdefault("en", [])
    if english not in english_forms:
        english_forms.insert(0, english)
    return GlossaryEntry(id=entry_id, en=english, forms=forms)


def _skipped(registry_entry: dict) -> bool:
    """Diagnostic/config, disabled and hidden entities are never named."""
    if registry_entry.get("entity_category"):
        return True
    if registry_entry.get("disabled_by") or registry_entry.get("hidden_by"):
        return True
    return False


def _is_specific(name: str) -> bool:
    """A name of two or more words. One-word entity names ("Home", "Sun",
    "Time") are ordinary words in a reply; such an entity is only included
    when someone gave it an alias, i.e. wants it named."""
    return len(name.split()) >= 2


def _sorted_aliases(aliases) -> list[str]:
    """HA stores aliases as a set, so its list order changes between HA
    restarts; sort them so the restored name does not."""
    kept = []
    for alias in aliases or []:
        if isinstance(alias, str) and alias:
            kept.append(alias)
    return sorted(kept, key=str.lower)


def friendly_names(states: list[dict]) -> dict[str, str]:
    """{entity_id: friendly_name} from a REST state list."""
    friendly: dict[str, str] = {}
    for state in states or []:
        if not isinstance(state, dict):
            continue
        entity_id = state.get("entity_id")
        name = (state.get("attributes") or {}).get("friendly_name")
        if entity_id and isinstance(name, str):
            friendly[entity_id] = name
    return friendly


def build_glossary(
    areas: list[dict],
    entities: list[dict],
    states: list[dict],
    languages: list[str],
    entity_aliases: dict[str, list[str]] | None = None,
) -> Glossary:
    """A glossary of every area and every user-facing entity.

    *areas* / *entities* are the area and entity registry lists, *states* the
    REST state list (friendly names, and entities with no registry entry).
    *entity_aliases* maps entity_id to its aliases: the entity registry's list
    command leaves them out, so they are fetched separately.
    """
    aliases_by_entity = entity_aliases or {}
    entries: list[GlossaryEntry] = []
    for area in areas or []:
        if not isinstance(area, dict) or not area.get("area_id"):
            continue
        spellings = area_spellings(area)
        names = spellings[:1] + _sorted_aliases(spellings[1:])
        entry = _entry(area["area_id"], names, languages)
        if entry is not None:
            entries.append(entry)

    friendly = friendly_names(states)

    registered = set()
    for registry_entry in entities or []:
        if not isinstance(registry_entry, dict):
            continue
        entity_id = registry_entry.get("entity_id")
        if not entity_id:
            continue
        registered.add(entity_id)
        if _skipped(registry_entry):
            continue
        # No original_name fallback: for most entities it is only the
        # suffix ("Temperature") and would mask that ordinary word.
        name = friendly.get(entity_id) or registry_entry.get("name") or ""
        if not isinstance(name, str) or name == entity_id:
            continue
        aliases = _sorted_aliases(aliases_by_entity.get(entity_id))
        if not aliases and not _is_specific(name):
            continue
        entry = _entry(entity_id, [name] + aliases, languages)
        if entry is not None:
            entries.append(entry)

    for entity_id, name in friendly.items():
        if entity_id in registered or name == entity_id:
            continue
        if not _is_specific(name):
            continue
        entry = _entry(entity_id, [name], languages)
        if entry is not None:
            entries.append(entry)

    glossary = Glossary(entries)
    # Compile the two patterns requests use (inbound: every language,
    # outbound: English) now, in the refresh, not on a user's request.
    glossary.protect("")
    glossary.protect("", languages=["en"])
    return glossary


async def _entity_aliases(ws, entities: list[dict]) -> dict[str, list[str]]:
    """{entity_id: aliases} for the entities that could be named. Only the
    registry's get_entries command returns aliases."""
    wanted = []
    for registry_entry in entities or []:
        if isinstance(registry_entry, dict) and registry_entry.get("entity_id"):
            if not _skipped(registry_entry):
                wanted.append(registry_entry["entity_id"])
    if not wanted:
        return {}
    aliases: dict[str, list[str]] = {}
    # Full entries are large; chunk so no reply nears the websocket's 1 MiB
    # message limit (going over it drops the shared connection).
    for start in range(0, len(wanted), _GET_ENTRIES_CHUNK):
        chunk = wanted[start:start + _GET_ENTRIES_CHUNK]
        result = await ws.request("config/entity_registry/get_entries", entity_ids=chunk)
        for entity_id, extended in (result or {}).items():
            if isinstance(extended, dict) and extended.get("aliases"):
                aliases[entity_id] = list(extended["aliases"])
    return aliases


def _only(items: list[dict], entity_ids: set[str]) -> list[dict]:
    kept = []
    for item in items or []:
        if isinstance(item, dict) and item.get("entity_id") in entity_ids:
            kept.append(item)
    return kept


async def load_glossary(ws, rest, languages: list[str], states: list[dict] | None = None,
                        entity_ids: set[str] | None = None) -> Glossary | None:
    """Read the registries and build a glossary; None while the websocket is
    not connected. *states* is a REST state list the caller already has
    (fetched here when None). *entity_ids*, when given, limits the entities
    to those (areas are always all), so a caller that needs only a few names
    skips the alias requests for the rest. Read errors propagate: the
    refresh loop logs each distinct one once and keeps the current glossary
    (fail open)."""
    if not ws_is_ready(ws):
        return None
    areas = await ws.request_cached("config/area_registry/list")
    entities = await ws.request_cached("config/entity_registry/list")
    if states is None:
        states = await rest.list_states()
    if entity_ids is not None:
        entities = _only(entities, entity_ids)
        states = _only(states, entity_ids)
    aliases = await _entity_aliases(ws, entities)
    return build_glossary(areas, entities, states, languages, entity_aliases=aliases)
