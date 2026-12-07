from app.config import Settings
from app.tools.context import ToolContext
from app.tools.helpers.actions import check_action


class FakeRest:
    async def get_script_config(self, object_id):
        return {"fields": {"room": {"required": True,
                                    "selector": {"select": {"options": ["hall"]}}}}}


def _ctx(**overrides):
    return ToolContext(settings=Settings(_env_file=None, **overrides), rest=FakeRest(), ws=None)


async def test_valid_script_with_params_passes():
    assert await check_action(_ctx(), "script.ai_action_send_vacuum", {"room": "hall"}) is None


async def test_notify_script_is_refused():
    result = await check_action(_ctx(), "script.ai_action_notify", {})
    assert result.error_code == "use_notify_user"


async def test_non_ai_action_is_refused():
    result = await check_action(_ctx(), "script.backup", {})
    assert result.error_code == "not_ai_controllable"


async def test_wrong_domain_is_refused():
    result = await check_action(_ctx(), "light.kitchen", {})
    assert result.error_code == "invalid_params"


async def test_automation_with_params_rejected():
    result = await check_action(_ctx(), "automation.ai_night", {"room": "hall"})
    assert result.error_code == "invalid_params"


async def test_missing_script_param_rejected():
    result = await check_action(_ctx(), "script.ai_action_send_vacuum", {})
    assert result.error_code == "invalid_params"


class StateRest(FakeRest):
    def __init__(self, state):
        self.state = state

    async def get_state(self, entity_id):
        return {"entity_id": entity_id, "state": self.state,
                "attributes": {"friendly_name": "AI Action: Night Lights"}}


async def test_an_automation_turned_off_is_refused_by_name():
    ctx = ToolContext(settings=Settings(_env_file=None), rest=StateRest("off"), ws=None)
    result = await check_action(ctx, "automation.ai_night_lights", {})
    assert result.error_code == "action_disabled"
    assert result.error_message == "Night Lights is turned off in Home Assistant."
    assert "automation." not in result.error_message


async def test_an_automation_turned_on_passes():
    ctx = ToolContext(settings=Settings(_env_file=None), rest=StateRest("on"), ws=None)
    assert await check_action(ctx, "automation.ai_night_lights", {}) is None
