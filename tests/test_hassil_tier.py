"""The HassIL tier end to end at the edge: ChatTurn matches the untranslated
text, skips lang-mt on a hit, and HassilMiddleware runs the call."""

import json
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.agent.middleware.hassil_middleware import HASSIL_MODEL, HASSIL_PREFIX, HassilMiddleware
from app.agent.middleware.telemetry_middleware import synthetic_path
from app.agent.run_scope import HASSIL_CALL_KEY
from app.config import Settings
from app.i18n.adapter import LanguageAdapter
from app.i18n.glossary import Glossary
from app.i18n.glossary_source import build_glossary
from app.intents.matcher import HassilMatcher
from app.main import create_app
from tests.test_hassil_matcher import (
    ALIASES,
    AREAS,
    ENTITIES,
    LANGUAGES,
    MENU,
    RULES,
    STATES,
)


class FakeMT:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    async def translate(self, text, src, tgt, allowed, prior=None):
        self.calls.append({"text": text, "src": src, "tgt": tgt})
        return self._responses.pop(0)

    async def aclose(self):
        return None


class MT:
    def __init__(self, text, src, confidence=0.99, translated=True):
        self.text = text
        self.src = src
        self.confidence = confidence
        self.translated = translated


class FakeAgent:
    def __init__(self, reply="Done — triggered Lights On (room: bedroom)."):
        self.reply = reply
        self.seen = []
        self.configs = []

    async def ainvoke(self, payload, config=None):
        self.seen.append(payload["messages"][-1]["content"])
        self.configs.append(config["configurable"])
        return {"messages": [AIMessage(content=self.reply)]}


def _settings(**kwargs):
    # The tier's predicate needs actions on; the app's own matcher has no rules
    # (no HA to read rules from), so each test installs one.
    kwargs.setdefault("allow_actions", True)
    kwargs.setdefault("hassil_enabled", True)
    return Settings(
        _env_file=None,
        ha_base_url="http://127.0.0.1:59999",
        ha_token="t",
        llm_url="http://127.0.0.1:59998",
        ws_connect_timeout=0.5,
        telemetry_enabled=False,
        **kwargs,
    )


def _matcher():
    matcher = HassilMatcher(LANGUAGES)
    matcher.set_menu(RULES, MENU)
    matcher.set_glossary(build_glossary(AREAS, ENTITIES, STATES, LANGUAGES,
                                        entity_aliases=ALIASES))
    return matcher


def _adapter(mt):
    return LanguageAdapter(client=mt, glossary=Glossary([]), languages=LANGUAGES,
                           default_language="en", min_confidence=0.5)


def test_a_hit_skips_inbound_translation_and_carries_the_call():
    mt = FakeMT([MT("Свет в спальне включён.", src="en")])
    agent = FakeAgent()
    app = create_app(_settings())
    with TestClient(app) as client:
        client.app.state.agent = agent
        client.app.state.language = _adapter(mt)
        client.app.state.hassil = _matcher()
        client.app.state.enabled_tools = {"trigger_action"}
        resp = client.post("/api/chat", json={"message": "включи свет в спальне"})

    body = resp.json()
    # One MT call only: the reply going out. Nothing was translated in.
    assert [call["tgt"] for call in mt.calls] == ["ru"]
    assert agent.seen == ["turn on the lights in the Bedroom"]
    call = agent.configs[0][HASSIL_CALL_KEY]
    assert (call["entity_id"], call["params"]) == ("script.ai_action_lights_on", {"room": "bedroom"})
    assert body["language"] == "ru"
    assert body["reply"] == "Свет в спальне включён."


def test_a_miss_translates_in_as_before():
    mt = FakeMT([
        MT("what is the weather like", src="ru"),
        MT("Солнечно.", src="en"),
    ])
    agent = FakeAgent(reply="Sunny.")
    app = create_app(_settings())
    with TestClient(app) as client:
        client.app.state.agent = agent
        client.app.state.language = _adapter(mt)
        client.app.state.hassil = _matcher()
        resp = client.post("/api/chat", json={"message": "какая сегодня погода на улице"})

    assert [call["tgt"] for call in mt.calls] == ["en", "ru"]
    assert agent.seen == ["what is the weather like"]
    assert HASSIL_CALL_KEY not in agent.configs[0]
    assert resp.json()["reply"] == "Солнечно."


def test_a_matcher_error_is_a_miss():
    class Broken:
        def match(self, *args, **kwargs):
            raise RuntimeError("boom")

    agent = FakeAgent(reply="ok")
    app = create_app(_settings())
    with TestClient(app) as client:
        client.app.state.agent = agent
        client.app.state.hassil = Broken()
        resp = client.post("/api/chat", json={"message": "turn on the bedroom lights"})

    assert resp.json()["reply"] == "ok"
    assert agent.seen == ["turn on the bedroom lights"]


def test_no_match_when_trigger_action_is_not_enabled():
    agent = FakeAgent(reply="ok")
    app = create_app(_settings())
    with TestClient(app) as client:
        client.app.state.agent = agent
        client.app.state.hassil = _matcher()
        client.app.state.enabled_tools = {"get_entity_state"}
        client.post("/api/chat", json={"message": "turn on the bedroom lights"})

    assert HASSIL_CALL_KEY not in agent.configs[0]


def test_the_tier_is_off_by_default():
    app = create_app(_settings(hassil_enabled=False))
    with TestClient(app) as client:
        assert client.app.state.hassil is None


# ---------- middleware ----------

def _request(messages):
    return SimpleNamespace(messages=messages, tools=[], runtime=None)


async def _fail_handler(request):
    raise AssertionError("handler must not be called")


async def test_middleware_turns_the_call_into_a_synthetic_trigger():
    call = {"entity_id": "script.ai_action_lights_on", "params": {"room": "bedroom"},
            "name": "Lights On"}
    with patch("app.agent.middleware.hassil_middleware.hassil_call_from_running_graph",
               return_value=call):
        msg = await HassilMiddleware().awrap_model_call(
            _request([HumanMessage("turn on the lights in the Bedroom")]), _fail_handler)

    tool_call = msg.tool_calls[0]
    assert tool_call["name"] == "trigger_action"
    assert tool_call["args"] == {"entity_id": "script.ai_action_lights_on",
                                 "params": {"room": "bedroom"}}
    assert tool_call["id"].startswith(HASSIL_PREFIX)
    assert msg.response_metadata["model_name"] == HASSIL_MODEL
    assert synthetic_path(HASSIL_MODEL) == "hassil"


async def test_middleware_templates_the_reply_after_its_call():
    call_msg = AIMessage(
        content="",
        tool_calls=[{"name": "trigger_action", "id": HASSIL_PREFIX + "1",
                     "args": {"entity_id": "script.ai_action_lights_on", "params": {}}}],
        additional_kwargs={"fastpath_name": "Lights On"},
    )
    result = ToolMessage(content=json.dumps({"status": "ok"}), tool_call_id=HASSIL_PREFIX + "1")
    msg = await HassilMiddleware().awrap_model_call(
        _request([HumanMessage("x"), call_msg, result]), _fail_handler)
    assert msg.content == "Done — triggered Lights On."


async def test_middleware_passes_through_without_a_call():
    seen = []

    async def handler(request):
        seen.append(request)
        return AIMessage(content="llm")

    msg = await HassilMiddleware().awrap_model_call(_request([HumanMessage("hello")]), handler)
    assert msg.content == "llm"
    assert len(seen) == 1
