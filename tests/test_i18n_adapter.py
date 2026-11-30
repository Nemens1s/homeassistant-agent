"""LanguageAdapter: inbound/outbound flows, thread prior, fail-open."""

import pytest

from app.i18n.adapter import LanguageAdapter, NoopLanguageAdapter
from app.i18n.client import LangMTError
from app.i18n.glossary import Glossary


GLOSSARY_YAML = """
- id: living_room
  en: living room
  ru: [гостиная, гостиной]
"""


class FakeMT:
    """Records calls and replays queued responses (or raises queued errors)."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    async def translate(self, text, src, tgt, allowed, prior=None):
        self.calls.append({"text": text, "src": src, "tgt": tgt, "allowed": allowed, "prior": prior})
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


class MT:
    """A translation result, as lang-mt would return it."""

    def __init__(self, text, src, confidence=0.99, translated=True):
        self.text = text
        self.src = src
        self.confidence = confidence
        self.translated = translated


@pytest.fixture()
def glossary(tmp_path):
    path = tmp_path / "glossary.yaml"
    path.write_text(GLOSSARY_YAML, encoding="utf-8")
    return Glossary.load(path)


def _adapter(client, glossary, **kwargs):
    return LanguageAdapter(
        client=client,
        glossary=glossary,
        languages=["en", "ru", "et"],
        default_language="en",
        min_confidence=0.5,
        **kwargs,
    )


async def test_noop_adapter_passes_text_through():
    adapter = NoopLanguageAdapter()
    inbound = await adapter.inbound("выключи свет", thread_id="t")
    assert inbound.english_text == "выключи свет"
    assert inbound.language == "en"
    assert inbound.translated is False
    assert await adapter.outbound("done", inbound) == "done"


async def test_inbound_protects_entities_and_restores_english(glossary):
    client = FakeMT([MT("turn off the light in the [E1]", src="ru")])
    adapter = _adapter(client, glossary)

    inbound = await adapter.inbound("выключи свет в гостиной", thread_id="t")

    assert client.calls[0]["text"] == "выключи свет в [E1]"
    assert client.calls[0]["src"] == "auto"
    assert client.calls[0]["tgt"] == "en"
    assert client.calls[0]["allowed"] == ["en", "ru", "et"]
    assert inbound.english_text == "turn off the light in the living room"
    assert inbound.language == "ru"
    assert inbound.translated is True
    assert inbound.original_text == "выключи свет в гостиной"
    assert inbound.glossary_hits == ["living_room"]
    assert inbound.source == "detector"


async def test_english_input_is_returned_unchanged(glossary):
    client = FakeMT([MT("turn off the light", src="en", translated=False)])
    adapter = _adapter(client, glossary)

    inbound = await adapter.inbound("turn off the light", thread_id="t")

    assert inbound.english_text == "turn off the light"
    assert inbound.language == "en"
    assert inbound.translated is False


async def test_thread_prior_is_sent_on_the_next_message(glossary):
    client = FakeMT([MT("the light", src="ru"), MT("the light", src="ru")])
    adapter = _adapter(client, glossary)

    await adapter.inbound("включи свет пожалуйста", thread_id="t")
    await adapter.inbound("включи свет пожалуйста", thread_id="t")

    assert client.calls[0]["prior"] is None
    assert client.calls[1]["prior"] == "ru"


async def test_priors_do_not_leak_between_threads(glossary):
    client = FakeMT([MT("the light", src="ru"), MT("the light", src="et")])
    adapter = _adapter(client, glossary)

    await adapter.inbound("свет", thread_id="a")
    await adapter.inbound("tuled", thread_id="b")

    assert client.calls[1]["prior"] is None


async def test_low_confidence_falls_back_to_the_thread_prior(glossary):
    client = FakeMT([
        MT("the light", src="ru", confidence=0.9),
        MT("?", src="et", confidence=0.2),
        MT("the light", src="ru", confidence=0.9),
    ])
    adapter = _adapter(client, glossary)

    await adapter.inbound("включи свет пожалуйста", thread_id="t")
    inbound = await adapter.inbound("включи свет пожалуйста", thread_id="t")

    assert inbound.language == "ru"
    assert inbound.source == "thread_prior"
    # The uncertain translation is redone with the prior as an explicit source.
    assert client.calls[2]["src"] == "ru"
    assert inbound.english_text == "the light"


async def test_low_confidence_without_a_prior_uses_the_default_language(glossary):
    client = FakeMT([MT("hmm", src="et", confidence=0.1)])
    adapter = _adapter(client, glossary)

    inbound = await adapter.inbound("hmm", thread_id="t")

    assert inbound.language == "en"
    assert inbound.source == "default"
    # Default is English, so the original text goes to the agent untranslated.
    assert inbound.english_text == "hmm"
    assert inbound.translated is False


async def test_inbound_fails_open_when_lang_mt_is_down(glossary):
    client = FakeMT([LangMTError("mt_timeout")])
    adapter = _adapter(client, glossary)

    inbound = await adapter.inbound("выключи свет", thread_id="t")

    assert inbound.english_text == "выключи свет"
    assert inbound.translated is False
    assert inbound.error == "mt_timeout"
    assert inbound.language == "en"


async def test_outbound_translates_the_reply_and_restores_native_names(glossary):
    client = FakeMT([
        MT("turned off the light in the [E1]", src="ru"),
        MT("Выключил свет в [E1]", src="en"),
    ])
    adapter = _adapter(client, glossary)

    inbound = await adapter.inbound("выключи свет в гостиной", thread_id="t")
    reply = await adapter.outbound("Turned off the light in the living room.", inbound)

    assert client.calls[1]["text"] == "Turned off the light in the [E1]."
    assert client.calls[1]["src"] == "en"
    assert client.calls[1]["tgt"] == "ru"
    assert reply == "Выключил свет в гостиная"


async def test_outbound_is_a_passthrough_for_english(glossary):
    client = FakeMT([MT("hello", src="en", translated=False)])
    adapter = _adapter(client, glossary)

    inbound = await adapter.inbound("hello", thread_id="t")
    assert await adapter.outbound("Hi there.", inbound) == "Hi there."
    assert len(client.calls) == 1


async def test_outbound_returns_english_when_translation_fails(glossary):
    client = FakeMT([MT("the light", src="ru"), LangMTError("mt_placeholder_lost")])
    adapter = _adapter(client, glossary)

    inbound = await adapter.inbound("свет", thread_id="t")
    reply = await adapter.outbound("The light is on.", inbound)

    assert reply == "The light is on."
    assert inbound.error == "mt_placeholder_lost"


async def test_to_english_translates_and_reports_source(glossary):
    mt = FakeMT([MT("Call mum.", "ru")])
    english, src = await _adapter(mt, glossary).to_english("Позвони маме.")
    assert (english, src) == ("Call mum.", "ru")
    assert mt.calls[0]["src"] == "auto"
    assert mt.calls[0]["tgt"] == "en"


async def test_to_english_keeps_english_text(glossary):
    mt = FakeMT([MT("Stop the vacuum.", "en", translated=False)])
    result = await _adapter(mt, glossary).to_english("Stop the vacuum.")
    assert result == ("Stop the vacuum.", "en")


async def test_to_english_fails_open(glossary):
    mt = FakeMT([LangMTError("mt_unavailable")])
    result = await _adapter(mt, glossary).to_english("Позвони маме.")
    assert result == ("Позвони маме.", "en")


async def test_from_english_skips_english(glossary):
    mt = FakeMT([])
    assert await _adapter(mt, glossary).from_english("Done.", "en") == "Done."
    assert mt.calls == []


async def test_from_english_translates(glossary):
    mt = FakeMT([MT("Готово.", "en")])
    assert await _adapter(mt, glossary).from_english("Done.", "ru") == "Готово."
    assert mt.calls[0]["src"] == "en"
    assert mt.calls[0]["tgt"] == "ru"


async def test_from_english_fails_open(glossary):
    mt = FakeMT([LangMTError("mt_timeout")])
    assert await _adapter(mt, glossary).from_english("Done.", "ru") == "Done."


async def test_noop_adapter_language_helpers():
    noop = NoopLanguageAdapter()
    assert await noop.to_english("Позвони") == ("Позвони", "en")
    assert await noop.from_english("Done.", "ru") == "Done."


async def test_thread_priors_are_bounded(glossary, monkeypatch):
    monkeypatch.setattr("app.i18n.adapter._MAX_PRIORS", 3)
    responses = []
    for _ in range(6):
        responses.append(MT("hello", src="ru"))
    client = FakeMT(responses)
    adapter = _adapter(client, glossary)

    for i in range(4):  # one more thread than the cap
        await adapter.inbound("привет как дела", thread_id=f"t{i}")
    await adapter.inbound("привет как дела", thread_id="t0")
    await adapter.inbound("привет как дела", thread_id="t3")

    assert client.calls[4]["prior"] is None  # t0 was the oldest: evicted
    assert client.calls[5]["prior"] == "ru"


# ---------- local detector + per-person prior ----------

class FakeDetector:
    """Answers every text with one fixed detection."""

    def __init__(self, detection):
        self.detection = detection
        self.calls = []

    def detect(self, text):
        self.calls.append(text)
        return self.detection


def _local_adapter(client, glossary, detection, **kwargs):
    return _adapter(client, glossary, detector=FakeDetector(detection), **kwargs)


async def test_confident_local_english_never_calls_lang_mt(glossary):
    client = FakeMT([])
    adapter = _local_adapter(client, glossary, ("en", 0.97))

    inbound = await adapter.inbound("turn off the light", thread_id="t")

    assert client.calls == []
    assert inbound.english_text == "turn off the light"
    assert inbound.language == "en"
    assert inbound.source == "local"
    assert inbound.translated is False


async def test_confident_local_russian_translates_with_an_explicit_source(glossary):
    client = FakeMT([MT("turn off the light in the [E1]", src="ru")])
    adapter = _local_adapter(client, glossary, ("ru", 1.0))

    inbound = await adapter.inbound("выключи свет в гостиной", thread_id="t")

    assert client.calls[0]["src"] == "ru"
    assert inbound.english_text == "turn off the light in the living room"
    assert inbound.language == "ru"
    assert inbound.source == "local"


async def test_local_detection_updates_the_thread_prior(glossary):
    client = FakeMT([MT("the light", src="ru"), MT("the light", src="ru")])
    adapter = _local_adapter(client, glossary, ("ru", 1.0))
    await adapter.inbound("выключи свет пожалуйста", thread_id="t")

    adapter._detector.detection = None
    await adapter.inbound("свет", thread_id="t")

    assert client.calls[1]["src"] == "ru"


async def test_low_confidence_uses_the_person_prior_first(glossary):
    client = FakeMT([MT("?", src="et", confidence=0.2), MT("the light please", src="ru")])
    adapter = _local_adapter(
        client, glossary, ("et", 0.3), person_languages={"person.ilja": "ru"})
    adapter._remember_prior("t", "et")

    inbound = await adapter.inbound("svet pozhaluista vkljuchi", thread_id="t",
                                    person_entity_id="person.ilja")

    assert client.calls[0]["src"] == "auto"
    assert client.calls[0]["prior"] == "ru"
    assert client.calls[1]["src"] == "ru"
    assert inbound.language == "ru"
    assert inbound.source == "person_prior"


async def test_low_confidence_without_a_person_uses_the_thread_prior(glossary):
    client = FakeMT([MT("?", src="et", confidence=0.2), MT("the light please", src="ru")])
    adapter = _local_adapter(
        client, glossary, ("et", 0.3), person_languages={"person.ilja": "en"})
    adapter._remember_prior("t", "ru")

    inbound = await adapter.inbound("svet pozhaluista vkljuchi", thread_id="t",
                                    person_entity_id="person.sofija")

    assert client.calls[0]["prior"] == "ru"
    assert inbound.source == "thread_prior"


async def test_short_text_uses_the_prior_without_detection(glossary):
    client = FakeMT([MT("the light", src="ru")])
    detector = FakeDetector(("en", 0.99))
    adapter = _adapter(client, glossary, detector=detector,
                       person_languages={"person.ilja": "ru"})

    inbound = await adapter.inbound("свет", thread_id="t", person_entity_id="person.ilja")

    assert detector.calls == []
    assert client.calls[0]["src"] == "ru"
    assert inbound.source == "person_prior"
    assert inbound.english_text == "the light"


async def test_short_english_with_an_english_prior_never_calls_lang_mt(glossary):
    client = FakeMT([])
    adapter = _adapter(client, glossary, person_languages={"person.ilja": "en"})

    inbound = await adapter.inbound("lights off", thread_id="t", person_entity_id="person.ilja")

    assert client.calls == []
    assert inbound.english_text == "lights off"


async def test_local_detection_of_an_unlisted_language_is_ignored(glossary):
    client = FakeMT([MT("turn on the light", src="ru")])
    adapter = _local_adapter(client, glossary, ("de", 0.99))

    await adapter.inbound("включи свет пожалуйста", thread_id="t")

    assert client.calls[0]["src"] == "auto"


async def test_a_failing_detector_falls_back_to_lang_mt(glossary):
    class Broken:
        def detect(self, text):
            raise RuntimeError("boom")

    client = FakeMT([MT("turn on the light", src="ru")])
    adapter = _adapter(client, glossary, detector=Broken())

    inbound = await adapter.inbound("включи свет пожалуйста", thread_id="t")

    assert client.calls[0]["src"] == "auto"
    assert inbound.source == "detector"


async def test_local_translation_failure_fails_open(glossary):
    client = FakeMT([LangMTError("mt_timeout")])
    adapter = _local_adapter(client, glossary, ("ru", 1.0))

    inbound = await adapter.inbound("включи свет пожалуйста", thread_id="t")

    assert inbound.english_text == "включи свет пожалуйста"
    assert inbound.translated is False
    assert inbound.error == "mt_timeout"


async def test_to_english_skips_lang_mt_for_a_confident_english_note(glossary):
    client = FakeMT([])
    adapter = _local_adapter(client, glossary, ("en", 0.95))

    assert await adapter.to_english("Stop the vacuum now.") == ("Stop the vacuum now.", "en")
    assert client.calls == []


async def test_to_english_uses_the_local_language_as_source(glossary):
    client = FakeMT([MT("Call mum tonight.", "ru")])
    adapter = _local_adapter(client, glossary, ("ru", 1.0))

    assert await adapter.to_english("Позвони маме вечером.") == ("Call mum tonight.", "ru")
    assert client.calls[0]["src"] == "ru"
