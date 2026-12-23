"""The language adapter.

It wraps the HTTP handlers, not the graph: inbound() turns whatever the user
said into English before the agent runs, outbound() turns the English reply
back into the user's language. The agent core, its prompts, tools and stored
messages stay English.

Every failure is fail-open: the agent still answers, in English.
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from dataclasses import dataclass, field

from app.i18n.client import MT_DOWN, LangMTClient, LangMTError
from app.i18n.detect import LOCAL_MIN_CONFIDENCE, MIN_WORDS
from app.i18n.glossary import PLACEHOLDER_RE, Glossary, mask_commands
from app.telemetry import conventions as C

log = logging.getLogger("agent.i18n")

_MAX_PRIORS = 500

def _log_failure(message: str, code: str) -> None:
    """A skip while lang-mt is known to be down is expected on every request;
    the tracker already logged the transition once."""
    if code == MT_DOWN:
        log.debug(message, code)
        return
    log.warning(message, code)


@dataclass
class Inbound:
    """What the adapter learned about one user message.

    Carried from inbound() to outbound() and to the telemetry attributes.
    ``error`` is set by whichever direction failed, so outbound() may fill it
    in after inbound() already returned.
    """

    english_text: str
    language: str
    confidence: float
    original_text: str
    translated: bool
    source: str = "detector"
    glossary_hits: list[str] = field(default_factory=list)
    error: str | None = None


class NoopLanguageAdapter:
    """Used when the language layer is off: lang-mt is never called."""

    enabled = False

    async def inbound(
        self, text: str, thread_id: str, person_entity_id: str | None = None
    ) -> Inbound:
        return Inbound(
            english_text=text,
            language="en",
            confidence=1.0,
            original_text=text,
            translated=False,
            source="default",
        )

    async def outbound(self, reply_en: str, inbound: Inbound) -> str:
        return reply_en

    def remember_language(self, thread_id: str, language: str) -> None:
        return None

    async def to_english(self, text: str) -> tuple[str, str]:
        return text, "en"

    async def from_english(self, text: str, language: str) -> str:
        return text

    async def aclose(self) -> None:
        return None


class LanguageAdapter:
    enabled = True

    def __init__(
        self,
        client: LangMTClient,
        glossary: Glossary,
        languages: list[str],
        default_language: str = "en",
        min_confidence: float = 0.5,
        tracer=None,
        detector=None,
        person_languages: dict[str, str] | None = None,
    ) -> None:
        self._tracer = tracer
        self._detector = detector
        self._person_languages = dict(person_languages or {})
        self._client = client
        self._glossary = glossary
        self._languages = list(languages)
        self._default_language = default_language
        self._min_confidence = min_confidence
        self._priors: OrderedDict[str, str] = OrderedDict()

    @property
    def glossary(self) -> Glossary:
        return self._glossary

    def set_glossary(self, glossary: Glossary) -> None:
        """Swap in a rebuilt glossary. One assignment, so a request in flight
        keeps whichever glossary it read first."""
        self._glossary = glossary

    def attach_health(self, health) -> None:
        """Let the lang-mt client skip calls while *health* says it is down."""
        self._client.health = health

    def remember_language(self, thread_id: str, language: str) -> None:
        """Record a thread's language learned without inbound() (a HassIL
        match), so its next short message gets the right prior."""
        self._remember_prior(thread_id, language)

    def _remember_prior(self, thread_id: str, language: str) -> None:
        self._priors[thread_id] = language
        self._priors.move_to_end(thread_id)
        while len(self._priors) > _MAX_PRIORS:
            self._priors.popitem(last=False)

    def _span(self, name: str):
        """Child span for one MT hop; the timings are what Grafana plots."""
        tracer = self._tracer
        if tracer is None:
            from app.telemetry.setup import get_tracer
            tracer = get_tracer()
        return tracer.start_as_current_span(name)

    async def inbound(
        self, text: str, thread_id: str, person_entity_id: str | None = None
    ) -> Inbound:
        with self._span(C.SPAN_LANG_INBOUND) as span:
            result = await self._inbound(text, thread_id, person_entity_id)
            try:
                span.set_attribute(C.GOSLING_LANG_DETECTED, result.language)
                span.set_attribute(C.GOSLING_LANG_CONFIDENCE, result.confidence)
                span.set_attribute(C.GOSLING_LANG_SOURCE, result.source)
                if result.error:
                    span.set_attribute(C.GOSLING_LANG_ERROR, result.error)
            except Exception:
                pass
            return result

    def _detect_local(self, text: str) -> tuple[str, float] | None:
        """A confident local detection, or None (no detector, short text,
        low confidence, a language outside the list, or a detector error).

        *text* is the glossary-protected text; the ``[E1]`` placeholders are
        removed first, so entity names neither count as words nor pull the
        guess towards a Latin-script language.
        """
        if self._detector is None:
            return None
        words = PLACEHOLDER_RE.sub(" ", text).split()
        if len(words) < MIN_WORDS:
            return None
        try:
            detection = self._detector.detect(" ".join(words))
        except Exception:
            log.warning("lang: local detection failed", exc_info=True)
            return None
        if detection is None:
            return None
        language, confidence = detection
        if language not in self._languages:
            return None
        if confidence < LOCAL_MIN_CONFIDENCE:
            return None
        return language, confidence

    def _prior(self, thread_id: str, person_entity_id: str | None) -> tuple[str | None, str]:
        """The language we believe in without detection, and where it came
        from: the thread's last language (what this conversation is actually
        in), then the speaker's configured language for a new thread."""
        thread_prior = self._priors.get(thread_id)
        if thread_prior is not None:
            self._priors.move_to_end(thread_id)
            return thread_prior, "thread_prior"
        if person_entity_id is not None:
            person_prior = self._person_languages.get(person_entity_id)
            if person_prior is not None:
                return person_prior, "person_prior"
        return None, "default"

    async def _inbound(self, text: str, thread_id: str, person_entity_id: str | None) -> Inbound:
        protected = self._glossary.protect(text)
        prior, prior_source = self._prior(thread_id, person_entity_id)

        detection = self._detect_local(protected.text)
        if detection is not None:
            language, confidence = detection
            return await self._inbound_known(
                text, thread_id, protected, language, confidence, "local")

        try:
            result = await self._client.translate(
                protected.text,
                src="auto",
                tgt="en",
                allowed=self._languages,
                prior=prior,
            )
        except LangMTError as exc:
            _log_failure("lang: inbound failed (%s) — passing the original text through", exc.code)
            return Inbound(
                english_text=text,
                language=prior or self._default_language,
                confidence=0.0,
                original_text=text,
                translated=False,
                source=prior_source,
                glossary_hits=protected.hits,
                error=exc.code,
            )

        language = result.src
        source = "detector"
        english = result.text
        translated = result.translated
        error = None

        if result.confidence < self._min_confidence:
            language = prior or self._default_language
            source = prior_source
            if language != result.src:
                english, translated, error = await self._retranslate(protected.text, language)

        if language == "en":
            english = text
            translated = False
        else:
            english = self._glossary.restore(english, protected, "en")

        self._remember_prior(thread_id, language)

        return Inbound(
            english_text=english,
            language=language,
            confidence=result.confidence,
            original_text=text,
            translated=translated,
            source=source,
            glossary_hits=protected.hits,
            error=error,
        )

    async def _inbound_known(
        self, text, thread_id, protected, language, confidence, source
    ) -> Inbound:
        """Inbound when the language is already known: English skips lang-mt,
        anything else is translated with an explicit source language."""
        english = text
        translated = False
        error = None
        if language != "en":
            english, translated, error = await self._retranslate(protected.text, language)
            if error is None:
                english = self._glossary.restore(english, protected, "en")
            else:
                english = text
        self._remember_prior(thread_id, language)
        return Inbound(
            english_text=english,
            language=language,
            confidence=confidence,
            original_text=text,
            translated=translated,
            source=source,
            glossary_hits=protected.hits,
            error=error,
        )

    async def _retranslate(self, protected_text: str, language: str) -> tuple[str, bool, str | None]:
        if language == "en":
            return protected_text, False, None
        try:
            retry = await self._client.translate(
                protected_text, src=language, tgt="en", allowed=self._languages
            )
        except LangMTError as exc:
            _log_failure("lang: inbound retry failed (%s)", exc.code)
            return protected_text, False, exc.code
        return retry.text, retry.translated, None

    async def outbound(self, reply_en: str, inbound: Inbound) -> str:
        if inbound.language == "en" or not reply_en:
            return reply_en

        with self._span(C.SPAN_LANG_OUTBOUND) as span:
            reply = await self._outbound(reply_en, inbound)
            try:
                span.set_attribute(C.GOSLING_LANG_DETECTED, inbound.language)
                if inbound.error:
                    span.set_attribute(C.GOSLING_LANG_ERROR, inbound.error)
            except Exception:
                pass
            return reply

    async def _outbound(self, reply_en: str, inbound: Inbound) -> str:
        reply, error = await self._from_english(reply_en, inbound.language)
        if error is not None:
            _log_failure("lang: outbound failed (%s) — replying in English", error)
            inbound.error = error
        return reply

    async def _from_english(self, text: str, language: str) -> tuple[str, str | None]:
        """English → *language* with entity names and slash commands
        protected. Returns the text and an error code; on failure the English
        text comes back unchanged."""
        protected = mask_commands(self._glossary.protect(text, languages=["en"]))
        try:
            result = await self._client.translate(
                protected.text, src="en", tgt=language, allowed=self._languages
            )
        except LangMTError as exc:
            return text, exc.code
        return self._glossary.restore(result.text, protected, language), None

    async def to_english(self, text: str) -> tuple[str, str]:
        """Translate free text (a memory note) to English for storage.
        Returns (english, source language). Fail-open: the text as-is."""
        if not text:
            return text, "en"
        protected = self._glossary.protect(text)
        src = "auto"
        detection = self._detect_local(protected.text)
        if detection is not None:
            src = detection[0]
            if src == "en":
                return text, "en"
        try:
            result = await self._client.translate(
                protected.text, src=src, tgt="en", allowed=self._languages
            )
        except LangMTError as exc:
            _log_failure("lang: to_english failed (%s) — keeping the original text", exc.code)
            return text, "en"
        if result.src == "en" or not result.translated:
            return text, "en"
        return self._glossary.restore(result.text, protected, "en"), result.src

    async def from_english(self, text: str, language: str) -> str:
        """Translate harness-produced English (a notification) into *language*.
        Fail-open: English."""
        if language == "en" or not text:
            return text
        translated, error = await self._from_english(text, language)
        if error is not None:
            _log_failure("lang: from_english failed (%s) — sending English", error)
        return translated

    async def aclose(self) -> None:
        await self._client.aclose()
