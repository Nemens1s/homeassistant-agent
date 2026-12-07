"""Entity glossary: protects device and room names from the MT models.

Translation models mangle proper nouns,
so every known name is swapped for a placeholder before translation and put
back afterwards — as the English canonical form on the way in, as the first
native form on the way out. The names come from HA's area and entity
registries (see glossary_source.py).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# NLLB's sentencepiece vocabulary has no ⟦ or ⟧ — they become <unk> and the
# placeholder is destroyed at tokenization. Brackets survive.
PLACEHOLDER_OPEN = "["
PLACEHOLDER_CLOSE = "]"


def placeholder(index: int) -> str:
    return f"{PLACEHOLDER_OPEN}E{index}{PLACEHOLDER_CLOSE}"


PLACEHOLDER_RE = re.compile(
    re.escape(PLACEHOLDER_OPEN) + r"E\d+" + re.escape(PLACEHOLDER_CLOSE)
)


@dataclass(slots=True)
class GlossaryEntry:
    id: str
    en: str
    forms: dict[str, list[str]] = field(default_factory=dict)

    def native(self, language: str) -> str:
        """The form to restore for *language* — the nominative, or English."""
        forms = self.forms.get(language) or []
        if forms:
            return forms[0]
        return self.en


@dataclass(slots=True)
class Protected:
    """Result of protecting a text: masked text plus what each mask stands for."""

    text: str
    entries: dict[str, GlossaryEntry] = field(default_factory=dict)
    hits: list[str] = field(default_factory=list)


class _Matcher:
    """One compiled pattern over a set of forms, plus form -> entry lookup."""

    def __init__(self, pattern: re.Pattern | None, by_form: dict[str, GlossaryEntry]) -> None:
        self.pattern = pattern
        self.by_form = by_form

    def lookup(self, matched: str) -> GlossaryEntry | None:
        """The entry for text the pattern matched. The regex's case-insensitive
        rules differ from casefold() for a few letters (dotted İ, the Kelvin
        sign), so a miss falls back to asking the regex engine itself."""
        entry = self.by_form.get(matched.casefold())
        if entry is not None:
            return entry
        for form, candidate in self.by_form.items():
            if re.fullmatch(re.escape(form), matched, re.IGNORECASE):
                return candidate
        return None


class Glossary:
    """Immutable once built: the app swaps in a new instance on refresh, so
    the compiled patterns below never go stale."""

    def __init__(self, entries: list[GlossaryEntry]) -> None:
        self._entries = entries
        # Keyed by the sorted language filter; None matches every language.
        # Typically two keys are ever used (all languages, and English).
        self._matchers: dict[tuple[str, ...] | None, _Matcher] = {}

    def __len__(self) -> int:
        return len(self._entries)

    @property
    def entries(self) -> list[GlossaryEntry]:
        return list(self._entries)

    def _matcher(self, languages: list[str] | None) -> _Matcher:
        key = None if languages is None else tuple(sorted(languages))
        matcher = self._matchers.get(key)
        if matcher is not None:
            return matcher

        # Each distinct form once, first entry wins. A Latin name listed under
        # every language is still matched only once.
        by_form: dict[str, GlossaryEntry] = {}
        for entry in self._entries:
            for language, forms in entry.forms.items():
                if languages is not None and language not in languages:
                    continue
                for form in forms:
                    folded = form.casefold()
                    if folded and folded not in by_form:
                        by_form[folded] = entry

        pattern = None
        if by_form:
            # Longest first, so "living room" wins over "room" at the same
            # spot. Whole words only: "Sun" must not match inside "Sunday".
            ordered = sorted(by_form, key=len, reverse=True)
            alternatives = []
            for form in ordered:
                alternatives.append(re.escape(form))
            pattern = re.compile(
                # A dot between word characters joins them too, so the
                # "kitchen" in "light.kitchen" is part of an entity_id.
                r"(?<!\w)(?<!\w\.)(?:" + "|".join(alternatives) + r")(?!\w)(?!\.\w)",
                re.IGNORECASE,
            )
        matcher = _Matcher(pattern, by_form)
        self._matchers[key] = matcher
        return matcher

    def protect(self, text: str, languages: list[str] | None = None) -> Protected:
        """Replace known names with placeholders: whole words, longest match
        first, numbered left to right.

        *languages* limits which form lists are matched; None matches them all.
        """
        matcher = self._matcher(languages)
        if matcher.pattern is None:
            return Protected(text=text)

        entries: dict[str, GlossaryEntry] = {}
        hits: list[str] = []
        by_entry: dict[str, str] = {}
        pieces = []
        cursor = 0
        for match in matcher.pattern.finditer(text):
            entry = matcher.lookup(match.group(0))
            if entry is None:
                continue
            mark = by_entry.get(entry.id)
            if mark is None:
                mark = placeholder(len(entries) + 1)
                by_entry[entry.id] = mark
                entries[mark] = entry
                hits.append(entry.id)
            pieces.append(text[cursor:match.start()])
            pieces.append(mark)
            cursor = match.end()
        pieces.append(text[cursor:])
        result = "".join(pieces)

        return Protected(text=result, entries=entries, hits=hits)

    def restore(self, text: str, protected: Protected, language: str) -> str:
        """Put the names back, in *language*. Unknown placeholders are dropped."""
        result = text
        for mark, entry in protected.entries.items():
            if language == "en":
                replacement = entry.en
            else:
                replacement = entry.native(language)
            result = result.replace(mark, replacement)
        return result
