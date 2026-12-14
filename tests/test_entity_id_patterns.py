import pytest

from app.agent.middleware.prefetch_middleware import parse
from app.tools.helpers.confirmations import _holds_an_id
from app.tools.helpers.entity_ids import ENTITY_ID_EXACT, ENTITY_ID_IN_TEXT, ID_LIKE_IN_TEXT


@pytest.mark.parametrize("text, expected", [
    ("light.kitchen", True),
    ("sensor.temp_2", True),
    ("2fa.code", True),
    ("x.y", True),
    ("Light.Kitchen", False),
    ("light.kitchen extra", False),
    ("light", False),
    ("light.kitchen.extra", False),
    ("light-x.kitchen", False),
])
def test_exact_entity_id(text, expected):
    assert bool(ENTITY_ID_EXACT.match(text)) is expected


@pytest.mark.parametrize("text, expected", [
    ("what is sensor.outside_temperature now", ["sensor.outside_temperature"]),
    ("it is 21.5 degrees", []),
    ("x.y and e.g. that", []),
    ("binary_sensor.door_1 and light.ab", ["binary_sensor.door_1", "light.ab"]),
    ("s2.temp", []),
])
def test_entity_id_in_text(text, expected):
    assert ENTITY_ID_IN_TEXT.findall(text) == expected


def test_prefetch_masks_and_collects_entity_ids():
    parsed = parse("What is Sensor.Outside_Temp at 21.5?")
    assert parsed.candidates == frozenset({"sensor.outside_temp"})
    assert "entity" in parsed.masked
    assert "21.5" in parsed.masked


@pytest.mark.parametrize("text, expected", [
    ("Light.Kitchen", True),
    ("x.y", True),
    ("_a.1", True),
    ("v1.2", True),
    ("21.5", False),
    ("the kitchen", False),
    ("1a.b", True),
])
def test_id_like_in_text(text, expected):
    assert bool(ID_LIKE_IN_TEXT.search(text)) is expected
    assert _holds_an_id(text) is expected
