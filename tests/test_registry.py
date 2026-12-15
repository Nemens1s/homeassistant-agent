import importlib
import json
import logging

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from pydantic import BaseModel

import app.agent.factory as factory_mod
from app import startup

from app.config import Settings
from app.tools.registry import ToolRegistry, load_registry
from app.tools.adapter import build_tools
from app.tools.base import Tier, ToolDefinition, ToolResult
from app.tools.context import ToolContext
from tests.tool_registry import TOOL_REGISTRY


class _Params(BaseModel):
    x: int = 0


async def _handler(params, ctx):
    return ToolResult.ok(params.x)


def _defn(name, tier=Tier.READ):
    return ToolDefinition(
        name=name, description="d", params_model=_Params, tier=tier, handler=_handler
    )


async def _true(ctx):
    return True


async def _false(ctx):
    return False


async def _raises(ctx):
    raise RuntimeError("HA down")


def _avail_defn(name, available=None):
    async def h(p, c):
        return ToolResult.ok(None)
    return ToolDefinition(
        name=name, description="d", params_model=BaseModel, tier=Tier.READ,
        handler=h, available=available,
    )


def test_get_returns_the_definition():
    d = _defn("alpha")
    registry = ToolRegistry([d])
    assert registry.get("alpha") is d
    assert registry.get("missing") is None


def test_duplicate_name_rejected():
    with pytest.raises(ValueError):
        ToolRegistry([_defn("alpha"), _defn("alpha")])


def test_for_tier_filters_and_sorts():
    registry = ToolRegistry([
        _defn("zeta", Tier.READ), _defn("beta", Tier.ACTION), _defn("alpha", Tier.READ),
    ])
    read_only = registry.for_tier(1)
    assert [t.name for t in read_only] == ["alpha", "zeta"]
    everything = registry.for_tier(2)
    assert [t.name for t in everything] == ["alpha", "beta", "zeta"]


def test_load_registry_rejects_a_module_without_tool():
    with pytest.raises(RuntimeError, match="no TOOL"):
        load_registry(("app.tools.base",))


def test_load_registry_collects_every_default_module():
    names = []
    for t in TOOL_REGISTRY.all():
        names.append(t.name)
    assert "get_weather" in names
    assert "trigger_action" in names
    assert len(names) == len(set(names))


class _Model(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def test_rebuilding_the_agent_reloads_no_tool_module(monkeypatch):
    monkeypatch.setattr(factory_mod, "build_llm", lambda s: _Model(responses=[]))
    settings = Settings(_env_file=None, allow_actions=False)
    ctx = ToolContext(settings=settings, rest=None, ws=None)
    tools = startup.Tools(ctx=ctx, registry=TOOL_REGISTRY, enabled=None, fast_path=None)
    telemetry = startup.Telemetry(provider=None, snapshot_conn=None)
    before = {}
    for t in TOOL_REGISTRY.all():
        before[t.name] = t
    holder = startup.AgentHolder(tools, None, telemetry, None, lambda agent, s: None)
    holder.rebuild(settings)
    holder.rebuild(settings)
    for module_name in ("app.tools.read.get_weather", "app.tools.action.trigger_action"):
        tool = importlib.import_module(module_name).TOOL
        assert tool is before[tool.name]
        assert TOOL_REGISTRY.get(tool.name) is tool


_HOME_SPECIFIC = ("roborock", "qrevo", "tallinn")


def test_no_home_specific_names_in_tool_text():
    offenders = []
    for t in TOOL_REGISTRY.all():
        text = (t.description + json.dumps(t.params_model.model_json_schema())).lower()
        for word in _HOME_SPECIFIC:
            if word in text:
                offenders.append((t.name, word))
    assert offenders == []


async def test_resolve_enabled_applies_probe_and_disabled_list():
    registry = ToolRegistry([
        _avail_defn("always"),
        _avail_defn("has_device", _true),
        _avail_defn("no_device", _false),
        _avail_defn("probe_fails", _raises),
        _avail_defn("user_off", _true),
    ])
    ctx = ToolContext(settings=Settings(_env_file=None, disabled_tools=["user_off"]), rest=None)
    assert await registry.resolve_enabled(ctx) == {"always", "has_device", "probe_fails"}


async def test_refresh_enabled_updates_the_set_in_place():
    home = {"vacuum": False}

    async def _has_vacuum(ctx):
        return home["vacuum"]

    registry = ToolRegistry([_avail_defn("always"), _avail_defn("vacuum_tool", _has_vacuum)])
    ctx = ToolContext(settings=Settings(_env_file=None), rest=None)
    enabled = await registry.resolve_enabled(ctx)
    shared = enabled

    assert await registry.refresh_enabled(ctx, enabled) is False
    home["vacuum"] = True
    assert await registry.refresh_enabled(ctx, enabled) is True
    assert shared == {"always", "vacuum_tool"}


def test_build_tools_respects_enabled():
    registry = ToolRegistry([_avail_defn("a"), _avail_defn("b")])
    ctx = ToolContext(settings=Settings(_env_file=None), rest=None)
    names = []
    for t in build_tools(ctx, registry, max_tier=1, enabled={"a"}):
        names.append(t.name)
    assert names == ["a"]


async def test_refresh_does_not_repeat_the_unavailable_log(caplog):
    registry = ToolRegistry([_avail_defn("no_device", _false)])
    ctx = ToolContext(settings=Settings(_env_file=None), rest=None)
    with caplog.at_level(logging.INFO, logger="agent.tools"):
        enabled = await registry.resolve_enabled(ctx)
        assert "tool=no_device not registered" in caplog.text
        caplog.clear()
        await registry.refresh_enabled(ctx, enabled)
    assert "not registered" not in caplog.text
