"""Language adapter at the HTTP edge: the agent core never sees non-English
text, only this package does. Design notes live in
docs/superpowers/specs/2026-09-29-multilingual-language-layer-design.md."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from app.i18n.adapter import Inbound, LanguageAdapter, NoopLanguageAdapter
from app.i18n.client import LangMTClient
from app.i18n.detect import build_detector
from app.i18n.glossary import Glossary
from app.telemetry import conventions as C

log = logging.getLogger("agent.i18n")

# Where the hand-written glossary used to live; it is no longer read.
LEGACY_GLOSSARY_PATH = "/config/gosling/glossary.yaml"

__all__ = [
    "Inbound",
    "set_language_attributes",
    "LanguageAdapter",
    "NoopLanguageAdapter",
    "build_language_adapter",
]


def build_language_adapter(settings):
    """Build the adapter for *settings*; a no-op one when the layer is off.

    Startup never fails here: an unreachable lang-mt is a warning, and every
    request then fails open. The glossary starts empty; the app fills it from
    the HA registries once they can be read (see glossary_source.py).
    """
    if not settings.language_layer_enabled:
        return NoopLanguageAdapter()

    if Path(LEGACY_GLOSSARY_PATH).exists():
        log.warning(
            "lang: %s is no longer read — names now come from HA's area and "
            "entity registries; add any extra spellings as aliases in the HA UI",
            LEGACY_GLOSSARY_PATH)

    if len(settings.languages) < 2:
        log.warning(
            "lang: layer enabled but languages=%s — nothing will be translated; "
            "list the household's languages in `languages`", settings.languages)

    client = LangMTClient(settings.lang_mt_url, timeout_s=settings.lang_mt_timeout_s)
    log.info(
        "lang: layer enabled — mt=%s languages=%s",
        settings.lang_mt_url, settings.languages,
    )
    return LanguageAdapter(
        client=client,
        glossary=Glossary([]),
        languages=settings.languages,
        default_language=settings.default_language,
        min_confidence=settings.min_confidence,
        detector=build_detector(settings.languages),
        person_languages=settings.person_language_lookup,
    )


def set_language_attributes(span, adapter, inbound=None, reply_native=None) -> None:
    """Put the gosling.lang.* attributes on the request's root span.

    gosling.input.text / gosling.output.text stay English; these attributes are
    what the user actually said and heard. Never raises — telemetry must not
    break a request.
    """
    try:
        enabled = bool(getattr(adapter, "enabled", False))
        span.set_attribute(C.GOSLING_LANG_ENABLED, enabled)
        if not enabled or inbound is None:
            return
        span.set_attribute(C.GOSLING_LANG_DETECTED, inbound.language)
        span.set_attribute(C.GOSLING_LANG_CONFIDENCE, inbound.confidence)
        span.set_attribute(C.GOSLING_LANG_SOURCE, inbound.source)
        span.set_attribute(C.GOSLING_LANG_ORIGINAL_TEXT, inbound.original_text)
        if inbound.glossary_hits:
            span.set_attribute(
                C.GOSLING_LANG_GLOSSARY_HITS, json.dumps(inbound.glossary_hits)
            )
        if reply_native is not None:
            span.set_attribute(C.GOSLING_LANG_REPLY_NATIVE, reply_native)
        if inbound.error:
            span.set_attribute(C.GOSLING_LANG_ERROR, inbound.error)
    except Exception:
        pass
