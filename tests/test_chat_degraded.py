import json

import httpx
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, AIMessageChunk

from app.config import Settings
from app.degraded import Reply
from app.main import create_app
from tests.tool_registry import TOOL_REGISTRY


def _settings():
    return Settings(
        _env_file=None,
        ha_base_url="http://127.0.0.1:59999",
        ha_token="t",
        llm_url="http://127.0.0.1:59998",
        ws_connect_timeout=0.5,
    )


class OutageAgent:
    def __init__(self):
        self.calls = 0

    async def ainvoke(self, payload, config=None):
        self.calls += 1
        raise httpx.ConnectError("refused")

    async def astream(self, payload, config=None, stream_mode=None):
        self.calls += 1
        yield (AIMessageChunk(content="Part"), {})
        raise httpx.ConnectError("refused")


def _busy_error():
    import openai

    request = httpx.Request("POST", "http://x/v1/chat/completions")
    response = httpx.Response(503, headers={"retry-after": "120"}, request=request)
    return openai.InternalServerError(message="busy", response=response, body=None)


class BusyAgent:
    async def ainvoke(self, payload, config=None):
        raise _busy_error()

    async def astream(self, payload, config=None, stream_mode=None):
        raise _busy_error()
        yield


class CountingAgent:
    def __init__(self):
        self.calls = 0

    async def ainvoke(self, payload, config=None):
        self.calls += 1
        return {"messages": [AIMessage(content="agent reply")]}


class FailingAgent:
    async def ainvoke(self, payload, config=None):
        raise AssertionError("the agent graph must not run while the LLM is down")

    async def astream(self, payload, config=None, stream_mode=None):
        raise AssertionError("the agent graph must not run while the LLM is down")
        yield


class DeadMT:
    """lang-mt on a host that is down too."""

    def __init__(self):
        self.calls = 0

    async def translate(self, text, src, tgt, allowed, prior=None):
        from app.i18n.client import LangMTError

        self.calls += 1
        raise LangMTError("mt_unavailable", "refused")

    async def aclose(self):
        return None


def _sse_events(text):
    events = []
    for frame in text.split("\n\n"):
        frame = frame.strip()
        if frame.startswith("data:"):
            events.append(json.loads(frame[len("data:"):]))
    return events


def _stop_probes(client):
    client.portal.call(client.app.state.llm_health.stop)


def test_chat_outage_returns_degraded_reply_and_marks_down():
    app = create_app(_settings())
    with TestClient(app) as client:
        _stop_probes(client)
        client.app.state.agent = OutageAgent()
        resp = client.post("/api/chat", json={"message": "what's the temperature?"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["degraded"] is True
        assert "language model is offline" in body["reply"]
        assert client.app.state.llm_health.state == "down"


def test_message_while_down_never_calls_agent():
    app = create_app(_settings())
    with TestClient(app) as client:
        _stop_probes(client)
        agent = CountingAgent()
        client.app.state.agent = agent
        client.app.state.llm_health.mark_down("refused")
        body = client.post("/api/chat", json={"message": "hello"}).json()
        assert body["degraded"] is True
        assert agent.calls == 0


def _hassil_settings():
    return Settings(
        _env_file=None,
        ha_base_url="http://127.0.0.1:59999",
        ha_token="t",
        llm_url="http://127.0.0.1:59998",
        ws_connect_timeout=0.5,
        telemetry_enabled=False,
        allow_actions=True,
        hassil_enabled=True,
    )


class FakeRest:
    """HA behind the real trigger_action tool and its AI-actions gate."""

    def __init__(self, switch="on"):
        self.switch = switch
        self.calls = []

    async def get_state(self, entity_id):
        if entity_id == "input_boolean.ai_triggered_actions":
            return {"entity_id": entity_id, "state": self.switch, "attributes": {}}
        return {"entity_id": entity_id, "state": "on", "attributes": {}}

    async def call_service(self, domain, service, entity_id=None, data=None):
        self.calls.append((domain, service, entity_id, data))
        return []


def _down_with_hassil(client, mt, rest=None):
    from app.degraded.router import CommandRouter
    from app.tools.context import ToolContext
    from tests.test_hassil_tier import _adapter, _matcher

    _stop_probes(client)
    if rest is not None:
        ctx = ToolContext(settings=client.app.state.settings, rest=rest, ws=None)
        client.app.state.router = CommandRouter(ctx, TOOL_REGISTRY, None, client.app.state.llm_health)
    client.app.state.agent = FailingAgent()
    client.app.state.language = _adapter(mt)
    client.app.state.hassil = _matcher()
    client.app.state.enabled_tools = None
    client.app.state.llm_health.mark_down("refused")


def test_template_sentence_while_down_runs_the_action_without_the_agent():
    from tests.test_hassil_tier import MT, FakeMT

    mt = FakeMT([MT("Свет в спальне включён.", src="en")])
    rest = FakeRest()
    app = create_app(_hassil_settings())
    with TestClient(app) as client:
        _down_with_hassil(client, mt, rest)
        body = client.post("/api/chat", json={"message": "включи свет в спальне"}).json()

    assert rest.calls == [("script", "ai_action_lights_on", None, {"room": "bedroom"})]
    assert body["degraded"] is True
    assert body["language"] == "ru"
    assert body["reply"] == "Свет в спальне включён."


def test_template_sentence_while_down_replies_in_english_when_lang_mt_is_down():
    mt = DeadMT()
    rest = FakeRest()
    app = create_app(_hassil_settings())
    with TestClient(app) as client:
        _down_with_hassil(client, mt, rest)
        resp = client.post("/api/chat", json={"message": "включи свет в спальне"})

    assert resp.status_code == 200
    assert len(rest.calls) == 1
    assert mt.calls == 1
    body = resp.json()
    assert body["reply"].isascii()
    assert body["reply"]
    assert body["language"] == "en"
    assert body["reply_en"] is None


def test_stream_template_sentence_while_down_runs_the_action():
    from tests.test_hassil_tier import MT, FakeMT

    mt = FakeMT([MT("Свет в спальне включён.", src="en")])
    rest = FakeRest()
    app = create_app(_hassil_settings())
    with TestClient(app) as client:
        _down_with_hassil(client, mt, rest)
        resp = client.post("/api/chat/stream", json={"message": "включи свет в спальне"})

    events = _sse_events(resp.text)
    assert len(rest.calls) == 1
    assert events[-1]["type"] == "done"
    assert events[-1]["degraded"] is True
    assert events[-1]["reply"] == "Свет в спальне включён."


def test_template_sentence_while_down_respects_the_gate():
    from tests.test_hassil_tier import MT, FakeMT

    mt = FakeMT([MT("ИИ-действия выключены.", src="en")])
    rest = FakeRest(switch="off")
    app = create_app(_hassil_settings())
    with TestClient(app) as client:
        _down_with_hassil(client, mt, rest)
        body = client.post("/api/chat", json={"message": "включи свет в спальне"}).json()

    assert rest.calls == []
    assert body["degraded"] is True


def test_no_template_match_while_down_goes_to_the_router():
    from tests.test_hassil_tier import MT, FakeMT

    class Router:
        def __init__(self):
            self.seen = []

        async def handle(self, text, thread_id, english=None):
            self.seen.append((text, english))
            return Reply("Router reply.", "degraded")

        async def run_hassil(self, call, thread_id):
            raise AssertionError("no template matched")

    mt = FakeMT([MT("what is the weather like", src="ru"), MT("Ответ роутера.", src="en")])
    router = Router()
    app = create_app(_hassil_settings())
    with TestClient(app) as client:
        _down_with_hassil(client, mt)
        client.app.state.router = router
        body = client.post("/api/chat", json={"message": "какая сегодня погода на улице"}).json()

    assert router.seen == [("какая сегодня погода на улице", "what is the weather like")]
    assert body["reply"] == "Ответ роутера."
    assert body["reply_en"] == "Router reply."
    assert body["language"] == "ru"
    assert body["degraded"] is True


class _TextsRouter:
    def __init__(self):
        self.seen = []

    async def handle(self, text, thread_id, english=None):
        self.seen.append((text, english))
        return Reply("Router reply.", "degraded")

    async def run_hassil(self, call, thread_id):
        raise AssertionError("no template matched")


def _outage_with_translation(client, mt):
    from tests.test_hassil_tier import _adapter, _matcher

    _stop_probes(client)
    router = _TextsRouter()
    client.app.state.router = router
    client.app.state.agent = OutageAgent()
    client.app.state.language = _adapter(mt)
    client.app.state.hassil = _matcher()
    client.app.state.enabled_tools = None
    return router


def test_chat_outage_sends_the_router_both_texts():
    from tests.test_hassil_tier import MT, FakeMT

    mt = FakeMT([MT("what is the weather like", src="ru"), MT("Ответ роутера.", src="en")])
    app = create_app(_hassil_settings())
    with TestClient(app) as client:
        router = _outage_with_translation(client, mt)
        body = client.post("/api/chat", json={"message": "какая сегодня погода на улице"}).json()

    assert router.seen == [("какая сегодня погода на улице", "what is the weather like")]
    assert body["degraded"] is True
    assert body["reply"] == "Ответ роутера."


def test_stream_outage_sends_the_router_both_texts():
    from tests.test_hassil_tier import MT, FakeMT

    mt = FakeMT([MT("what is the weather like", src="ru"), MT("Ответ роутера.", src="en")])
    app = create_app(_hassil_settings())
    with TestClient(app) as client:
        router = _outage_with_translation(client, mt)
        resp = client.post("/api/chat/stream", json={"message": "какая сегодня погода на улице"})

    events = _sse_events(resp.text)
    assert router.seen == [("какая сегодня погода на улице", "what is the weather like")]
    assert events[-1]["type"] == "done"
    assert events[-1]["reply"] == "Ответ роутера."


def test_command_while_down_skips_hassil_and_lang_mt():
    mt = DeadMT()
    app = create_app(_hassil_settings())
    with TestClient(app) as client:
        _down_with_hassil(client, mt)
        body = client.post("/api/chat", json={"message": "/help"}).json()

    assert "/actions" in body["reply"]
    assert body["language"] == "en"
    assert mt.calls == 0


def test_agent_called_again_after_recovery():
    app = create_app(_settings())
    with TestClient(app) as client:
        _stop_probes(client)
        agent = CountingAgent()
        client.app.state.agent = agent
        client.app.state.llm_health.mark_down("refused")
        client.portal.call(client.app.state.llm_health.mark_up)
        body = client.post("/api/chat", json={"message": "hello"}).json()
        assert body["reply"] == "agent reply"
        assert body["degraded"] is False
        assert agent.calls == 1


def test_slash_command_never_reaches_agent():
    app = create_app(_settings())
    with TestClient(app) as client:
        _stop_probes(client)
        agent = CountingAgent()
        client.app.state.agent = agent
        body = client.post("/api/chat", json={"message": "/help"}).json()
        assert body["degraded"] is True
        assert "/actions" in body["reply"]
        assert agent.calls == 0


def test_router_crash_returns_offline_reply():
    class Exploding:
        async def handle(self, text, thread_id, english=None):
            raise RuntimeError("router bug")

    app = create_app(_settings())
    with TestClient(app) as client:
        _stop_probes(client)
        client.app.state.router = Exploding()
        resp = client.post("/api/chat", json={"message": "/help"})
        assert resp.status_code == 200
        assert "language model is offline" in resp.json()["reply"]


def test_stream_outage_ends_with_degraded_done():
    app = create_app(_settings())
    with TestClient(app) as client:
        _stop_probes(client)
        client.app.state.agent = OutageAgent()
        resp = client.post("/api/chat/stream", json={"message": "what's the temperature?"})
        events = _sse_events(resp.text)
        assert events[-1]["type"] == "done"
        assert events[-1]["degraded"] is True
        assert "language model is offline" in events[-1]["reply"]
        assert client.app.state.llm_health.state == "down"


def test_stream_slash_command():
    app = create_app(_settings())
    with TestClient(app) as client:
        _stop_probes(client)
        resp = client.post("/api/chat/stream", json={"message": "/help"})
        events = _sse_events(resp.text)
        assert events[-1]["type"] == "done"
        assert events[-1]["degraded"] is True
        assert "/actions" in events[-1]["reply"]


class ActedThenDiedAgent(OutageAgent):
    """The model called trigger_action (it ran), then the LLM went away."""

    async def aget_state(self, config):
        from types import SimpleNamespace

        from langchain_core.messages import HumanMessage, ToolMessage

        call = {"name": "trigger_action", "args": {"entity_id": "script.ai_open_garage_door"},
                "id": "c1"}
        return SimpleNamespace(values={"messages": [
            HumanMessage("open the garage door"),
            AIMessage(content="", tool_calls=[call]),
            ToolMessage(content='{"status":"ok"}', tool_call_id="c1", name="trigger_action"),
        ]})

    async def aupdate_state(self, config, values, as_node=None):
        return None


class RecordingRouter:
    def __init__(self):
        self.calls = []

    async def handle(self, text, thread_id, english=None):
        self.calls.append(text)
        raise AssertionError("router must not run after an action already ran")


def test_chat_outage_after_action_does_not_rerun_through_router():
    app = create_app(_settings())
    with TestClient(app) as client:
        _stop_probes(client)
        router = RecordingRouter()
        client.app.state.agent = ActedThenDiedAgent()
        client.app.state.router = router
        resp = client.post("/api/chat", json={"message": "open the garage door"})
        assert resp.status_code == 200
        body = resp.json()
        assert body["degraded"] is True
        assert "went offline before I could finish" in body["reply"]
        assert "language model is offline" in body["reply"]
        assert router.calls == []
        assert client.app.state.llm_health.state == "down"


def test_stream_outage_after_action_does_not_rerun_through_router():
    app = create_app(_settings())
    with TestClient(app) as client:
        _stop_probes(client)
        router = RecordingRouter()
        client.app.state.agent = ActedThenDiedAgent()
        client.app.state.router = router
        resp = client.post("/api/chat/stream", json={"message": "open the garage door"})
        events = _sse_events(resp.text)
        assert events[-1]["type"] == "done"
        assert "went offline before I could finish" in events[-1]["reply"]
        assert router.calls == []


def test_non_outage_agent_error_is_a_spoken_error_not_a_500():
    class Broken:
        async def ainvoke(self, payload, config=None):
            raise ValueError("model produced garbage")

        async def aget_state(self, config):
            raise AssertionError("no checkpointer in this fake")

    app = create_app(_settings())
    with TestClient(app, raise_server_exceptions=False) as client:
        _stop_probes(client)
        client.app.state.agent = Broken()
        resp = client.post("/api/chat", json={"message": "hello"})
        assert resp.status_code == 200
        body = resp.json()
        assert "something went wrong" in body["reply"]
        assert body["degraded"] is False
        assert client.app.state.llm_health.state != "down"


def test_non_outage_stream_error_ends_with_error_event():
    class Broken:
        async def astream(self, payload, config=None, stream_mode=None):
            yield (AIMessageChunk(content="Part"), {})
            raise ValueError("model produced garbage")

        async def aget_state(self, config):
            raise AssertionError("no checkpointer in this fake")

    app = create_app(_settings())
    with TestClient(app, raise_server_exceptions=False) as client:
        _stop_probes(client)
        client.app.state.agent = Broken()
        resp = client.post("/api/chat/stream", json={"message": "hello"})
        assert resp.status_code == 200
        events = _sse_events(resp.text)
        assert events[-1]["type"] == "error"
        assert "something went wrong" in events[-1]["message"]
        assert client.app.state.llm_health.state != "down"


def test_chat_busy_server_holds_the_llm_down():
    import time

    app = create_app(_settings())
    with TestClient(app) as client:
        _stop_probes(client)
        client.app.state.agent = BusyAgent()
        body = client.post("/api/chat", json={"message": "what's the temperature?"}).json()
        assert body["degraded"] is True
        assert client.app.state.llm_health._hold_until > time.time() + 100


def test_stream_busy_server_holds_the_llm_down():
    import time

    app = create_app(_settings())
    with TestClient(app) as client:
        _stop_probes(client)
        client.app.state.agent = BusyAgent()
        resp = client.post("/api/chat/stream", json={"message": "what's the temperature?"})
        assert _sse_events(resp.text)[-1]["degraded"] is True
        assert client.app.state.llm_health._hold_until > time.time() + 100


class ThinkingAgent:
    async def ainvoke(self, payload, config=None):
        return {"messages": [AIMessage(content="<think>check the sensor</think>It is 21 degrees.")]}


def test_chat_reply_never_carries_an_inline_think_block():
    app = create_app(_settings())
    with TestClient(app) as client:
        _stop_probes(client)
        client.app.state.agent = ThinkingAgent()
        body = client.post("/api/chat", json={"message": "how warm is it?"}).json()
        assert body["reply"] == "It is 21 degrees."
