"""Glossary: entity protection via placeholders, built from HA registries."""

import pytest

from app.i18n.glossary import Glossary, GlossaryEntry
from app.i18n.glossary_source import build_glossary, guess_language, load_glossary

LANGUAGES = ["en", "uk", "de"]

AREAS = [
    {"area_id": "living_room", "name": "Living room", "aliases": ["Вітальня", "Wohnzimmer"]},
    {"area_id": "room", "name": "Room", "aliases": []},
    {"area_id": "kitchen", "name": "Кухня", "aliases": []},
]

ENTITIES = [
    {"entity_id": "light.concorde", "name": None, "original_name": "Concorde"},
    {"entity_id": "vacuum.robot", "name": None, "original_name": "Vacuum"},
    {"entity_id": "sun.sun", "name": None, "original_name": "Sun"},
    {"entity_id": "sensor.tv_power", "name": "TV"},
    {"entity_id": "sensor.signal", "name": "Signal strength", "entity_category": "diagnostic"},
    {"entity_id": "light.hidden", "name": "Hidden lamp", "hidden_by": "user"},
    {"entity_id": "sensor.stateless", "name": None, "original_name": "Temperature"},
]

EXTENDED = {
    "light.concorde": {"entity_id": "light.concorde", "aliases": ["Konkord"]},
    "vacuum.robot": {"entity_id": "vacuum.robot", "aliases": []},
    "sensor.tv_power": None,
}

STATES = [
    {"entity_id": "light.concorde", "attributes": {"friendly_name": "Concorde"}},
    {"entity_id": "vacuum.robot", "attributes": {"friendly_name": "Robot vacuum"}},
    {"entity_id": "sun.sun", "attributes": {"friendly_name": "Sun"}},
    {"entity_id": "zone.home", "attributes": {"friendly_name": "Home"}},
    {"entity_id": "sensor.unregistered", "attributes": {"friendly_name": "Garden thermometer"}},
    {"entity_id": "sensor.raw", "attributes": {"friendly_name": "sensor.raw"}},
]


@pytest.fixture()
def glossary():
    aliases = {"light.concorde": ["Konkord"]}
    return build_glossary(AREAS, ENTITIES, STATES, LANGUAGES, entity_aliases=aliases)


def test_empty_glossary_masks_nothing():
    protected = Glossary([]).protect("turn on the lights")
    assert protected.text == "turn on the lights"
    assert protected.hits == []


def test_masks_a_cyrillic_area_alias_and_restores_it_natively(glossary):
    protected = glossary.protect("Увімкни світло у вітальня")
    assert protected.text == "Увімкни світло у [E1]"
    assert protected.hits == ["living_room"]
    assert glossary.restore("Light on in the [E1]", protected, "en") == "Light on in the Living room"

    reply = glossary.protect("Light on in the Living room", languages=["en"])
    assert glossary.restore(reply.text, reply, "uk") == "Light on in the Вітальня"


def test_restores_english_for_an_entity_with_no_native_alias(glossary):
    protected = glossary.protect("Started Robot vacuum", languages=["en"])
    assert glossary.restore(protected.text, protected, "uk") == "Started Robot vacuum"


def test_a_name_with_no_latin_spelling_is_masked_in_english_replies(glossary):
    protected = glossary.protect("The light in the Кухня is on", languages=["en"])
    assert protected.hits == ["kitchen"]
    assert glossary.restore(protected.text, protected, "uk") == "The light in the Кухня is on"


def test_untagged_latin_alias_is_masked_in_every_language(glossary):
    assert glossary.protect("schalte Konkord ein", languages=["de"]).hits == ["light.concorde"]
    assert glossary.protect("увімкни Konkord", languages=["uk"]).hits == ["light.concorde"]


def test_only_whole_words_are_masked(glossary):
    protected = glossary.protect("Concordes and the Concorde.", languages=["en"])
    assert protected.text == "Concordes and the [E1]."
    assert protected.hits == ["light.concorde"]


def test_a_name_inside_an_entity_id_is_not_masked(glossary):
    protected = glossary.protect("check light.concorde and concorde.x", languages=["en"])
    assert protected.text == "check light.concorde and concorde.x"


def test_one_word_entity_names_need_an_alias(glossary):
    protected = glossary.protect("Welcome home, the sun is up", languages=["en"])
    assert protected.hits == []
    assert glossary.protect("Concorde", languages=["en"]).hits == ["light.concorde"]


def test_the_agent_gets_the_ha_name_not_an_alias():
    areas = [{"area_id": "kitchen", "name": "Küche", "aliases": ["Kitchen"]}]
    g = build_glossary(areas, [], [], ["en", "de", "fr"])
    protected = g.protect("in der Küche")
    assert g.restore(protected.text, protected, "en") == "in der Küche"


def test_replies_use_the_shortest_native_form():
    areas = [{"area_id": "kitchen", "name": "Kitchen",
              "aliases": ["Küchenbereich", "Küche", "Küchen"]}]
    g = build_glossary(areas, [], [], ["en", "de", "fr"])
    protected = g.protect("in the Kitchen", languages=["en"])
    assert g.restore(protected.text, protected, "de") == "in the Küche"


def test_uppercase_letters_that_casefold_differently_still_match():
    areas = [{"area_id": "room2", "name": "ikinci oda", "aliases": []}]
    g = build_glossary(areas, [], [], ["en", "de"])
    assert g.protect("İkinci oda").hits == ["room2"]


def test_skips_short_diagnostic_hidden_raw_id_and_suffix_names(glossary):
    protected = glossary.protect(
        "TV Signal strength Hidden lamp sensor.raw Temperature Garden thermometer",
        languages=["en"])
    assert protected.hits == ["sensor.unregistered"]


def test_longest_match_wins(glossary):
    protected = glossary.protect("the living room is warm")
    assert protected.hits == ["living_room"]
    assert glossary.restore(protected.text, protected, "en") == "the Living room is warm"


def test_matching_is_case_insensitive(glossary):
    protected = glossary.protect("turn on CONCORDE")
    assert protected.text == "turn on [E1]"


def test_protect_limited_to_one_language_ignores_other_forms(glossary):
    protected = glossary.protect("у вітальня", languages=["en"])
    assert protected.hits == []


def test_alias_order_does_not_change_the_restored_name():
    first = [{"area_id": "a", "name": "Lounge", "aliases": ["Den", "Bar"]}]
    second = [{"area_id": "a", "name": "Lounge", "aliases": ["Bar", "Den"]}]
    one = build_glossary(first, [], [], ["en", "de"])
    two = build_glossary(second, [], [], ["en", "de"])
    for g in (one, two):
        protected = g.protect("in the den", languages=["en"])
        assert g.restore(protected.text, protected, "en") == "in the Lounge"
        assert g.restore(protected.text, protected, "de") == "in the Lounge"


def test_restore_uses_the_first_native_form():
    g = Glossary([GlossaryEntry(id="x", en="Concorde",
                                forms={"en": ["Concorde"], "de": ["Konkord", "Konkords"]})])
    protected = g.protect("Turned on Concorde", languages=["en"])
    assert g.restore(protected.text, protected, "de") == "Turned on Konkord"


def test_guess_language_needs_exactly_one_configured_candidate():
    assert guess_language("Вітальня", ["en", "uk"]) == "uk"
    assert guess_language("Вітальня", ["en", "de"]) is None
    assert guess_language("Straße", ["en", "de", "fr"]) == "de"
    assert guess_language("Küche", ["en", "de", "fr"]) == "de"
    assert guess_language("Küche", ["en", "de", "tr"]) is None
    assert guess_language("Salon", ["en", "fr"]) is None
    assert guess_language("Garçon", ["en", "de", "fr"]) == "fr"


class FakeWS:
    def __init__(self, connected=True, fail=False):
        self.connected = connected
        self.fail = fail
        self.requests = []

    async def request_cached(self, msg_type, ttl=60.0):
        if self.fail:
            raise RuntimeError("boom")
        if msg_type == "config/area_registry/list":
            return AREAS
        return ENTITIES

    async def request(self, msg_type, **payload):
        self.requests.append((msg_type, payload))
        return {entity_id: EXTENDED.get(entity_id) for entity_id in payload["entity_ids"]}


class FakeRest:
    async def list_states(self):
        return STATES


async def test_load_glossary_fetches_entity_aliases_with_get_entries():
    ws = FakeWS()
    g = await load_glossary(ws, FakeRest(), LANGUAGES)
    assert g.protect("вітальня").hits == ["living_room"]
    assert g.protect("schalte Konkord ein").hits == ["light.concorde"]
    msg_type, payload = ws.requests[0]
    assert msg_type == "config/entity_registry/get_entries"
    assert "sensor.signal" not in payload["entity_ids"]
    assert "light.hidden" not in payload["entity_ids"]


async def test_load_glossary_waits_for_the_websocket():
    assert await load_glossary(None, FakeRest(), LANGUAGES) is None
    assert await load_glossary(FakeWS(connected=False), FakeRest(), LANGUAGES) is None


async def test_load_glossary_lets_read_errors_reach_the_refresh_loop():
    with pytest.raises(RuntimeError):
        await load_glossary(FakeWS(fail=True), FakeRest(), LANGUAGES)


async def test_entity_aliases_are_fetched_in_chunks(monkeypatch):
    import app.i18n.glossary_source as source

    monkeypatch.setattr(source, "_GET_ENTRIES_CHUNK", 2)
    ws = FakeWS()
    await load_glossary(ws, FakeRest(), LANGUAGES)
    sizes = [len(payload["entity_ids"]) for _, payload in ws.requests]
    assert max(sizes) <= 2
    assert sum(sizes) == 5


def test_malformed_registry_rows_are_skipped():
    g = build_glossary(["x", {"area_id": "hall", "name": "Hall", "aliases": [None, 3]}],
                       ["y"], ["z"], ["en"])
    assert g.protect("the hall").hits == ["hall"]


def test_placeholder_format_is_bracketed():
    from app.i18n.glossary import PLACEHOLDER_RE, placeholder

    assert placeholder(1) == "[E1]"
    assert PLACEHOLDER_RE.findall("turn on [E1] in [E2]") == ["[E1]", "[E2]"]


async def test_load_glossary_can_be_limited_to_a_few_entities():
    ws = FakeWS()
    g = await load_glossary(ws, FakeRest(), LANGUAGES, entity_ids={"light.concorde"})
    assert g.protect("вітальня").hits == ["living_room"]
    assert g.protect("schalte Konkord ein").hits == ["light.concorde"]
    asked = []
    for _, payload in ws.requests:
        asked.extend(payload["entity_ids"])
    assert asked == ["light.concorde"]


def test_mask_commands_numbers_after_glossary_names():
    from app.i18n.glossary import mask_commands

    g = Glossary([GlossaryEntry(id="hall", en="hall", forms={"en": ["hall"]})])
    protected = mask_commands(g.protect("In the hall, try /actions or /run <name>."))
    assert protected.text == "In the [E1], try [E2] or [E3] <name>."
    assert protected.hits == ["hall"]
    assert g.restore("Im [E1]: [E2], [E3] <Name>.", protected, "de") == "Im hall: /actions, /run <Name>."


def test_mask_commands_leaves_paths_urls_and_fractions_alone():
    from app.i18n.glossary import Protected, mask_commands

    text = "See http://ha.home/config, 1/2 cup, on/off and docs/help."
    assert mask_commands(Protected(text=text)).text == text


def test_mask_commands_masks_a_repeated_command_once():
    from app.i18n.glossary import Protected, mask_commands

    protected = mask_commands(Protected(text="/help, then /help again"))
    assert protected.text == "[E1], then [E1] again"
