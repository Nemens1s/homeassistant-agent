
from app.config import Settings
from app.tools.context import ToolContext
from tests.tool_registry import TOOL_REGISTRY


class FakeWS:
    def __init__(self):
        self.registries = {
            "config/area_registry/list": [
                {"area_id": "kitchen", "name": "Kitchen"},
                {"area_id": "bedroom", "name": "Bedroom"},
            ],
            "config/device_registry/list": [
                {"id": "dev1", "area_id": "kitchen", "name_by_user": None, "name": "Hue Bulb"},
                {"id": "dev2", "area_id": None, "name_by_user": "Odd Sensor", "name": "Sensor X"},
            ],
            "config/entity_registry/list": [
                {"entity_id": "light.kitchen", "area_id": None, "device_id": "dev1"},
                {"entity_id": "sensor.odd", "area_id": None, "device_id": "dev2"},
                {"entity_id": "light.bedroom_lamp", "area_id": "bedroom", "device_id": None},
            ],
        }

    async def request_cached(self, msg_type, ttl=60.0):
        return self.registries[msg_type]


class FakeRest:
    def __init__(self):
        self.states = [
            {"entity_id": "automation.night_lights", "state": "on",
             "attributes": {"friendly_name": "Night lights", "id": "1234",
                            "last_triggered": "2026-07-12T22:00:00+00:00"}},
            {"entity_id": "automation.yaml_one", "state": "off",
             "attributes": {"friendly_name": "Yaml one"}},
        ]

    async def list_states(self):
        return self.states

    async def get_automation_config(self, automation_id):
        assert automation_id == "1234"
        return {"alias": "Night lights", "trigger": [{"platform": "sun"}], "action": []}


def _ctx(ws=None):
    return ToolContext(settings=Settings(_env_file=None), rest=FakeRest(), ws=ws)


async def test_get_areas_names_only():
    """No args → just the room names (cheap, no device walk)."""
    defn = TOOL_REGISTRY.get("get_areas")
    result = await defn.handler(defn.params_model(), _ctx(ws=FakeWS()))
    assert result.status == "ok"
    assert result.data == {"areas": ["Kitchen", "Bedroom"]}


async def test_get_areas_full_topology_with_include_devices():
    defn = TOOL_REGISTRY.get("get_areas")
    result = await defn.handler(defn.params_model(include_devices=True), _ctx(ws=FakeWS()))
    assert result.status == "ok"
    assert result.data["areas"]["Kitchen"] == ["Hue Bulb"]
    assert result.data["areas"]["Bedroom"] == []
    assert result.data["unassigned"] == ["Odd Sensor"]


async def test_get_areas_without_ws():
    defn = TOOL_REGISTRY.get("get_areas")
    result = await defn.handler(defn.params_model(), _ctx(ws=None))
    assert result.status == "error"
    assert result.error_code == "ws_unavailable"


async def test_automations_list():
    defn = TOOL_REGISTRY.get("get_automations")
    result = await defn.handler(defn.params_model(), _ctx())
    assert result.status == "ok"
    rows = result.data["rows"]
    assert rows[0]["entity_id"] == "automation.night_lights"
    assert rows[0]["last_triggered"] == "2026-07-12T22:00:00+00:00"


async def test_automation_detail_fetches_config():
    defn = TOOL_REGISTRY.get("get_automations")
    result = await defn.handler(
        defn.params_model(entity_id="automation.night_lights"), _ctx()
    )
    assert result.status == "ok"
    assert result.data["trigger"] == [{"platform": "sun"}]


async def test_automation_detail_yaml_defined():
    defn = TOOL_REGISTRY.get("get_automations")
    result = await defn.handler(
        defn.params_model(entity_id="automation.yaml_one"), _ctx()
    )
    assert result.status == "ok"
    assert "not retrievable" in result.data["note"]


async def test_automation_detail_unknown():
    defn = TOOL_REGISTRY.get("get_automations")
    result = await defn.handler(
        defn.params_model(entity_id="automation.nope"), _ctx()
    )
    assert result.status == "error"
    assert result.error_code == "entity_not_found"
    assert "automation.night_lights" in result.data["did_you_mean"]
