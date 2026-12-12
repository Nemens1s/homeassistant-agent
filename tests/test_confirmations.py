import json

import pytest

from app.config import Settings
from app.needle.menu import Menu, MenuItem
from app.tools.context import ToolContext
from app.tools.helpers.confirmations import build_confirmation, confirm_action, humanise_value

AREAS = {"living_room": "Living Room", "bedroom": "Bedroom"}


def test_say_template_renders_the_area_name():
    text = build_confirmation("Lights On", {"room": "living_room"},
                              "{room} lights are on.", AREAS)
    assert text == "Living Room lights are on."


def test_missing_placeholder_value_falls_back_to_the_generic_form():
    text = build_confirmation("Lights On", {}, "{room} lights are on.", AREAS)
    assert text == "Lights on."


def test_unknown_placeholder_falls_back_to_the_generic_form():
    text = build_confirmation("Lights On", {"room": "bedroom"}, "{place} lights are on.", AREAS)
    assert text == "Lights on, Bedroom."


def test_generic_form_humanises_snake_case_and_numbers():
    text = build_confirmation("AI Action: Brightness", {"room": "living_room", "level": 30})
    assert text == "Brightness, Living Room, 30."


def test_number_keeps_the_unit_its_field_names():
    text = build_confirmation("Brightness", {"level": 30, "room": "bedroom"}, "", AREAS,
                              {"level": "Brightness in %"})
    assert text == "Brightness, 30 percent, Bedroom."


def test_entity_ids_never_appear():
    text = build_confirmation("Lights On", {"target": "light.kitchen_ceiling"},
                              "{target} is on.")
    assert "light." not in text
    assert text == "Lights on."


def test_humanise_value_keeps_plain_text():
    assert humanise_value("Deep clean", {}) == "Deep clean"
    assert humanise_value(True, {}) == ""


def test_no_dash_or_parentheses():
    text = build_confirmation("Dim", {"level": 30})
    for mark in ("—", "(", ")", "_"):
        assert mark not in text


class _Ws:
    async def request_cached(self, command):
        assert command == "config/area_registry/list"
        return [{"area_id": "living_room", "name": "Living Room"}]


class _Menu:
    def __init__(self, items):
        self._menu = Menu(items=tuple(items), signature="")

    async def get(self):
        return self._menu


@pytest.mark.asyncio
async def test_confirm_action_reads_the_template_and_areas():
    item = MenuItem(entity_id="script.ai_action_lights_on", name="AI Action: Lights On",
                    say="{room} lights are on.")
    ctx = ToolContext(settings=Settings(), rest=None, ws=_Ws(), action_menu=_Menu([item]))
    text = await confirm_action(ctx, "script.ai_action_lights_on", "AI Action: Lights On",
                                {"room": "living_room"})
    assert text == "Living Room lights are on."


@pytest.mark.asyncio
async def test_confirm_action_without_menu_or_ws_is_generic():
    ctx = ToolContext(settings=Settings(), rest=None)
    text = await confirm_action(ctx, "script.ai_action_lights_on", "", {"room": "living_room"})
    assert text == "Lights on, Living Room."
    assert "script." not in json.dumps(text)
