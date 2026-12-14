import asyncio

import pytest

from app.agent.run_scope import RequestFacts
from app.config import Settings
from app.tools.context import ToolContext
from app.tools.helpers.person_map import PersonMap
from app.tools.helpers.request_context import (
    device_area,
    resolve_request_facts,
    user_person,
)


class FakeWS:
    def __init__(self, fail=False):
        self.fail = fail
        self.registries = {
            "config/area_registry/list": [
                {"area_id": "living_room", "name": "Living Room", "aliases": ["lounge"]},
                {"area_id": "bedroom", "name": "Bedroom"},
            ],
            "config/device_registry/list": [
                {"id": "abc", "area_id": "living_room"},
                {"id": "phone", "area_id": None},
                {"id": "ghost", "area_id": "deleted_area"},
            ],
        }

    async def request_cached(self, msg_type, ttl=60.0):
        if self.fail:
            raise RuntimeError("ws down")
        return self.registries[msg_type]


class FakeRest:
    def __init__(self, states=None, fail=False):
        self.states = states or []
        self.fail = fail
        self.calls = 0

    async def list_states(self):
        self.calls += 1
        if self.fail:
            raise RuntimeError("rest down")
        return self.states


_PEOPLE = [
    {"entity_id": "light.x", "attributes": {"user_id": "u1"}},
    {"entity_id": "person.guest", "attributes": {"friendly_name": "Guest"}},
    {"entity_id": "person.bob", "attributes": {"user_id": "u2", "friendly_name": "Bob"}},
    {"entity_id": "person.alice", "attributes": {"user_id": "u1", "friendly_name": "Alice"}},
]


def _ctx(ws=None, rest=None):
    settings = Settings(_env_file=None, ha_base_url="http://x", ha_token="t")
    return ToolContext(settings=settings, rest=rest or FakeRest(), ws=ws)


async def test_device_area_found():
    assert await device_area(_ctx(ws=FakeWS()), "abc") == ("living_room", "Living Room")


async def test_device_without_area_is_none():
    assert await device_area(_ctx(ws=FakeWS()), "phone") is None


async def test_device_area_without_registry_entry_is_none():
    assert await device_area(_ctx(ws=FakeWS()), "ghost") is None


async def test_unknown_device_is_none():
    assert await device_area(_ctx(ws=FakeWS()), "nope") is None


async def test_missing_device_id_is_none():
    assert await device_area(_ctx(ws=FakeWS()), None) is None


async def test_ws_none_is_none():
    assert await device_area(_ctx(ws=None), "abc") is None


async def test_ws_error_is_none():
    assert await device_area(_ctx(ws=FakeWS(fail=True)), "abc") is None


async def test_person_match():
    ctx = _ctx(rest=FakeRest(_PEOPLE))
    assert await user_person(ctx, "u1") == ("Alice", "person.alice")


async def test_person_no_match():
    states = [_PEOPLE[1], _PEOPLE[2]]
    assert await user_person(_ctx(rest=FakeRest(states)), "u1") is None


async def test_person_rest_error_is_none():
    assert await user_person(_ctx(rest=FakeRest(fail=True)), "u1") is None


async def test_person_map_reads_states_once_within_ttl():
    rest = FakeRest(_PEOPLE)
    ctx = _ctx(rest=rest)
    assert await user_person(ctx, "u1") == ("Alice", "person.alice")
    assert await user_person(ctx, "u2") == ("Bob", "person.bob")
    assert rest.calls == 1


async def test_person_map_rebuilds_after_ttl():
    now = [0.0]
    rest = FakeRest(_PEOPLE)
    people = PersonMap(rest, ttl=60.0, clock=lambda: now[0])
    await people.get()
    now[0] = 59.0
    await people.get()
    assert rest.calls == 1
    now[0] = 61.0
    await people.get()
    assert rest.calls == 2


class SlowRest(FakeRest):
    def __init__(self, delay):
        super().__init__(_PEOPLE)
        self.delay = delay

    async def list_states(self):
        self.calls += 1
        await asyncio.sleep(self.delay)
        return self.states


async def test_concurrent_misses_share_one_read():
    rest = SlowRest(0.05)
    people = PersonMap(rest)
    results = await asyncio.gather(people.get(), people.get(), people.get())
    assert rest.calls == 1
    for result in results:
        assert result["u1"] == ("Alice", "person.alice")


async def test_timed_out_read_still_fills_the_map():
    rest = SlowRest(0.1)
    ctx = _ctx(rest=rest)
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(user_person(ctx, "u1"), timeout=0.01)
    await asyncio.sleep(0.2)
    assert await user_person(ctx, "u1") == ("Alice", "person.alice")
    assert rest.calls == 1


async def test_person_map_does_not_cache_a_failure():
    rest = FakeRest(_PEOPLE, fail=True)
    ctx = _ctx(rest=rest)
    assert await user_person(ctx, "u1") is None
    rest.fail = False
    assert await user_person(ctx, "u1") == ("Alice", "person.alice")
    assert rest.calls == 2


async def test_resolve_request_facts_combines_and_tolerates_none_ids():
    ctx = _ctx(ws=FakeWS(), rest=FakeRest(_PEOPLE))
    assert (await resolve_request_facts(ctx, None, None)).is_empty
    facts = await resolve_request_facts(ctx, "abc", "u1")
    assert facts == RequestFacts("living_room", "Living Room", "Alice", "person.alice")



from app.tools.helpers.request_context import names_a_room, room_terms  # noqa: E402

_AREAS = [
    {"area_id": "living_room", "name": "Living Room", "aliases": ["lounge"]},
    {"area_id": "bedroom", "name": "Bedroom"},
    {"area_id": "hall", "name": "Hall"},
]


def test_names_a_room_by_name_id_alias_and_enum():
    terms = room_terms(_AREAS, ["living_room", "bedroom", "balcony"])
    assert names_a_room("dim the living room", terms)
    assert names_a_room("dim the lounge", terms)
    assert names_a_room("bedroom lights off", terms)
    assert names_a_room("lights on at the balcony", terms)
    assert not names_a_room("dim the lights to 15%", terms)


def test_names_a_room_tolerates_hyphen_and_possessive():
    terms = room_terms(_AREAS, [])
    assert names_a_room("living-room lights on", terms)
    assert names_a_room("the bedroom's lamp", terms)
    assert names_a_room("turn off the bedrooms", terms)


def test_names_a_room_errs_toward_named():
    terms = room_terms(_AREAS, [])
    assert names_a_room("light in the hallway", terms)
    assert names_a_room("livingroom lights on", terms)
    assert not names_a_room("dim the lights to 15%", terms)
