"""The HassIL tier: mapping rules and the matcher, over the real
home-assistant-intents templates and a fake home (no HA, no model)."""

import pytest

from app.i18n.glossary_source import build_glossary
from app.intents.mapping import MappingRule, parse_intent_clauses, resolve, strip_intent_clauses
from app.intents.matcher import HassilMatcher, english_rewording

LANGUAGES = ["en", "de", "fr", "ru"]

AREAS = [
    {"area_id": "bedroom", "name": "Bedroom",
     "aliases": ["Спальня", "спальне", "Schlafzimmer", "chambre"]},
    {"area_id": "living_room", "name": "Living Room",
     "aliases": ["Гостиная", "гостиной", "Wohnzimmer", "salon"]},
]
ENTITIES = [
    {"entity_id": "vacuum.robot_vacuum"},
    {"entity_id": "switch.dishwasher_power"},
]
STATES = [
    {"entity_id": "vacuum.robot_vacuum", "attributes": {"friendly_name": "Robot Vacuum"}},
    {"entity_id": "switch.dishwasher_power", "attributes": {"friendly_name": "Dishwasher Power"}},
]
ALIASES = {"vacuum.robot_vacuum": ["Roborock"]}

# The ai_* descriptions, as HA returns them (a folded `>-` block is one line).
DESCRIPTIONS = {
    "script.ai_action_lights_on": "Turns on a room's lights. "
                                  "INTENT: HassTurnOn domain=light room={area} NEEDLE: lights on",
    "script.ai_action_lights_off": "INTENT: HassTurnOff domain=light room={area}",
    "script.ai_action_set_brightness":
        "INTENT: HassLightSet room={area} percentage={brightness} NEEDLE: dim a room",
    "script.ai_action_send_vacuum":
        "Sends the vacuum. INTENT: HassVacuumStart name=vacuum.robot_vacuum room=all",
    "script.ai_action_stop_vacuum": "INTENT: HassVacuumReturnToBase name=vacuum.robot_vacuum",
}
RULES = []
for _action, _description in DESCRIPTIONS.items():
    RULES.extend(parse_intent_clauses(_description, _action))

MENU = {
    "script.ai_action_lights_on": "Lights On",
    "script.ai_action_lights_off": "Lights Off",
    "script.ai_action_set_brightness": "Set Room Brightness",
    "script.ai_action_send_vacuum": "Send Vacuum To Room",
    "script.ai_action_stop_vacuum": "Stop Vacuum",
}


@pytest.fixture(scope="module")
def matcher():
    matcher = HassilMatcher(LANGUAGES)
    matcher.set_menu(RULES, MENU)
    matcher.set_glossary(build_glossary(AREAS, ENTITIES, STATES, LANGUAGES,
                                        entity_aliases=ALIASES))
    return matcher


@pytest.mark.parametrize("text,language,entity_id,params", [
    ("turn on the bedroom lights", "en", "script.ai_action_lights_on", {"room": "bedroom"}),
    ("включи свет в спальне", "ru", "script.ai_action_lights_on", {"room": "bedroom"}),
    ("schalte das Licht im Wohnzimmer aus", "de", "script.ai_action_lights_off",
     {"room": "living_room"}),
    ("allume la lumière dans la chambre", "fr", "script.ai_action_lights_on", {"room": "bedroom"}),
    ("set the brightness in the bedroom to 40%", "en", "script.ai_action_set_brightness",
     {"room": "bedroom", "percentage": 40}),
    ("start roborock", "en", "script.ai_action_send_vacuum", {"room": "all"}),
    ("return roborock to base", "en", "script.ai_action_stop_vacuum", {}),
])
def test_a_template_sentence_resolves_to_its_action(matcher, text, language, entity_id, params):
    hit = matcher.match(text)
    assert hit is not None
    assert (hit.language, hit.entity_id, hit.params) == (language, entity_id, params)
    assert hit.name == MENU[entity_id]


@pytest.mark.parametrize("text", [
    # An entity with no rule naming it is not on the name list.
    "turn on the dishwasher power",
    # Deferral: no template has a "when …" clause.
    "turn on the lights in the bedroom when I get home",
    "turn on the bedroom lights in ten minutes",
    # Not a command at all.
    "what's the weather like",
    "",
])
def test_anything_else_falls_through(matcher, text):
    assert matcher.match(text) is None


def test_the_request_area_fills_a_sentence_without_a_room(matcher):
    assert matcher.match("turn off the lights") is None
    hit = matcher.match("turn off the lights", area_id="bedroom", area_name="Bedroom")
    assert hit is not None
    assert (hit.entity_id, hit.params) == ("script.ai_action_lights_off", {"room": "bedroom"})


def test_a_slightly_misheard_name_is_corrected(matcher):
    hit = matcher.match("start roborok")
    assert hit is not None
    assert hit.entity_id == "script.ai_action_send_vacuum"


def test_a_name_far_from_any_known_one_is_not_corrected(matcher):
    assert matcher.match("start the blender") is None


def test_a_rule_whose_action_may_not_fire_is_ignored():
    matcher = HassilMatcher(["en"])
    menu = dict(MENU)
    del menu["script.ai_action_lights_on"]
    matcher.set_menu(RULES, menu)
    matcher.set_glossary(build_glossary(AREAS, ENTITIES, STATES, ["en"]))
    assert matcher.match("turn on the bedroom lights") is None
    assert matcher.match("turn off the bedroom lights") is not None


def test_a_language_without_templates_is_skipped():
    matcher = HassilMatcher(["en", "xx"])
    assert matcher.languages == ["en"]


def test_the_intents_loaded_per_language_are_logged_when_they_change(caplog):
    matcher = HassilMatcher(["en", "ru"])
    with caplog.at_level("INFO", logger="agent.intents"):
        matcher.set_menu(RULES, MENU)
        matcher.set_menu(RULES, MENU)
    assert caplog.text.count("hassil: loaded intents") == 1
    assert "en=['HassLightSet'" in caplog.text
    assert "ru=[" in caplog.text


def test_no_rules_means_no_match():
    matcher = HassilMatcher(["en"])
    matcher.set_menu([], MENU)
    matcher.set_glossary(build_glossary(AREAS, ENTITIES, STATES, ["en"]))
    assert matcher.match("turn on the bedroom lights") is None


def test_a_native_match_is_stored_as_a_plain_english_sentence(matcher):
    hit = matcher.match("включи свет в спальне")
    assert hit.english == "turn on the lights in the Bedroom"


def test_an_english_match_keeps_the_users_words(matcher):
    hit = matcher.match("turn on the bedroom lights")
    assert hit.english == "turn on the bedroom lights"


def test_english_rewording_of_brightness_and_named_targets():
    names = {"bedroom": "Bedroom", "vacuum.robot_vacuum": "Robot Vacuum"}
    assert english_rewording("HassLightSet", {"area": "bedroom", "domain": "light", "brightness": 40.0}, names) \
        == "set the lights in the Bedroom to 40%"
    assert english_rewording("HassVacuumStart", {"name": "vacuum.robot_vacuum"}, names) \
        == "start the Robot Vacuum"
    assert english_rewording("HassSetPosition", {"name": "vacuum.robot_vacuum"}, names) \
        == "set position the Robot Vacuum"


def test_nothing_fires_before_the_menu_is_read():
    matcher = HassilMatcher(["en"])
    matcher.set_glossary(build_glossary(AREAS, ENTITIES, STATES, ["en"]))
    assert matcher.match("turn off the lights", area_id="bedroom", area_name="Bedroom") is None


def test_a_one_word_name_the_glossary_skips_still_matches():
    states = [{"entity_id": "vacuum.robot_vacuum", "attributes": {"friendly_name": "Roborock"}}]
    matcher = HassilMatcher(["en"])
    matcher.set_menu(RULES, MENU)
    # No alias: the glossary leaves a one-word name out.
    glossary = build_glossary(AREAS, ENTITIES, states, ["en"])
    matcher.set_glossary(glossary, {"vacuum.robot_vacuum": "Roborock"})
    hit = matcher.match("start roborock")
    assert hit is not None
    assert hit.entity_id == "script.ai_action_send_vacuum"


def test_a_named_entity_with_no_name_is_reported(caplog):
    matcher = HassilMatcher(["en"])
    matcher.set_menu(RULES, MENU)
    with caplog.at_level("WARNING", logger="agent.intents"):
        matcher.set_glossary(build_glossary(AREAS, [], [], ["en"]), {})
    assert "no name in HA for vacuum.robot_vacuum" in caplog.text


# ---------- mapping ----------

def test_intent_clauses_are_read_from_a_folded_description():
    rules = parse_intent_clauses(
        "Lights. INTENT: HassTurnOn domain=light room={area} NEEDLE: lights on "
        "INTENT: HassTurnOff name=Light.Desk", "script.ai_action_x")
    assert rules == [
        MappingRule("HassTurnOn", "script.ai_action_x", domain="light", params={"room": "{area}"}),
        MappingRule("HassTurnOff", "script.ai_action_x", name="light.desk"),
    ]


def test_a_clause_without_an_intent_name_becomes_a_reported_problem(caplog):
    with caplog.at_level("WARNING", logger="agent.intents"):
        rules = parse_intent_clauses("INTENT: turn on lights", "script.ai_action_x")
    # Parsing never logs (the menu is re-read every minute)...
    assert caplog.text == ""
    # ...the refresh reports the problem rule, which matches nothing.
    assert len(rules) == 1
    assert rules[0].intent == ""
    assert "without a Hass" in rules[0].problem


def test_intent_clauses_never_reach_needle():
    from app.needle.menu import needle_description

    text = "Turns on lights. INTENT: HassTurnOn domain=light room={area} NEEDLE: lights on"
    assert needle_description(text) == "lights on"
    assert strip_intent_clauses("Stop. INTENT: HassVacuumReturnToBase") == "Stop."


def test_resolve_needs_every_placeholder_filled():
    rules = [MappingRule("HassTurnOn", "script.ai_action_lights_on", params={"room": "{area}"})]
    assert resolve(rules, "HassTurnOn", {"domain": "light"}) is None
    found = resolve(rules, "HassTurnOn", {"area": "kitchen"})
    assert found.params == {"room": "kitchen"}


def test_resolve_refuses_two_applicable_rules():
    rules = [
        MappingRule("HassTurnOn", "script.ai_action_a"),
        MappingRule("HassTurnOn", "script.ai_action_b"),
    ]
    assert resolve(rules, "HassTurnOn", {}) is None


# ---------- second review round ----------

def test_names_are_literal_text_not_templates():
    areas = AREAS + [{"area_id": "office", "name": "Office (desk", "aliases": []},
                     {"area_id": "den", "name": "Den [x]", "aliases": []}]
    matcher = HassilMatcher(["en"])
    matcher.set_menu(RULES, MENU)
    # An unbalanced bracket must not break the refresh.
    matcher.set_glossary(build_glossary(areas, ENTITIES, STATES, ["en"]))
    assert matcher.match("turn on the bedroom lights") is not None
    # "[x]" is not an optional word.
    assert matcher.match("turn on the den lights") is None


def test_two_applicable_rules_fall_through_even_if_one_is_turned_off():
    rules = RULES + parse_intent_clauses("INTENT: HassTurnOn room={area}", "automation.ai_all_on")
    matcher = HassilMatcher(["en"])
    # automation.ai_all_on is turned off, so it may not fire.
    matcher.set_menu(rules, MENU)
    matcher.set_glossary(build_glossary(AREAS, ENTITIES, STATES, ["en"]))
    assert matcher.match("turn on the bedroom lights") is None


def test_the_missing_name_warning_is_logged_once(caplog):
    matcher = HassilMatcher(["en"])
    matcher.set_menu(RULES, MENU)
    with caplog.at_level("WARNING", logger="agent.intents"):
        matcher.set_glossary(build_glossary(AREAS, [], [], ["en"]), {})
        matcher.set_glossary(build_glossary(AREAS, [], [], ["en"]), {})
    assert caplog.text.count("no name in HA") == 1


def _settings(**kwargs):
    from app.config import Settings

    return Settings(_env_file=None, allow_actions=True, hassil_enabled=True,
                    languages=["en", "ru"], **kwargs)


def test_only_english_is_matched_when_the_language_layer_is_off():
    from app.intents import build_hassil_matcher

    assert build_hassil_matcher(_settings()).languages == ["en"]
    on = build_hassil_matcher(_settings(language_layer_enabled=True))
    assert on.languages == ["en", "ru"]


# ---------- reading the rules from HA ----------

class FakeMenuProvider:
    def __init__(self, items):
        self.items = items

    async def get(self, states=None):
        from app.needle.menu import Menu

        return Menu(items=tuple(self.items), signature="x")


async def test_refresh_reads_rules_from_the_ai_descriptions():
    from app.intents import refresh_actions
    from app.needle.menu import MenuItem

    items = []
    for action, description in DESCRIPTIONS.items():
        rules = parse_intent_clauses(description, action)
        fields = {}
        for rule in rules:
            for key in rule.params:
                fields[key] = {"type": "string"}
        items.append(MenuItem(entity_id=action, name="AI Action: " + MENU[action],
                              parameters={"type": "object", "properties": fields},
                              intents=tuple(rules)))
    # Turned off in HA: on the shared menu, marked disabled.
    items.append(MenuItem(entity_id="automation.ai_all_off", name="All Off", enabled=False,
                          intents=tuple(parse_intent_clauses(
                              "INTENT: HassTurnOff room={area}", "automation.ai_all_off"))))
    states = []
    matcher = HassilMatcher(["en"])
    await refresh_actions(matcher, FakeMenuProvider(items), states)
    matcher.set_glossary(build_glossary(AREAS, ENTITIES, STATES, ["en"]))

    hit = matcher.match("turn on the bedroom lights")
    assert (hit.entity_id, hit.name) == ("script.ai_action_lights_on", "Lights On")
    # The turned-off automation's rule still counts: "turn off" is ambiguous.
    assert matcher.match("turn off the bedroom lights") is None


# ---------- third review round ----------

def _home(areas=AREAS, aliases=ALIASES, entities=ENTITIES, states=STATES, rules=RULES):
    matcher = HassilMatcher(["en"])
    matcher.set_menu(rules, MENU)
    matcher.set_glossary(build_glossary(areas, entities, states, ["en"], entity_aliases=aliases))
    return matcher


def test_an_ordinary_word_is_never_corrected_into_a_room():
    matcher = _home(areas=AREAS + [{"area_id": "hall", "name": "Hall", "aliases": []}])
    # "all" is close to "Hall", but it is a word of the sentence, not a name.
    assert matcher.match("turn off all lights") is None


def test_a_misheard_room_is_corrected():
    hit = _home().match("turn off the bedrom lights")
    assert hit is not None
    assert hit.params == {"room": "bedroom"}


def test_two_entities_sharing_a_name_fall_through():
    entities = ENTITIES + [{"entity_id": "vacuum.other_vacuum"}]
    states = STATES + [{"entity_id": "vacuum.other_vacuum",
                        "attributes": {"friendly_name": "Other Vacuum"}}]
    aliases = {"vacuum.robot_vacuum": ["Roborock"], "vacuum.other_vacuum": ["Roborock"]}
    rules = RULES + parse_intent_clauses(
        "INTENT: HassVacuumStart name=vacuum.other_vacuum room=kitchen",
        "script.ai_action_send_vacuum")
    matcher = _home(aliases=aliases, entities=entities, states=states, rules=rules)
    assert matcher.match("start roborock") is None
    assert matcher.match("start other vacuum") is not None


def test_punctuation_after_a_value_is_not_part_of_it():
    rules = parse_intent_clauses(
        "Lights. INTENT: HassTurnOn domain=light, room={area}. Turns on.", "script.ai_action_x")
    assert rules[0].domain == "light"
    assert rules[0].params == {"room": "{area}"}
    assert rules[0].problem == ""


def test_a_malformed_value_never_fires():
    rules = parse_intent_clauses("INTENT: HassTurnOn domain=light room={area",
                                 "script.ai_action_lights_on")
    assert "malformed" in rules[0].problem
    assert _home(rules=rules).match("turn on the bedroom lights") is None


async def test_a_rule_with_fields_the_action_does_not_take_never_fires(caplog):
    from app.intents import refresh_actions
    from app.needle.menu import MenuItem

    items = [
        # A script field that does not exist ("rooom").
        MenuItem(entity_id="script.ai_action_lights_on", name="Lights On",
                 parameters={"type": "object", "properties": {"room": {}}, "required": ["room"]},
                 intents=tuple(parse_intent_clauses(
                     "INTENT: HassTurnOn domain=light rooom={area}",
                     "script.ai_action_lights_on"))),
        # Automations take no fields at all.
        MenuItem(entity_id="automation.ai_lights_off", name="Lights Off",
                 intents=tuple(parse_intent_clauses(
                     "INTENT: HassTurnOff domain=light room={area}",
                     "automation.ai_lights_off"))),
    ]
    matcher = HassilMatcher(["en"])
    with caplog.at_level("WARNING", logger="agent.intents"):
        await refresh_actions(matcher, FakeMenuProvider(items), [])
        await refresh_actions(matcher, FakeMenuProvider(items), [])
    matcher.set_glossary(build_glossary(AREAS, ENTITIES, STATES, ["en"]))
    assert matcher.match("turn on the bedroom lights") is None
    assert matcher.match("turn off the bedroom lights") is None
    assert caplog.text.count("will not fire") == 1
    assert "unknown field(s) rooom" in caplog.text
    assert "automation.ai_lights_off HassTurnOff: unknown field(s) room" in caplog.text


# ---------- fourth review round ----------

FAN_RULES = parse_intent_clauses("INTENT: HassTurnOn name=fan.bedroom_fan", "automation.ai_fan")
FAN_MENU = {"automation.ai_fan": "Fan"}


def _fan_home(entity_areas):
    entities = [{"entity_id": "fan.bedroom_fan"}]
    states = [{"entity_id": "fan.bedroom_fan", "attributes": {"friendly_name": "Bedroom Fan"}}]
    areas = AREAS + [{"area_id": "kitchen", "name": "Kitchen", "aliases": []}]
    matcher = HassilMatcher(["en"])
    matcher.set_menu(FAN_RULES, FAN_MENU)
    matcher.set_glossary(build_glossary(areas, entities, states, ["en"]),
                         entity_areas=entity_areas)
    return matcher


def test_a_named_device_in_another_room_falls_through():
    matcher = _fan_home({"fan.bedroom_fan": "bedroom"})
    assert matcher.match("turn on the bedroom fan in the kitchen") is None
    assert matcher.match("turn on the bedroom fan") is not None


def test_a_named_device_in_the_room_said_matches():
    matcher = _fan_home({"fan.bedroom_fan": "kitchen"})
    assert matcher.match("turn on the bedroom fan in the kitchen") is not None


def test_a_rule_without_area_does_not_swallow_a_room():
    rules = parse_intent_clauses("INTENT: HassTurnOn domain=light", "script.ai_action_all_lights")
    matcher = HassilMatcher(["en"])
    matcher.set_menu(rules, {"script.ai_action_all_lights": "All Lights"})
    matcher.set_glossary(build_glossary(AREAS, ENTITIES, STATES, ["en"]))
    # "the kitchen lights" is not every light in the home.
    assert matcher.match("turn on the bedroom lights") is None


def test_the_correction_handles_extra_spaces():
    hit = _home().match("turn off the  bedrom   lights")
    assert hit is not None
    assert hit.params == {"room": "bedroom"}


def test_a_refresh_replaces_the_whole_state_at_once():
    matcher = _home()
    before = matcher._snapshot
    matcher.set_glossary(build_glossary(AREAS, ENTITIES, STATES, ["en"]))
    after = matcher._snapshot
    assert after is not before
    # The old snapshot a match in flight holds is untouched.
    assert before.languages["en"].slot_lists is not after.languages["en"].slot_lists
