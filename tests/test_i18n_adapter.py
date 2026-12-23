"""LanguageAdapter: inbound/outbound flows, thread prior, fail-open."""

import pytest

from app.i18n.adapter import LanguageAdapter, NoopLanguageAdapter
from app.i18n.client import LangMTError
from app.i18n.glossary import Glossary, GlossaryEntry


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
def glossary():
    return Glossary([GlossaryEntry(id="living_room", en="living room", forms={"en": ["living room"], "de": ["Wohnzimmer", "Wohnzimmers"]})])


def _adapter(client, glossary, **kwargs):
    return LanguageAdapter(
        client=client,
        glossary=glossary,
        languages=["en", "de", "fr"],
        default_language="en",
        min_confidence=0.5,
        **kwargs,
    )


async def test_noop_adapter_passes_text_through():
    adapter = NoopLanguageAdapter()
    inbound = await adapter.inbound("schalte das Licht aus", thread_id="t")
    assert inbound.english_text == "schalte das Licht aus"
    assert inbound.language == "en"
    assert inbound.translated is False
    assert await adapter.outbound("done", inbound) == "done"


async def test_inbound_protects_entities_and_restores_english(glossary):
    client = FakeMT([MT("turn off the light in the [E1]", src="de")])
    adapter = _adapter(client, glossary)

    inbound = await adapter.inbound("schalte das Licht des Wohnzimmers aus", thread_id="t")

    assert client.calls[0]["text"] == "schalte das Licht des [E1] aus"
    assert client.calls[0]["src"] == "auto"
    assert client.calls[0]["tgt"] == "en"
    assert client.calls[0]["allowed"] == ["en", "de", "fr"]
    assert inbound.english_text == "turn off the light in the living room"
    assert inbound.language == "de"
    assert inbound.translated is True
    assert inbound.original_text == "schalte das Licht des Wohnzimmers aus"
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
    client = FakeMT([MT("the light", src="de"), MT("the light", src="de")])
    adapter = _adapter(client, glossary)

    await adapter.inbound("mach bitte das Licht an", thread_id="t")
    await adapter.inbound("mach bitte das Licht an", thread_id="t")

    assert client.calls[0]["prior"] is None
    assert client.calls[1]["prior"] == "de"


async def test_priors_do_not_leak_between_threads(glossary):
    client = FakeMT([MT("the light", src="de"), MT("the light", src="fr")])
    adapter = _adapter(client, glossary)

    await adapter.inbound("Licht", thread_id="a")
    await adapter.inbound("tuled", thread_id="b")

    assert client.calls[1]["prior"] is None


async def test_low_confidence_falls_back_to_the_thread_prior(glossary):
    client = FakeMT([
        MT("the light", src="de", confidence=0.9),
        MT("?", src="fr", confidence=0.2),
        MT("the light", src="de", confidence=0.9),
    ])
    adapter = _adapter(client, glossary)

    await adapter.inbound("mach bitte das Licht an", thread_id="t")
    inbound = await adapter.inbound("mach bitte das Licht an", thread_id="t")

    assert inbound.language == "de"
    assert inbound.source == "thread_prior"
    assert client.calls[2]["src"] == "de"
    assert inbound.english_text == "the light"


async def test_low_confidence_without_a_prior_uses_the_default_language(glossary):
    client = FakeMT([MT("hmm", src="fr", confidence=0.1)])
    adapter = _adapter(client, glossary)

    inbound = await adapter.inbound("hmm", thread_id="t")

    assert inbound.language == "en"
    assert inbound.source == "default"
    assert inbound.english_text == "hmm"
    assert inbound.translated is False


async def test_inbound_fails_open_when_lang_mt_is_down(glossary):
    client = FakeMT([LangMTError("mt_timeout")])
    adapter = _adapter(client, glossary)

    inbound = await adapter.inbound("schalte das Licht aus", thread_id="t")

    assert inbound.english_text == "schalte das Licht aus"
    assert inbound.translated is False
    assert inbound.error == "mt_timeout"
    assert inbound.language == "en"


async def test_outbound_translates_the_reply_and_restores_native_names(glossary):
    client = FakeMT([
        MT("turned off the light in the [E1]", src="de"),
        MT("Licht im [E1] ausgeschaltet", src="en"),
    ])
    adapter = _adapter(client, glossary)

    inbound = await adapter.inbound("schalte das Licht des Wohnzimmers aus", thread_id="t")
    reply = await adapter.outbound("Turned off the light in the living room.", inbound)

    assert client.calls[1]["text"] == "Turned off the light in the [E1]."
    assert client.calls[1]["src"] == "en"
    assert client.calls[1]["tgt"] == "de"
    assert reply == "Licht im Wohnzimmer ausgeschaltet"


async def test_outbound_keeps_slash_commands_untranslated(glossary):
    client = FakeMT([
        MT("turn off the [E1]", src="de"),
        MT("Im [E1] nicht möglich. Versuche [E2], [E3] <Name> oder [E4].", src="en"),
    ])
    adapter = _adapter(client, glossary)

    inbound = await adapter.inbound("schalte das Wohnzimmer aus", thread_id="t")
    reply = await adapter.outbound(
        "Not possible in the living room. Try /actions, /run <name>, or /help.", inbound)

    assert client.calls[1]["text"] == (
        "Not possible in the [E1]. Try [E2], [E3] <name>, or [E4].")
    assert reply == "Im Wohnzimmer nicht möglich. Versuche /actions, /run <Name> oder /help."


async def test_from_english_keeps_slash_commands_untranslated(glossary):
    client = FakeMT([MT("Schreibe [E1] für Hilfe.", src="en")])
    adapter = _adapter(client, glossary)

    reply = await adapter.from_english("Type /help for help.", "de")

    assert client.calls[0]["text"] == "Type [E1] for help."
    assert reply == "Schreibe /help für Hilfe."


async def test_outbound_is_a_passthrough_for_english(glossary):
    client = FakeMT([MT("hello", src="en", translated=False)])
    adapter = _adapter(client, glossary)

    inbound = await adapter.inbound("hello", thread_id="t")
    assert await adapter.outbound("Hi there.", inbound) == "Hi there."
    assert len(client.calls) == 1


async def test_outbound_returns_english_when_translation_fails(glossary):
    client = FakeMT([MT("the light", src="de"), LangMTError("mt_placeholder_lost")])
    adapter = _adapter(client, glossary)

    inbound = await adapter.inbound("Licht", thread_id="t")
    reply = await adapter.outbound("The light is on.", inbound)

    assert reply == "The light is on."
    assert inbound.error == "mt_placeholder_lost"


async def test_to_english_translates_and_reports_source(glossary):
    mt = FakeMT([MT("Call mum.", "de")])
    english, src = await _adapter(mt, glossary).to_english("Ruf Mama an.")
    assert (english, src) == ("Call mum.", "de")
    assert mt.calls[0]["src"] == "auto"
    assert mt.calls[0]["tgt"] == "en"


async def test_to_english_keeps_english_text(glossary):
    mt = FakeMT([MT("Stop the vacuum.", "en", translated=False)])
    result = await _adapter(mt, glossary).to_english("Stop the vacuum.")
    assert result == ("Stop the vacuum.", "en")


async def test_to_english_fails_open(glossary):
    mt = FakeMT([LangMTError("mt_unavailable")])
    result = await _adapter(mt, glossary).to_english("Ruf Mama an.")
    assert result == ("Ruf Mama an.", "en")


async def test_from_english_skips_english(glossary):
    mt = FakeMT([])
    assert await _adapter(mt, glossary).from_english("Done.", "en") == "Done."
    assert mt.calls == []


async def test_from_english_translates(glossary):
    mt = FakeMT([MT("Fertig.", "en")])
    assert await _adapter(mt, glossary).from_english("Done.", "de") == "Fertig."
    assert mt.calls[0]["src"] == "en"
    assert mt.calls[0]["tgt"] == "de"


async def test_from_english_fails_open(glossary):
    mt = FakeMT([LangMTError("mt_timeout")])
    assert await _adapter(mt, glossary).from_english("Done.", "de") == "Done."


async def test_noop_adapter_language_helpers():
    noop = NoopLanguageAdapter()
    assert await noop.to_english("Ruf") == ("Ruf", "en")
    assert await noop.from_english("Done.", "de") == "Done."


async def test_thread_priors_are_bounded(glossary, monkeypatch):
    monkeypatch.setattr("app.i18n.adapter._MAX_PRIORS", 3)
    responses = []
    for _ in range(6):
        responses.append(MT("hello", src="de"))
    client = FakeMT(responses)
    adapter = _adapter(client, glossary)

    for i in range(4):
        await adapter.inbound("hallo wie gehts", thread_id=f"t{i}")
    await adapter.inbound("hallo wie gehts", thread_id="t0")
    await adapter.inbound("hallo wie gehts", thread_id="t3")

    assert client.calls[4]["prior"] is None
    assert client.calls[5]["prior"] == "de"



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


async def test_confident_local_german_translates_with_an_explicit_source(glossary):
    client = FakeMT([MT("turn off the light in the [E1]", src="de")])
    adapter = _local_adapter(client, glossary, ("de", 1.0))

    inbound = await adapter.inbound("schalte das Licht des Wohnzimmers aus", thread_id="t")

    assert client.calls[0]["src"] == "de"
    assert inbound.english_text == "turn off the light in the living room"
    assert inbound.language == "de"
    assert inbound.source == "local"


async def test_local_detection_updates_the_thread_prior(glossary):
    client = FakeMT([MT("the light", src="de"), MT("?", src="fr", confidence=0.2),
                     MT("the light", src="de")])
    adapter = _local_adapter(client, glossary, ("de", 1.0))
    await adapter.inbound("schalte bitte das Licht aus", thread_id="t")

    adapter._detector.detection = None
    await adapter.inbound("Licht", thread_id="t")

    assert client.calls[1]["prior"] == "de"
    assert client.calls[2]["src"] == "de"


async def test_unsure_local_detection_goes_to_lang_mt(glossary):
    client = FakeMT([MT("hello how are you", src="fr")])
    adapter = _local_adapter(client, glossary, ("en", 0.6))

    inbound = await adapter.inbound("bonjour comment ça va", thread_id="t")

    assert client.calls[0]["src"] == "auto"
    assert inbound.language == "fr"
    assert inbound.source == "detector"


async def test_placeholders_are_not_words_for_the_local_detector(glossary):
    client = FakeMT([MT("?", src="en", confidence=0.2), MT("living room", src="de")])
    detector = FakeDetector(("en", 1.0))
    adapter = _adapter(client, glossary, detector=detector,
                       person_languages={"person.alice": "de"})

    inbound = await adapter.inbound("Living Room", thread_id="t",
                                    person_entity_id="person.alice")

    assert detector.calls == []
    assert client.calls[0]["prior"] == "de"
    assert inbound.language == "de"


async def test_placeholders_are_stripped_before_detection(glossary):
    detector = FakeDetector(("en", 1.0))
    adapter = _adapter(FakeMT([]), glossary, detector=detector)

    await adapter.inbound("turn on the Living Room please", thread_id="t")

    assert "[E" not in detector.calls[0]


async def test_the_thread_prior_beats_the_person_prior(glossary):
    client = FakeMT([MT("?", src="fr", confidence=0.2)])
    adapter = _local_adapter(
        client, glossary, ("fr", 0.3), person_languages={"person.alice": "de"})
    adapter._remember_prior("t", "en")

    inbound = await adapter.inbound("and kitchen?", thread_id="t",
                                    person_entity_id="person.alice")

    assert client.calls[0]["prior"] == "en"
    assert inbound.language == "en"
    assert inbound.source == "thread_prior"


async def test_a_new_thread_uses_the_person_prior(glossary):
    client = FakeMT([MT("?", src="fr", confidence=0.2), MT("the light please", src="de")])
    adapter = _local_adapter(
        client, glossary, ("fr", 0.3), person_languages={"person.alice": "de"})

    inbound = await adapter.inbound("svet pozhaluista vkljuchi", thread_id="t",
                                    person_entity_id="person.alice")

    assert client.calls[0]["src"] == "auto"
    assert client.calls[0]["prior"] == "de"
    assert client.calls[1]["src"] == "de"
    assert inbound.language == "de"
    assert inbound.source == "person_prior"


async def test_short_text_lets_a_confident_lang_mt_override_the_prior(glossary):
    client = FakeMT([MT("ok thanks", src="en", confidence=0.95, translated=False)])
    adapter = _adapter(client, glossary, person_languages={"person.alice": "de"})

    inbound = await adapter.inbound("ok thanks", thread_id="t", person_entity_id="person.alice")

    assert client.calls[0]["prior"] == "de"
    assert inbound.language == "en"
    assert inbound.english_text == "ok thanks"
    assert adapter._priors["t"] == "en"


async def test_local_detection_of_an_unlisted_language_is_ignored(glossary):
    client = FakeMT([MT("turn on the light", src="de")])
    adapter = _local_adapter(client, glossary, ("it", 0.99))

    await adapter.inbound("mach bitte das Licht an", thread_id="t")

    assert client.calls[0]["src"] == "auto"


async def test_a_failing_detector_falls_back_to_lang_mt(glossary):
    class Broken:
        def detect(self, text):
            raise RuntimeError("boom")

    client = FakeMT([MT("turn on the light", src="de")])
    adapter = _adapter(client, glossary, detector=Broken())

    inbound = await adapter.inbound("mach bitte das Licht an", thread_id="t")

    assert client.calls[0]["src"] == "auto"
    assert inbound.source == "detector"


async def test_local_translation_failure_fails_open(glossary):
    client = FakeMT([LangMTError("mt_timeout")])
    adapter = _local_adapter(client, glossary, ("de", 1.0))

    inbound = await adapter.inbound("mach bitte das Licht an", thread_id="t")

    assert inbound.english_text == "mach bitte das Licht an"
    assert inbound.translated is False
    assert inbound.error == "mt_timeout"


async def test_to_english_skips_lang_mt_for_a_confident_english_note(glossary):
    client = FakeMT([])
    adapter = _local_adapter(client, glossary, ("en", 0.95))

    assert await adapter.to_english("Stop the vacuum now.") == ("Stop the vacuum now.", "en")
    assert client.calls == []


async def test_to_english_uses_the_local_language_as_source(glossary):
    client = FakeMT([MT("Call mum tonight.", "de")])
    adapter = _local_adapter(client, glossary, ("de", 1.0))

    assert await adapter.to_english("Ruf heute Abend Mama an.") == ("Call mum tonight.", "de")
    assert client.calls[0]["src"] == "de"
