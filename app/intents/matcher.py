"""HassIL over the user's untranslated text.

One `hassil.Intents` per configured language, loaded from the templates the
`home-assistant-intents` package bundles and limited to the intents the
`ai_*` descriptions declare (`INTENT:` clauses, see mapping.py). The `area` and `name` slot lists come from the registry
glossary (names and HA aliases, per language) and are swapped in whole on
every glossary refresh, so a request in flight keeps the lists it started
with.

A match counts only when it covers a whole template and resolves to exactly
one rule. That is also the deferral guard: no template has a
"when …" / "after …" clause, so such a sentence never matches and the agent
handles it. Never raises: any error is a miss.
"""

from __future__ import annotations

import difflib
import logging
from dataclasses import dataclass, field

from hassil import Intents, TextSlotList, recognize_best
from home_assistant_intents import get_intents

from app.intents.mapping import MappingRule, Resolved, resolve, slot_value

log = logging.getLogger("agent.intents")

# Slot lists the templates reference that this home does not fill.
_EMPTY_LISTS = ("floor",)
# A mis-heard word span is corrected only when it is this close to a name.
FUZZY_CUTOFF = 0.85
# Longest name, in words, the correction looks for.
_MAX_NAME_WORDS = 4


@dataclass(frozen=True)
class HassilMatch:
    """One resolved match: what fires, and what the user said it in."""

    language: str
    intent: str
    slots: dict
    entity_id: str
    params: dict
    name: str = ""

    # The English sentence the agent's history stores for a non-English
    # match (an English one keeps the user's own words).
    english: str = ""

    def english_text(self) -> str:
        return self.english

    def as_call(self) -> dict:
        return {"entity_id": self.entity_id, "params": dict(self.params),
                "name": self.name, "intent": self.intent, "language": self.language}


@dataclass
class _Language:
    # None while no ai_* description declares an intent this language has.
    intents: Intents | None
    slot_lists: dict = field(default_factory=dict)
    # Every spelling in the slot lists, lowercased, for the STT correction.
    spellings: set[str] = field(default_factory=set)


def _load_intents(language: str, wanted: set[str]) -> Intents | None:
    data = get_intents(language)
    if data is None:
        return None
    kept = {}
    for name, intent in (data.get("intents") or {}).items():
        if name in wanted:
            kept[name] = intent
    if not kept:
        return None
    data["intents"] = kept
    return Intents.from_dict(data)


def _empty_slot_lists() -> dict:
    lists = {"area": TextSlotList.from_tuples([]), "name": TextSlotList.from_tuples([])}
    for name in _EMPTY_LISTS:
        lists[name] = TextSlotList.from_tuples([])
    return lists


def _forms(entry, language: str) -> list[str]:
    """The names of a glossary entry a speaker of *language* may use."""
    forms = [entry.en]
    for form in entry.forms.get(language) or []:
        if form not in forms:
            forms.append(form)
    return forms


# How each intent is reworded in English; {target} is what it acts on.
_ENGLISH_VERBS = {
    "HassTurnOn": "turn on {target}",
    "HassTurnOff": "turn off {target}",
    "HassLightSet": "set {target} to {brightness}%",
    "HassVacuumStart": "start {target}",
    "HassVacuumReturnToBase": "send {target} back to its base",
}


def _intent_words(intent: str) -> str:
    """HassSetPosition -> "set position"."""
    name = intent.removeprefix("Hass")
    words = []
    current = ""
    for letter in name:
        if letter.isupper() and current:
            words.append(current.lower())
            current = ""
        current += letter
    if current:
        words.append(current.lower())
    return " ".join(words)


def english_rewording(intent: str, slots: dict, names: dict[str, str]) -> str:
    """A plain English sentence for a match; *names* maps area and entity
    ids to their English names."""
    name = slots.get("name")
    if isinstance(name, str) and name:
        target = "the " + names.get(name, name)
    else:
        domain = str(slots.get("domain") or "device").replace("_", " ")
        target = f"the {domain}s"
    area = slots.get("area")
    if isinstance(area, str) and area:
        target += " in the " + names.get(area, area.replace("_", " "))
    template = _ENGLISH_VERBS.get(intent)
    if template is None:
        return f"{_intent_words(intent)} {target}"
    values = {"target": target}
    for key, value in slots.items():
        values.setdefault(key, slot_value(value))
    try:
        return template.format(**values)
    except KeyError:
        return f"{_intent_words(intent)} {target}"


def _correct(text: str, spellings: set[str]) -> str | None:
    """*text* with one mis-heard word span replaced by the one name it is
    close to; None when there is no such span or more than one."""
    words = text.split()
    candidates = []
    for size in range(1, _MAX_NAME_WORDS + 1):
        for start in range(0, len(words) - size + 1):
            span = " ".join(words[start:start + size]).lower()
            if span in spellings:
                continue
            close = difflib.get_close_matches(span, spellings, n=2, cutoff=FUZZY_CUTOFF)
            if len(close) != 1:
                continue
            candidates.append((start, size, close[0]))
    if len(candidates) != 1:
        return None
    start, size, name = candidates[0]
    return " ".join(words[:start] + [name] + words[start + size:])


class HassilMatcher:
    def __init__(self, languages: list[str]) -> None:
        # Every rule the ai_* descriptions declare, and the actions that may
        # fire now (entity_id -> display name). Nothing fires before set_menu.
        self._rules: list[MappingRule] = []
        self._action_names: dict[str, str] = {}
        self._wanted: frozenset[str] = frozenset()
        self._english_names: dict[str, str] = {}
        self._unnamed: set[str] | None = None
        self._languages: dict[str, _Language] = {}
        for language in languages:
            if language in self._languages:
                continue
            try:
                has_templates = get_intents(language) is not None
            except Exception:
                log.warning("hassil: could not load the %s templates", language, exc_info=True)
                continue
            if not has_templates:
                log.info("hassil: Home Assistant has no templates for language %s; skipped",
                         language)
                continue
            self._languages[language] = _Language(None, _empty_slot_lists())

    @property
    def languages(self) -> list[str]:
        return list(self._languages)

    @property
    def named_entities(self) -> set[str]:
        """The entity ids some rule names; the only ones matchable by name."""
        named = set()
        for rule in self._rules:
            if rule.name:
                named.add(rule.name)
        return named

    def set_menu(self, rules: list[MappingRule], actions: dict[str, str]) -> None:
        """The rules every ai_* description declares, and the actions that may
        fire now (*actions*: entity_id -> display name; an automation turned
        off in HA is left out).

        A match is resolved over every rule before the action check, so two
        applicable rules still fall through when one points at an action
        that is off. Templates are reloaded only when the set of declared
        intents changes."""
        wanted = set()
        for rule in rules:
            wanted.add(rule.intent)
        wanted = frozenset(wanted)
        if wanted != self._wanted:
            self._load(wanted)
            self._wanted = wanted
        self._rules = list(rules)
        self._action_names = dict(actions)

    def _load(self, wanted: frozenset[str]) -> None:
        loaded = []
        for language, state in self._languages.items():
            try:
                state.intents = _load_intents(language, wanted)
            except Exception:
                log.warning("hassil: could not load the %s templates", language, exc_info=True)
                state.intents = None
            if state.intents is not None:
                loaded.append(f"{language}={sorted(state.intents.intents)}")
        log.info("hassil: loaded intents %s", " ".join(loaded) or "(none)")

    def set_glossary(self, glossary, friendly: dict[str, str] | None = None) -> None:
        """Rebuild the area and name slot lists from *glossary*. Names are
        limited to the entities a rule names; one the glossary leaves out (a
        one-word name with no alias) falls back to its *friendly* name."""
        friendly = friendly or {}
        named = self.named_entities
        entries = {}
        english_names = {}
        for entry in glossary.entries:
            entries[entry.id] = entry
            english_names[entry.id] = entry.en
        unnamed = set()
        for entity_id in sorted(named):
            if entity_id in entries:
                continue
            if entity_id in friendly:
                english_names[entity_id] = friendly[entity_id]
            else:
                unnamed.add(entity_id)
        # Refreshes repeat every few minutes; log only when the set changes.
        if unnamed != self._unnamed and unnamed:
            log.warning("hassil: no name in HA for %s; their rules cannot match",
                        ", ".join(sorted(unnamed)))
        self._unnamed = unnamed
        for language, state in self._languages.items():
            areas = []
            names = []
            spellings = set()
            for entry in entries.values():
                is_entity = "." in entry.id
                if is_entity and entry.id not in named:
                    continue
                for form in _forms(entry, language):
                    if is_entity:
                        domain = entry.id.split(".", 1)[0]
                        names.append((form, entry.id, {"domain": domain}))
                    else:
                        areas.append((form, entry.id))
                    spellings.add(form.lower())
            for entity_id in sorted(named):
                if entity_id in entries or entity_id not in friendly:
                    continue
                domain = entity_id.split(".", 1)[0]
                names.append((friendly[entity_id], entity_id, {"domain": domain}))
                spellings.add(friendly[entity_id].lower())
            lists = _empty_slot_lists()
            # Names are literal text: "(", "[" or "|" in an HA name is not
            # template syntax (and an unbalanced one would not parse).
            lists["area"] = TextSlotList.from_tuples(areas, allow_template=False)
            lists["name"] = TextSlotList.from_tuples(names, allow_template=False)
            # One assignment each: a request in flight keeps its lists.
            state.slot_lists = lists
            state.spellings = spellings
        self._english_names = english_names

    def match(self, text: str, area_id: str | None = None,
              area_name: str | None = None) -> HassilMatch | None:
        """The one action *text* asks for, in whichever configured language
        it is in; None when nothing (or more than one thing) matches."""
        if not text or not text.strip() or not self._action_names:
            return None
        context = None
        if area_id and area_name:
            context = {"area": {"value": area_id, "text": area_name}}
        hits = []
        for language, state in self._languages.items():
            if state.intents is None:
                continue
            try:
                hit = self._match_language(text, language, state, context)
            except Exception:
                log.warning("hassil: matching failed (%s)", language, exc_info=True)
                hit = None
            if hit is not None:
                hits.append(hit)
        if not hits:
            return None
        first = hits[0]
        for hit in hits[1:]:
            if (hit.entity_id, hit.params) != (first.entity_id, first.params):
                log.info("hassil: languages disagree on %r; falling through", text)
                return None
        return first

    def _match_language(self, text, language, state, context) -> HassilMatch | None:
        resolved = self._recognize(text, language, state, context)
        if resolved is None:
            corrected = _correct(text, state.spellings)
            if corrected is not None:
                resolved = self._recognize(corrected, language, state, context)
        if resolved is None:
            return None
        intent, slots, found = resolved
        if language == "en":
            english = text
        else:
            english = english_rewording(intent, slots, self._english_names)
        return HassilMatch(
            language=language,
            intent=intent,
            slots=slots,
            entity_id=found.rule.action,
            params=found.params,
            name=self._action_names.get(found.rule.action, ""),
            english=english,
        )

    def _recognize(self, text, language, state, context) -> tuple[str, dict, Resolved] | None:
        result = recognize_best(
            text, state.intents, slot_lists=state.slot_lists,
            intent_context=context, language=language,
        )
        if result is None or result.unmatched_entities:
            return None
        slots = {}
        for key, entity in result.entities.items():
            slots[key] = entity.value
        # A name-only match has no domain slot; the entity's domain is it.
        name = slots.get("name")
        if isinstance(name, str) and "." in name and "domain" not in slots:
            slots["domain"] = name.split(".", 1)[0]
        found = resolve(self._rules, result.intent.name, slots)
        if found is None or found.rule.action not in self._action_names:
            return None
        return result.intent.name, slots, found
