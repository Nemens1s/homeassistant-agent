"""Local language identification, run before lang-mt.

Most messages are English; detecting that locally (well under a millisecond)
lets the adapter skip the lang-mt round-trip entirely. Candidates are limited
to `settings.languages`, so the detector never guesses a language the
household does not speak.
"""

from __future__ import annotations

import logging

log = logging.getLogger("agent.i18n")

# Detectors are unreliable on one- or two-word texts; those go
# to lang-mt with the prior as a hint.
MIN_WORDS = 3

# lingua's confidence values add up to 1 over the configured languages, so a
# bare "top language wins" is meaningless with two of them. Below this the
# adapter asks lang-mt instead.
LOCAL_MIN_CONFIDENCE = 0.9


class LinguaDetector:
    """`detect(text) -> (language, confidence)` over the configured languages."""

    def __init__(self, languages: list[str]) -> None:
        from lingua import IsoCode639_1, LanguageDetectorBuilder

        codes = []
        for language in languages:
            try:
                codes.append(IsoCode639_1.from_str(language))
            except ValueError:
                log.warning("lang: no local detector model for %r — skipped", language)
        self._detector = None
        if len(codes) >= 2:
            builder = LanguageDetectorBuilder.from_iso_codes_639_1(*codes)
            self._detector = builder.with_preloaded_language_models().build()

    def detect(self, text: str) -> tuple[str, float] | None:
        """The most likely language and its confidence, or None when the
        detector cannot tell (fewer than two usable languages, empty text)."""
        if self._detector is None:
            return None
        values = self._detector.compute_language_confidence_values(text)
        if not values or values[0].value <= 0:
            return None
        best = values[0]
        return best.language.iso_code_639_1.name.lower(), float(best.value)


def build_detector(languages: list[str]):
    """The local detector, or None if it cannot be built (fail-open: the
    adapter then behaves as before, lang-mt detects)."""
    try:
        return LinguaDetector(languages)
    except Exception:
        log.warning("lang: local language detector unavailable", exc_info=True)
        return None
