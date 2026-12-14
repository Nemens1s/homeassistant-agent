import json

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from pydantic import BaseModel

from app.agent import factory as factory_mod
from app.agent.run_scope import (
    CHANNEL_KEY,
    LANGUAGE_KEY,
    SUPPRESS_NOTIFY_KEY,
    RunScope,
    current_scope,
    scope_configurable,
    scope_from_config,
    use_scope,
)
from app.config import Settings
from app.tools import registry
from app.tools.adapter import LoopGuard, to_structured_tool
from app.tools.base import Tier, ToolDefinition, ToolResult
from app.tools.context import ToolContext


class _Empty(BaseModel):
    pass


def _probe(seen):
    async def handler(params, ctx):
        seen.append(current_scope())
        return ToolResult.ok({})

    return ToolDefinition(
        name="probe", description="probe", params_model=_Empty, tier=Tier.READ, handler=handler
    )


def test_defaults_without_keys():
    assert scope_from_config(None) == RunScope()
    assert scope_from_config({"configurable": {"thread_id": "t1"}}) == RunScope(thread_id="t1")


def test_reads_keys():
    config = {"configurable": {"thread_id": "events", **scope_configurable("de", True)}}
    assert scope_from_config(config) == RunScope(language="de", suppress_notify=True, thread_id="events")


def test_use_scope_sets_and_restores():
    assert current_scope() == RunScope()
    with use_scope(RunScope(language="fr")):
        assert current_scope().language == "fr"
    assert current_scope() == RunScope()


async def test_adapter_exposes_scope_to_handler():
    seen = []
    ctx = ToolContext(settings=Settings(_env_file=None), rest=None, ws=None)
    tool = to_structured_tool(_probe(seen), ctx, LoopGuard())
    config = {"configurable": {"thread_id": "t5", LANGUAGE_KEY: "de", SUPPRESS_NOTIFY_KEY: True}}
    out = json.loads(await tool.ainvoke({}, config=config))
    assert out["status"] == "ok"
    assert seen == [RunScope(language="de", suppress_notify=True, thread_id="t5")]
    assert current_scope() == RunScope()


class _ScriptedModel(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


async def test_scope_reaches_handlers_inside_the_graph(monkeypatch):
    seen = []
    registry._reset_for_tests()
    registry.register(_probe(seen))
    monkeypatch.setattr(registry, "load_all", lambda *a, **k: None)
    settings = Settings(_env_file=None, allow_actions=False, enable_tool_subsetting=False)
    ctx = ToolContext(settings=settings, rest=None, ws=None)
    model = _ScriptedModel(responses=[
        AIMessage(content="", tool_calls=[{"name": "probe", "args": {}, "id": "c1"}]),
        AIMessage(content="done"),
    ])
    monkeypatch.setattr(factory_mod, "build_llm", lambda s: model)
    agent = factory_mod.build_agent(settings, ctx)
    config = {
        "configurable": {"thread_id": "events", **scope_configurable("de", True)},
        "recursion_limit": 15,
    }
    await agent.ainvoke({"messages": [{"role": "user", "content": "go"}]}, config=config)
    registry._reset_for_tests()
    assert seen == [RunScope(language="de", suppress_notify=True, thread_id="events")]



from app.agent.run_scope import (  # noqa: E402
    AREA_ID_KEY,
    AREA_NAME_KEY,
    RequestFacts,
    RunScope,
    facts_configurable,
    scope_from_config,
    scope_from_running_graph,
)


def test_facts_configurable_drops_missing_values():
    facts = RequestFacts(area_id="living_room", area_name="Living Room")
    assert facts_configurable(facts) == {AREA_ID_KEY: "living_room", AREA_NAME_KEY: "Living Room"}
    assert facts_configurable(RequestFacts()) == {}


def test_scope_from_config_reads_request_facts():
    facts = RequestFacts("bedroom", "Bedroom", "Alice", "person.alice")
    cfg = {"configurable": {"thread_id": "t", **facts_configurable(facts)}}
    assert scope_from_config(cfg).request == facts


def test_scope_from_config_without_facts_is_empty():
    assert scope_from_config({"configurable": {"thread_id": "t"}}).request.is_empty


def test_half_an_area_is_dropped():
    cfg = {"configurable": {AREA_ID_KEY: "bedroom"}}
    assert scope_from_config(cfg).request.area_id is None


def test_scope_from_running_graph_outside_a_run_is_default():
    assert scope_from_running_graph() == RunScope()


def test_channel_round_trips_through_config():
    configurable = scope_configurable("en", channel="assist")
    assert configurable[CHANNEL_KEY] == "assist"
    assert scope_from_config({"configurable": configurable}).channel == "assist"
    assert CHANNEL_KEY not in scope_configurable("en")
    assert scope_from_config({"configurable": scope_configurable("en")}).channel is None


def test_channel_is_normalized():
    configurable = {CHANNEL_KEY: " Assist "}
    assert scope_from_config({"configurable": configurable}).channel == "assist"
    assert scope_from_config({"configurable": {CHANNEL_KEY: "  "}}).channel is None
