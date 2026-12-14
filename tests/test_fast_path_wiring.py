from dataclasses import dataclass, field, replace
from functools import partial

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from app.agent.middleware import build_middleware
from app.agent.middleware.per_call_lines_middleware import PerCallLinesMiddleware
from app.agent.middleware.fast_path_middleware import FastPathMiddleware
from app.fast_path.backend import Decision, FakeBackend
from app.needle.menu import Menu, MenuItem
from app.tools.adapter import LoopGuard
from app.config import Settings


class _Menu:
    async def get(self): ...


def _types(mws):
    return [type(m).__name__ for m in mws]


def test_fastpath_added_when_provided_and_tier2():
    s = Settings(_env_file=None, allow_actions=True, enable_tool_subsetting=False)
    mws = build_middleware(s, LoopGuard(), "p", 1024, fast_path=(FakeBackend(), _Menu()))
    assert "FastPathMiddleware" in _types(mws)
    assert isinstance(mws[-3], FastPathMiddleware)
    assert type(mws[-2]).__name__ == "PreFetchMiddleware"
    assert isinstance(mws[-1], PerCallLinesMiddleware)
    assert "ActionReplyMiddleware" not in _types(mws)


def test_action_reply_sits_just_inside_fastpath_with_language_layer():
    s = Settings(_env_file=None, allow_actions=True, enable_tool_subsetting=False,
                 language_layer_enabled=True)
    mws = build_middleware(s, LoopGuard(), "p", 1024, fast_path=(FakeBackend(), _Menu()))
    names = _types(mws)
    assert names.index("ActionReplyMiddleware") == names.index("FastPathMiddleware") + 1


def test_action_match_sits_just_outside_fastpath():
    s = Settings(_env_file=None, allow_actions=True, enable_tool_subsetting=False)
    mws = build_middleware(s, LoopGuard(), "p", 1024, fast_path=(FakeBackend(), _Menu()),
                           action_rows=_Menu())
    names = _types(mws)
    assert names.index("ActionMatchMiddleware") == names.index("FastPathMiddleware") - 1


def test_action_match_absent_without_tier2_or_rows():
    s = Settings(_env_file=None, allow_actions=False, enable_tool_subsetting=False)
    mws = build_middleware(s, LoopGuard(), "p", 1024, action_rows=_Menu())
    assert "ActionMatchMiddleware" not in _types(mws)
    s = Settings(_env_file=None, allow_actions=True, enable_tool_subsetting=False)
    assert "ActionMatchMiddleware" not in _types(build_middleware(s, LoopGuard(), "p", 1024))


def test_fastpath_absent_without_tier2():
    s = Settings(_env_file=None, allow_actions=False, enable_tool_subsetting=False)
    mws = build_middleware(s, LoopGuard(), "p", 1024, fast_path=(FakeBackend(), _Menu()))
    assert "FastPathMiddleware" not in _types(mws)


def test_fastpath_absent_when_none():
    s = Settings(_env_file=None, allow_actions=True, enable_tool_subsetting=False)
    mws = build_middleware(s, LoopGuard(), "p", 1024, fast_path=None)
    assert "FastPathMiddleware" not in _types(mws)


class _RecordingBackend:
    name = "recording"

    def __init__(self):
        self.messages = []

    async def classify(self, message, menu):
        self.messages.append(message)
        return Decision(None, 0.0)


class _OneItemMenu:
    async def get(self):
        return Menu(items=(MenuItem("automation.ai_action_x", "X", "x"),), signature="s")


class _Rest:
    async def list_states(self):
        return [{"entity_id": "vacuum.x", "state": "docked", "attributes": {}}]


@dataclass
class _Req:
    messages: list
    tools: list = field(default_factory=list)
    runtime: object = None

    def override(self, **overrides):
        return replace(self, **overrides)


@pytest.mark.asyncio
async def test_fastpath_classifies_raw_text_without_watched_entities_block():
    s = Settings(_env_file=None, allow_actions=True, enable_tool_subsetting=False,
                 watched_entities=["vacuum.x"])
    backend = _RecordingBackend()
    mws = build_middleware(s, LoopGuard(), "p", 1024, fast_path=(backend, _OneItemMenu()),
                           rest=_Rest())
    chain = []
    for m in mws:
        if isinstance(m, (FastPathMiddleware, PerCallLinesMiddleware)):
            chain.append(m)
    assert len(chain) == 2
    seen = []

    async def model(request):
        seen.append(request.messages[-1].content)
        return AIMessage(content="ok")

    handler = model
    for m in reversed(chain):
        handler = partial(m.awrap_model_call, handler=handler)
    await handler(_Req(messages=[HumanMessage("turn off concorde")]))

    assert backend.messages == ["turn off concorde"]
    assert "<home_context>" in seen[0]


def test_prefetch_sits_inside_fastpath_and_outside_per_call_lines():
    s = Settings(_env_file=None, allow_actions=True, enable_tool_subsetting=False,
                 watched_entities=["light.a"])
    mws = build_middleware(s, LoopGuard(), "p", 1024, fast_path=(FakeBackend(), _Menu()),
                           rest=object())
    names = _types(mws)
    assert names.index("FastPathMiddleware") < names.index("PreFetchMiddleware")
    assert names.index("PreFetchMiddleware") < names.index("PerCallLinesMiddleware")
    assert names[-1] == "PerCallLinesMiddleware"


def test_prefetch_off_by_setting():
    s = Settings(_env_file=None, prefetch_enabled=False)
    assert "PreFetchMiddleware" not in _types(build_middleware(s, LoopGuard(), "p", 1024))
