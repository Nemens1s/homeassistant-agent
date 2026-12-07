"""The HassIL tier: mapping rules and the matcher, over the real
home-assistant-intents templates and a fake home (no HA, no model)."""

import pytest

from app.i18n.glossary_source import build_glossary
from app.intents import menu_actions
from app.intents.mapping import MappingRule, parse_mapping, resolve
from app.intents.matcher import HassilMatcher, english_rewording

LANGUAGES = ["en", "ru", "et"]

AREAS = [
    {"area_id": "bedroom", "name": "Bedroom",
     "aliases": ["Спальня", "спальне", "Magamistuba", "magamistoas"]},
    {"area_id": "living_room", "name": "Living Room",
     "aliases": ["Гостиная", "гостиной", "Elutuba", "elutoas"]},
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

RULES = parse_mapping([
    {"intent": "HassTurnOn", "domain": "light", "action": "script.ai_action_lights_on",
     "params": {"room": "{area}"}},
    {"intent": "HassTurnOff", "domain": "light", "action": "script.ai_action_lights_off",
     "params": {"room": "{area}"}},
    {"intent": "HassLightSet", "action": "script.ai_action_set_brightness",
     "params": {"room": "{area}", "percentage": "{brightness}"}},
    {"intent": "HassVacuumStart", "name": "vacuum.robot_vacuum",
     "action": "script.ai_action_send_vacuum", "params": {"room": "all"}},
    {"intent": "HassVacuumReturnToBase", "name": "vacuum.robot_vacuum",
     "action": "script.ai_action_stop_vacuum"},
])

MENU = {
    "script.ai_action_lights_on": "Lights On",
    "script.ai_action_lights_off": "Lights Off",
    "script.ai_action_set_brightness": "Set Room Brightness",
    "script.ai_action_send_vacuum": "Send Vacuum To Room",
    "script.ai_action_stop_vacuum": "Stop Vacuum",
}


@pytest.fixture(scope="module")
def matcher():
    matcher = HassilMatcher(LANGUAGES, RULES)
    matcher.set_actions(MENU)
    matcher.set_glossary(build_glossary(AREAS, ENTITIES, STATES, LANGUAGES,
                                        entity_aliases=ALIASES))
    return matcher


@pytest.mark.parametrize("text,language,entity_id,params", [
    ("turn on the bedroom lights", "en", "script.ai_action_lights_on", {"room": "bedroom"}),
    ("включи свет в спальне", "ru", "script.ai_action_lights_on", {"room": "bedroom"}),
    ("lülita elutoas tuled välja", "et", "script.ai_action_lights_off", {"room": "living_room"}),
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


def test_rules_whose_action_is_not_on_the_menu_are_ignored(caplog):
    matcher = HassilMatcher(["en"], RULES)
    menu = dict(MENU)
    del menu["script.ai_action_lights_on"]
    with caplog.at_level("WARNING", logger="agent.intents"):
        matcher.set_actions(menu)
    matcher.set_glossary(build_glossary(AREAS, ENTITIES, STATES, ["en"]))
    assert "script.ai_action_lights_on" in caplog.text
    assert matcher.match("turn on the bedroom lights") is None
    assert matcher.match("turn off the bedroom lights") is not None


def test_a_language_without_templates_is_skipped():
    matcher = HassilMatcher(["en", "xx"], RULES)
    assert matcher.languages == ["en"]


def test_startup_logs_the_intents_loaded_per_language(caplog):
    with caplog.at_level("INFO", logger="agent.intents"):
        HassilMatcher(["en", "ru"], RULES)
    assert "en=['HassLightSet'" in caplog.text
    assert "ru=[" in caplog.text


def test_no_rules_means_no_match():
    matcher = HassilMatcher(["en"], [])
    matcher.set_actions(MENU)
    matcher.set_glossary(build_glossary(AREAS, ENTITIES, STATES, ["en"]))
    assert matcher.match("turn on the bedroom lights") is None


def test_a_native_match_is_stored_as_a_plain_english_sentence(matcher):
    hit = matcher.match("включи свет в спальне")
    assert hit.english_text() == "turn on the lights in the Bedroom"


def test_an_english_match_keeps_the_users_words(matcher):
    hit = matcher.match("turn on the bedroom lights")
    assert hit.english_text() == "turn on the bedroom lights"


def test_english_rewording_of_brightness_and_named_targets():
    names = {"bedroom": "Bedroom", "vacuum.robot_vacuum": "Robot Vacuum"}
    assert english_rewording("HassLightSet", {"area": "bedroom", "domain": "light", "brightness": 40.0}, names) \
        == "set the lights in the Bedroom to 40%"
    assert english_rewording("HassVacuumStart", {"name": "vacuum.robot_vacuum"}, names) \
        == "start the Robot Vacuum"
    assert english_rewording("HassSetPosition", {"name": "vacuum.robot_vacuum"}, names) \
        == "set position the Robot Vacuum"


def test_nothing_fires_before_the_menu_is_checked():
    matcher = HassilMatcher(["en"], RULES)
    matcher.set_glossary(build_glossary(AREAS, ENTITIES, STATES, ["en"]))
    assert matcher.match("turn off the lights", area_id="bedroom", area_name="Bedroom") is None


def test_a_one_word_name_the_glossary_skips_still_matches():
    states = [{"entity_id": "vacuum.robot_vacuum", "attributes": {"friendly_name": "Roborock"}}]
    matcher = HassilMatcher(["en"], RULES)
    matcher.set_actions(MENU)
    # No alias: the glossary leaves a one-word name out.
    glossary = build_glossary(AREAS, ENTITIES, states, ["en"])
    matcher.set_glossary(glossary, {"vacuum.robot_vacuum": "Roborock"})
    hit = matcher.match("start roborock")
    assert hit is not None
    assert hit.entity_id == "script.ai_action_send_vacuum"


def test_a_named_entity_with_no_name_is_reported(caplog):
    matcher = HassilMatcher(["en"], RULES)
    with caplog.at_level("WARNING", logger="agent.intents"):
        matcher.set_glossary(build_glossary(AREAS, [], [], ["en"]), {})
    assert "no name in HA for vacuum.robot_vacuum" in caplog.text


# ---------- mapping ----------

def test_a_rule_needs_an_ai_action():
    rules = parse_mapping([
        {"intent": "HassTurnOn", "action": "light.turn_on"},
        {"intent": "HassTurnOn"},
        "nonsense",
        {"intent": "HassTurnOn", "action": "Script.AI_Action_Lights_On"},
    ])
    assert [rule.action for rule in rules] == ["script.ai_action_lights_on"]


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


def test_menu_actions_lists_what_trigger_action_may_run():
    states = [
        {"entity_id": "script.ai_action_lights_on", "attributes": {"friendly_name": "AI Action: Lights On"}},
        {"entity_id": "script.ai_lights_dim", "state": "off", "attributes": {"friendly_name": "Dim"}},
        {"entity_id": "automation.ai_night", "state": "on", "attributes": {"friendly_name": "Night"}},
        # Turned off in HA: the action matcher's menu leaves it out too.
        {"entity_id": "automation.ai_morning", "state": "off", "attributes": {}},
        {"entity_id": "script.ai_action_notify", "attributes": {}},
        {"entity_id": "light.kitchen", "attributes": {}},
    ]
    assert menu_actions(states, exclude="script.ai_action_notify") == {
        "script.ai_action_lights_on": "Lights On",
        "script.ai_lights_dim": "Dim",
        "automation.ai_night": "Night",
    }


# ---------- second review round ----------

def test_names_are_literal_text_not_templates():
    areas = AREAS + [{"area_id": "office", "name": "Office (desk", "aliases": []},
                     {"area_id": "den", "name": "Den [x]", "aliases": []}]
    matcher = HassilMatcher(["en"], RULES)
    matcher.set_actions(MENU)
    # An unbalanced bracket must not break the refresh.
    matcher.set_glossary(build_glossary(areas, ENTITIES, STATES, ["en"]))
    assert matcher.match("turn on the bedroom lights") is not None
    # "[x]" is not an optional word.
    assert matcher.match("turn on the den lights") is None


def test_two_applicable_rules_fall_through_even_if_one_is_off_the_menu():
    rules = RULES + parse_mapping([
        {"intent": "HassTurnOn", "action": "automation.ai_all_on", "params": {"room": "{area}"}},
    ])
    matcher = HassilMatcher(["en"], rules)
    # automation.ai_all_on is turned off, so it is not on the menu.
    matcher.set_actions(MENU)
    matcher.set_glossary(build_glossary(AREAS, ENTITIES, STATES, ["en"]))
    assert matcher.match("turn on the bedroom lights") is None


def test_a_rule_with_a_list_name_or_domain_is_skipped():
    rules = parse_mapping([
        {"intent": "HassVacuumStart", "name": ["vacuum.a", "vacuum.b"],
         "action": "script.ai_action_send_vacuum"},
        {"intent": "HassTurnOn", "domain": ["light", "switch"], "action": "script.ai_action_lights_on"},
    ])
    assert rules == []


def test_the_missing_name_warning_is_logged_once(caplog):
    matcher = HassilMatcher(["en"], RULES)
    with caplog.at_level("WARNING", logger="agent.intents"):
        matcher.set_glossary(build_glossary(AREAS, [], [], ["en"]), {})
        matcher.set_glossary(build_glossary(AREAS, [], [], ["en"]), {})
    assert caplog.text.count("no name in HA") == 1


def _settings(tmp_path, **kwargs):
    from app.config import Settings

    mapping = tmp_path / "hassil.yaml"
    mapping.write_text("- intent: HassTurnOn\n  action: script.ai_action_lights_on\n")
    kwargs.setdefault("hassil_mapping_path", str(mapping))
    return Settings(_env_file=None, allow_actions=True, hassil_enabled=True,
                    languages=["en", "ru"], **kwargs)


def test_only_english_is_matched_when_the_language_layer_is_off(tmp_path):
    from app.intents import build_hassil_matcher

    assert build_hassil_matcher(_settings(tmp_path)).languages == ["en"]
    on = build_hassil_matcher(_settings(tmp_path, language_layer_enabled=True))
    assert on.languages == ["en", "ru"]


def test_no_matcher_without_rules(tmp_path):
    from app.intents import build_hassil_matcher

    empty = tmp_path / "empty.yaml"
    empty.write_text("")
    assert build_hassil_matcher(_settings(tmp_path, hassil_mapping_path=str(empty))) is None
    assert build_hassil_matcher(
        _settings(tmp_path, hassil_mapping_path=str(tmp_path / "missing.yaml"))) is None
