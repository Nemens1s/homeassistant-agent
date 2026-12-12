import pytest

from app.config import Settings
from app.needle.menu import Menu, MenuItem
from app.tools.context import ToolContext
from app.tools.helpers.confirmations import (
    build_confirmation,
    confirm_action,
    confirmation_of,
    humanise_value,
)

AREAS = {"living_room": "Living Room", "bedroom": "Bedroom"}


def test_say_template_renders_the_area_name():
    text = build_confirmation("Lights On", {"room": "living_room"},
                              "{room} lights are on.", AREAS)
    assert text == "Living Room lights are on."


def test_missing_placeholder_value_falls_back_to_the_generic_form():
    text = build_confirmation("Lights On", {}, "{room} lights are on.", AREAS)
    assert text == "Ran Lights On."


def test_unknown_placeholder_falls_back_to_the_generic_form():
    text = build_confirmation("Lights On", {"room": "bedroom"}, "{place} lights are on.", AREAS)
    assert text == "Ran Lights On, Bedroom."


def test_generic_form_humanises_snake_case_and_numbers():
    text = build_confirmation("AI Action: Brightness", {"room": "living_room", "level": 30})
    assert text == "Ran Brightness, Living Room, 30."


def test_generic_form_keeps_the_name_as_written():
    assert build_confirmation("Play Sonos Kitchen") == "Ran Play Sonos Kitchen."


def test_number_keeps_the_unit_its_field_names():
    fields = {"level": {"description": "Brightness in %"}}
    text = build_confirmation("Brightness", {"level": 30, "room": "bedroom"}, "", AREAS, fields)
    assert text == "Ran Brightness, 30 percent, Bedroom."


def test_unit_is_singular_for_one_and_floats_drop_a_zero_fraction():
    minutes = {"description": "Duration in minutes"}
    assert humanise_value(1, {}, minutes) == "1 minute"
    assert humanise_value(21.0, {}, {"description": "Target in °C"}) == "21 degrees"


def test_two_units_in_a_description_mean_no_unit():
    fields = {"description": "Fade time in seconds (0-100% brightness)"}
    assert humanise_value(5, {}, fields) == "5"


@pytest.mark.parametrize("value", [
    "light.kitchen_ceiling",
    "light.kitchen, light.hall",
    "Light.Kitchen",
    "8f3c2a1b9d4e7a6c",
])
def test_ids_never_appear(value):
    text = build_confirmation("Lights On", {"target": value}, "{target} is on.")
    assert text == "Ran Lights On."


def test_long_free_text_is_left_out_but_an_option_is_kept():
    long_message = "please remember to water the plants before the weekend starts"
    assert humanise_value(long_message, {}) == ""
    options = {"enum": ["water the plants before the weekend"]}
    assert humanise_value("water the plants before the weekend", {}, options) != ""


def test_booleans_are_said_as_on_and_off():
    assert humanise_value(True, {}) == "on"
    text = build_confirmation("Lights", {"room": "bedroom", "on": False},
                              "{room} lights are {on}.", AREAS)
    assert text == "Bedroom lights are off."


def test_humanise_value_keeps_plain_text():
    assert humanise_value("Deep clean", {}) == "Deep clean"


def test_no_dash_or_parentheses():
    text = build_confirmation("Dim", {"level": 30})
    for mark in ("—", "(", ")", "_"):
        assert mark not in text


def test_confirmation_of_prefers_the_envelope_sentence():
    ok = {"status": "ok", "data": {"confirmation": "Bedroom lights are on."}}
    assert confirmation_of(ok, "Lights On") == "Bedroom lights are on."
    assert confirmation_of({"status": "ok"}, "Lights On") == "Ran Lights On."


class _Ws:
    async def request_cached(self, command):
        assert command == "config/area_registry/list"
        return [{"area_id": "living_room", "name": "Living Room"}]


class _Menu:
    def __init__(self, items):
        self._menu = Menu(items=tuple(items), signature="") if items is not None else None

    def cached(self):
        return self._menu

    async def get(self):
        raise AssertionError("a confirmation never fetches the menu")


@pytest.mark.asyncio
async def test_confirm_action_reads_the_template_and_areas():
    item = MenuItem(entity_id="script.ai_action_lights_on", name="AI Action: Lights On",
                    say="{room} lights are on.")
    ctx = ToolContext(settings=Settings(), rest=None, ws=_Ws(), action_menu=_Menu([item]))
    text = await confirm_action(ctx, "script.ai_action_lights_on", "AI Action: Lights On",
                                {"room": "living_room"})
    assert text == "Living Room lights are on."


@pytest.mark.asyncio
async def test_confirm_action_before_the_first_menu_fetch_is_generic():
    ctx = ToolContext(settings=Settings(), rest=None, ws=_Ws(), action_menu=_Menu(None))
    text = await confirm_action(ctx, "script.ai_action_lights_on", "Lights On",
                                {"room": "living_room"})
    assert text == "Ran Lights On, Living Room."


@pytest.mark.asyncio
async def test_confirm_action_without_menu_or_ws_is_generic():
    ctx = ToolContext(settings=Settings(), rest=None)
    text = await confirm_action(ctx, "script.ai_action_lights_on", "", {"room": "living_room"})
    assert text == "Ran Lights On, Living Room."
