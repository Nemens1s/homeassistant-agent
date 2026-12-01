"""Glossary: entity protection via placeholders, built from HA registries."""

import pytest

from app.i18n.glossary import Glossary, GlossaryEntry
from app.i18n.glossary_source import build_glossary, guess_language, load_glossary

LANGUAGES = ["en", "ru", "de"]

AREAS = [
    {"area_id": "living_room", "name": "Living room", "aliases": ["Гостиная", "Wohnzimmer"]},
    {"area_id": "room", "name": "Room", "aliases": []},
]

ENTITIES = [
    {"entity_id": "light.concorde", "name": None, "original_name": "Concorde",
     "aliases": ["Konkord"]},
    {"entity_id": "vacuum.robot", "name": None, "original_name": "Vacuum", "aliases": []},
    {"entity_id": "sensor.tv_power", "name": "TV", "aliases": []},
    {"entity_id": "sensor.signal", "name": "Signal strength", "aliases": [],
     "entity_category": "diagnostic"},
    {"entity_id": "light.hidden", "name": "Hidden lamp", "aliases": [], "hidden_by": "user"},
]

STATES = [
    {"entity_id": "light.concorde", "attributes": {"friendly_name": "Concorde"}},
    {"entity_id": "vacuum.robot", "attributes": {"friendly_name": "Vacuum"}},
    {"entity_id": "sensor.unregistered", "attributes": {"friendly_name": "Garden thermometer"}},
    {"entity_id": "sensor.raw", "attributes": {"friendly_name": "sensor.raw"}},
]


@pytest.fixture()
def glossary():
    return build_glossary(AREAS, ENTITIES, STATES, LANGUAGES)


def _ids(glossary):
    protected = glossary.protect(
        "Living room Room Concorde Vacuum TV Signal strength Hidden lamp "
        "Garden thermometer sensor.raw", languages=["en"])
    return set(protected.hits)


def test_empty_glossary_masks_nothing():
    protected = Glossary([]).protect("turn on the lights")
    assert protected.text == "turn on the lights"
    assert protected.hits == []


def test_masks_a_cyrillic_area_alias_and_restores_it_in_russian(glossary):
    protected = glossary.protect("Включи свет в гостиная")
    assert protected.text == "Включи свет в [E1]"
    assert protected.hits == ["living_room"]
    assert glossary.restore("Light on in the [E1]", protected, "en") == "Light on in the Living room"

    reply = glossary.protect("Light on in the Living room", languages=["en"])
    assert glossary.restore(reply.text, reply, "ru") == "Light on in the Гостиная"


def test_restores_english_for_an_entity_with_no_russian_alias(glossary):
    protected = glossary.protect("Started Vacuum", languages=["en"])
    assert glossary.restore(protected.text, protected, "ru") == "Started Vacuum"


def test_untagged_latin_alias_is_masked_in_every_language(glossary):
    protected = glossary.protect("schalte Konkord ein", languages=["de"])
    assert protected.hits == ["light.concorde"]
    protected = glossary.protect("включи Konkord", languages=["ru"])
    assert protected.hits == ["light.concorde"]


def test_skips_short_diagnostic_hidden_and_raw_id_names(glossary):
    ids = _ids(glossary)
    assert "sensor.tv_power" not in ids
    assert "sensor.signal" not in ids
    assert "light.hidden" not in ids
    assert "sensor.raw" not in ids
    assert "sensor.unregistered" in ids


def test_longest_match_wins(glossary):
    protected = glossary.protect("the living room is warm")
    assert protected.hits == ["living_room"]
    assert glossary.restore(protected.text, protected, "en") == "the Living room is warm"


def test_matching_is_case_insensitive(glossary):
    protected = glossary.protect("turn on CONCORDE")
    assert protected.text == "turn on [E1]"


def test_protect_limited_to_one_language_ignores_other_forms(glossary):
    protected = glossary.protect("в гостиная", languages=["en"])
    assert protected.hits == []


def test_restore_uses_the_first_native_form():
    g = Glossary([GlossaryEntry(id="x", en="Concorde",
                                forms={"en": ["Concorde"], "de": ["Konkord", "Konkords"]})])
    protected = g.protect("Turned on Concorde", languages=["en"])
    assert g.restore(protected.text, protected, "de") == "Turned on Konkord"


def test_guess_language_by_script():
    assert guess_language("Гостиная", LANGUAGES) == "ru"
    assert guess_language("Гостиная", ["en", "de"]) is None
    assert guess_language("Elutuba", ["en", "et"]) is None
    assert guess_language("Köök", ["en", "et"]) == "et"
    assert guess_language("Köök", ["en", "de"]) is None


class FakeWS:
    def __init__(self, connected=True, fail=False):
        self.connected = connected
        self.fail = fail

    async def request_cached(self, msg_type, ttl=60.0):
        if self.fail:
            raise RuntimeError("boom")
        if msg_type == "config/area_registry/list":
            return AREAS
        return ENTITIES


class FakeRest:
    async def list_states(self):
        return STATES


async def test_load_glossary_reads_the_registries():
    g = await load_glossary(FakeWS(), FakeRest(), LANGUAGES)
    assert g is not None
    assert g.protect("гостиная").hits == ["living_room"]


async def test_load_glossary_fails_open():
    assert await load_glossary(None, FakeRest(), LANGUAGES) is None
    assert await load_glossary(FakeWS(connected=False), FakeRest(), LANGUAGES) is None
    assert await load_glossary(FakeWS(fail=True), FakeRest(), LANGUAGES) is None


def test_placeholder_format_is_bracketed():
    # NLLB's sentencepiece vocabulary has no ⟦ or ⟧: they tokenize to <unk>
    # and the placeholder cannot survive translation.
    from app.i18n.glossary import PLACEHOLDER_RE, placeholder

    assert placeholder(1) == "[E1]"
    assert PLACEHOLDER_RE.findall("turn on [E1] in [E2]") == ["[E1]", "[E2]"]
