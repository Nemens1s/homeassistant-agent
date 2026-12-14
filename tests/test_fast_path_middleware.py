import json
import pytest
from types import SimpleNamespace
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.fast_path.backend import Decision, FakeBackend
from app.agent.middleware.fast_path_middleware import FastPathMiddleware
from app.telemetry.conventions import FASTPATH_PREFIX
from app.needle.menu import Menu, MenuItem

_MENU = Menu(items=(MenuItem("automation.ai_action_night", "Night", "goodnight"),), signature="s")

_MENU_WITH_REQUIRED = Menu(
    items=(
        MenuItem(
            "script.ai_action_set_brightness",
            "Set Brightness",
            "Set room brightness",
            parameters={
                "type": "object",
                "properties": {
                    "room": {"type": "string", "enum": ["living_room"]},
                    "percentage": {"type": "integer", "minimum": 1, "maximum": 100},
                },
                "required": ["room", "percentage"],
            },
        ),
    ),
    signature="s2",
)

class _FakeMenu:
    def __init__(self, menu): self._m = menu
    async def get(self): return self._m

def _request(messages, tools=None):
    return SimpleNamespace(messages=messages, tools=tools or [], runtime=None)

async def _fail_handler(request):
    raise AssertionError("handler must not be called")

@pytest.mark.asyncio
async def test_hit_returns_synthetic_tool_call():
    mw = FastPathMiddleware(FakeBackend(Decision("automation.ai_action_night", 0.9)),
                            _FakeMenu(_MENU), threshold=0.0)
    resp = await mw.awrap_model_call(_request([HumanMessage("goodnight")]), _fail_handler)
    assert isinstance(resp, AIMessage)
    assert resp.response_metadata == {"model_name": "fake", "fast_path": True}
    assert len(resp.tool_calls) == 1
    tc = resp.tool_calls[0]
    assert tc["name"] == "trigger_action"
    assert tc["args"] == {"entity_id": "automation.ai_action_night", "params": {}}
    assert tc["id"].startswith(FASTPATH_PREFIX)

@pytest.mark.asyncio
async def test_synthetic_call_includes_params():
    from app.agent.middleware.fast_path_middleware import FastPathMiddleware

    class _Backend:
        name = "fake"

    mw = FastPathMiddleware(backend=_Backend(), menu_provider=None, threshold=0.0)
    msg = mw._synthetic_call("script.ai_action_lights_on", {"room": "living_room"})
    call = msg.tool_calls[0]
    assert call["name"] == "trigger_action"
    assert call["args"] == {"entity_id": "script.ai_action_lights_on",
                            "params": {"room": "living_room"}}

@pytest.mark.asyncio
async def test_miss_calls_handler():
    mw = FastPathMiddleware(FakeBackend(Decision(None, 0.0)), _FakeMenu(_MENU), threshold=0.5)
    called = {}
    async def handler(request):
        called["yes"] = True
        return AIMessage("llm reply")
    resp = await mw.awrap_model_call(_request([HumanMessage("what's the weather")]), handler)
    assert called == {"yes": True}
    assert resp.content == "llm reply"

@pytest.mark.asyncio
async def test_step_after_fastpath_tool_returns_templated_reply():
    mw = FastPathMiddleware(FakeBackend(), _FakeMenu(_MENU), threshold=0.0)
    call_id = FASTPATH_PREFIX + "abc"
    ok = json.dumps({"status": "ok"})
    ai_msg = AIMessage(
        content="",
        tool_calls=[{"name": "trigger_action",
                     "args": {"entity_id": "automation.ai_action_night", "params": {}},
                     "id": call_id}],
        additional_kwargs={"fastpath_name": "Night"},
    )
    tm = ToolMessage(content=ok, tool_call_id=call_id, name="trigger_action")
    resp = await mw.awrap_model_call(_request([HumanMessage("x"), ai_msg, tm]), _fail_handler)
    assert isinstance(resp, AIMessage)
    assert "Night" in resp.content
    assert "automation.ai_action_night" not in resp.content


@pytest.mark.asyncio
async def test_fastpath_full_round_trip_never_leaks_raw_entity_id():
    """Classify -> synthetic call -> tool result -> reply, end to end. The
    reply must use the menu item's friendly name, never the raw entity_id."""
    mw = FastPathMiddleware(FakeBackend(Decision("automation.ai_action_night", 0.9)),
                            _FakeMenu(_MENU), threshold=0.0)
    synthetic = await mw.awrap_model_call(_request([HumanMessage("goodnight")]), _fail_handler)
    assert synthetic.additional_kwargs.get("fastpath_name") == "Night"

    call_id = synthetic.tool_calls[0]["id"]
    tm = ToolMessage(content=json.dumps({"status": "ok"}), tool_call_id=call_id,
                      name="trigger_action")
    resp = await mw.awrap_model_call(
        _request([HumanMessage("goodnight"), synthetic, tm]), _fail_handler
    )
    assert "Night" in resp.content
    assert "automation.ai_action_night" not in resp.content

@pytest.mark.asyncio
async def test_mid_loop_tool_message_falls_through():
    mw = FastPathMiddleware(FakeBackend(Decision("automation.ai_action_night", 0.9)),
                            _FakeMenu(_MENU), threshold=0.0)
    called = {}
    async def handler(request):
        called["yes"] = True
        return AIMessage("continue")
    tm = ToolMessage(content="{}", tool_call_id="call_normal_123", name="get_weather")
    await mw.awrap_model_call(_request([HumanMessage("x"), AIMessage("t"), tm]), handler)
    assert called == {"yes": True}

@pytest.mark.asyncio
async def test_empty_menu_falls_through():
    mw = FastPathMiddleware(FakeBackend(Decision("automation.ai_action_night", 0.9)),
                            _FakeMenu(Menu(items=(), signature="")), threshold=0.0)
    called = {}
    async def handler(request):
        called["yes"] = True
        return AIMessage("llm")
    await mw.awrap_model_call(_request([HumanMessage("goodnight")]), handler)
    assert called == {"yes": True}

@pytest.mark.asyncio
async def test_backend_error_falls_through():
    class Boom:
        name = "boom"
        async def classify(self, message, menu): raise RuntimeError("down")
    mw = FastPathMiddleware(Boom(), _FakeMenu(_MENU), threshold=0.0)
    called = {}
    async def handler(request):
        called["yes"] = True
        return AIMessage("llm")
    await mw.awrap_model_call(_request([HumanMessage("goodnight")]), handler)
    assert called == {"yes": True}

@pytest.mark.asyncio
async def test_opt_out_flag_falls_through():
    mw = FastPathMiddleware(FakeBackend(Decision("automation.ai_action_night", 0.9)),
                            _FakeMenu(_MENU), threshold=0.0)
    req = SimpleNamespace(messages=[HumanMessage("goodnight")], tools=[],
                          runtime=SimpleNamespace(context={"fast_path": False}))
    called = {}
    async def handler(request):
        called["yes"] = True
        return AIMessage("llm")
    await mw.awrap_model_call(req, handler)
    assert called == {"yes": True}


@pytest.mark.asyncio
async def test_params_included_in_reply_text():
    """Params from the synthetic call appear in the plain-text reply so the LLM can see them."""
    mw = FastPathMiddleware(FakeBackend(), _FakeMenu(_MENU), threshold=0.0)
    call_id = FASTPATH_PREFIX + "abc"
    ok = json.dumps({"status": "ok"})
    ai_msg = AIMessage(
        content="",
        tool_calls=[{"name": "trigger_action",
                     "args": {"entity_id": "script.ai_action_set_brightness",
                              "params": {"room": "living_room", "percentage": 20}},
                     "id": call_id}],
    )
    tm = ToolMessage(content=ok, tool_call_id=call_id, name="trigger_action")
    resp = await mw.awrap_model_call(_request([HumanMessage("x"), ai_msg, tm]), _fail_handler)
    assert resp.content == "Ran Set Brightness, Living Room, 20."


@pytest.mark.asyncio
async def test_missing_required_params_falls_through_to_llm():
    """When the fast-path decision lacks required params the LLM must handle it."""
    decision = Decision("script.ai_action_set_brightness", 0.95, arguments={})
    mw = FastPathMiddleware(
        FakeBackend(decision),
        _FakeMenu(_MENU_WITH_REQUIRED),
        threshold=0.0,
    )
    called = {}
    async def handler(request):
        called["yes"] = True
        return AIMessage("llm reply")
    resp = await mw.awrap_model_call(
        _request([HumanMessage("make lights a bit less bright")]), handler
    )
    assert called == {"yes": True}
    assert resp.content == "llm reply"


@pytest.mark.asyncio
async def test_all_required_params_present_triggers():
    """When the decision supplies all required params the fast path still fires."""
    decision = Decision(
        "script.ai_action_set_brightness", 0.95,
        arguments={"room": "living_room", "percentage": 20},
    )
    mw = FastPathMiddleware(
        FakeBackend(decision),
        _FakeMenu(_MENU_WITH_REQUIRED),
        threshold=0.0,
    )
    resp = await mw.awrap_model_call(
        _request([HumanMessage("set brightness to 20 in living room")]), _fail_handler
    )
    assert isinstance(resp, AIMessage)
    tc = resp.tool_calls[0]
    assert tc["args"]["params"] == {"room": "living_room", "percentage": 20}


@pytest.mark.asyncio
async def test_no_required_field_in_schema_triggers_without_args():
    """A script with no required params still triggers even if arguments is empty."""
    menu = Menu(
        items=(
            MenuItem(
                "script.ai_action_lights_on",
                "Lights On",
                "Turn lights on",
                parameters={"type": "object", "properties": {}},
            ),
        ),
        signature="s3",
    )
    decision = Decision("script.ai_action_lights_on", 0.9, arguments={})
    mw = FastPathMiddleware(FakeBackend(decision), _FakeMenu(menu), threshold=0.0)
    resp = await mw.awrap_model_call(_request([HumanMessage("lights on")]), _fail_handler)
    assert isinstance(resp, AIMessage)
    assert resp.tool_calls[0]["args"]["entity_id"] == "script.ai_action_lights_on"


from app.agent.middleware.fast_path_middleware import has_deferral_cue


@pytest.mark.parametrize("text", [
    "Once the vacuum starts, stop it",
    "when we get home remind me to cook",
    "Remind me to call mum",
    "turn off the lights in 20 minutes",
    "at 18:00 turn on the lights",
    "send the vacuum to the kitchen tomorrow",
])
def test_deferral_cues(text):
    assert has_deferral_cue(text)


@pytest.mark.parametrize("text", [
    "turn on the lights",
    "stop the vacuum",
    "goodnight",
    "set the living room brightness to 40",
])
def test_immediate_requests_have_no_cue(text):
    assert not has_deferral_cue(text)


@pytest.mark.asyncio
async def test_deferred_request_falls_through_to_llm():
    menu = Menu(
        items=(MenuItem("script.ai_action_stop_vacuum", "Stop Vacuum", "stop the vacuum"),),
        signature="v",
    )
    mw = FastPathMiddleware(
        FakeBackend(Decision("script.ai_action_stop_vacuum", 0.99)), _FakeMenu(menu), threshold=0.0
    )
    called = {}

    async def handler(request):
        called["yes"] = True
        return AIMessage("saving a note")

    resp = await mw.awrap_model_call(
        _request([HumanMessage("Once the vacuum starts, stop it")]), handler
    )
    assert called == {"yes": True}
    assert resp.content == "saving a note"


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["What's in my living room", "where is the vacuum?"])
async def test_question_falls_through_without_classifying(text):
    backend = FakeBackend(Decision("script.ai_action_lights_on", 0.99))
    menu = Menu(items=(MenuItem("script.ai_action_lights_on", "Lights On", "lights on"),),
                signature="v")
    mw = FastPathMiddleware(backend, _FakeMenu(menu), threshold=0.0)

    async def handler(request):
        return AIMessage("an answer")

    resp = await mw.awrap_model_call(_request([HumanMessage(text)]), handler)
    assert resp.content == "an answer"


@pytest.mark.asyncio
async def test_command_with_stt_question_mark_still_classifies():
    menu = Menu(items=(MenuItem("script.ai_action_lights_on", "Lights On", "lights on"),),
                signature="v")
    mw = FastPathMiddleware(FakeBackend(Decision("script.ai_action_lights_on", 0.99)),
                            _FakeMenu(menu), threshold=0.0)

    async def handler(request):
        return AIMessage("an answer")

    resp = await mw.awrap_model_call(_request([HumanMessage("lights on in the living room?")]), handler)
    assert resp.tool_calls[0]["args"]["entity_id"] == "script.ai_action_lights_on"


@pytest.mark.asyncio
async def test_skips_classification_while_fast_path_down():
    from app.health import ServiceHealth

    class _Counting:
        name = "counting"

        def __init__(self):
            self.calls = 0

        async def classify(self, message, menu):
            self.calls += 1
            return Decision("automation.ai_action_night", 0.9)

    async def _probe():
        return False

    backend = _Counting()
    health = ServiceHealth("fast_path", _probe)
    health.mark_down("off")
    mw = FastPathMiddleware(backend, _FakeMenu(_MENU), threshold=0.0, health=health)

    async def handler(request):
        return AIMessage("llm reply")

    resp = await mw.awrap_model_call(_request([HumanMessage("goodnight")]), handler)
    assert resp.content == "llm reply"
    assert backend.calls == 0


@pytest.mark.asyncio
async def test_connection_error_marks_fast_path_down():
    import httpx
    from app.health import DOWN, ServiceHealth

    class _Refused:
        name = "refused"
        async def classify(self, message, menu):
            raise httpx.ConnectError("refused")

    async def _probe():
        return True

    health = ServiceHealth("fast_path", _probe)
    mw = FastPathMiddleware(_Refused(), _FakeMenu(_MENU), threshold=0.0, health=health)

    async def handler(request):
        return AIMessage("llm reply")

    resp = await mw.awrap_model_call(_request([HumanMessage("goodnight")]), handler)
    assert resp.content == "llm reply"
    assert health.state == DOWN


@pytest.mark.asyncio
async def test_menu_fetch_error_does_not_mark_fast_path_down():
    import httpx
    from app.health import DOWN, ServiceHealth

    class _BrokenMenu:
        async def get(self):
            raise httpx.ConnectError("HA refused")

    async def _probe():
        return True

    health = ServiceHealth("fast_path", _probe)
    mw = FastPathMiddleware(FakeBackend(), _BrokenMenu(), threshold=0.0, health=health)

    async def handler(request):
        return AIMessage("llm reply")

    resp = await mw.awrap_model_call(_request([HumanMessage("goodnight")]), handler)
    assert resp.content == "llm reply"
    assert health.state != DOWN



from opentelemetry.sdk.trace import TracerProvider  # noqa: E402
from opentelemetry.sdk.trace.export import SimpleSpanProcessor  # noqa: E402
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter  # noqa: E402

from app.agent.middleware import fast_path_middleware as fpm  # noqa: E402
from app.agent.run_scope import RequestFacts, RunScope  # noqa: E402

_ROOM_MENU = Menu(
    items=(
        MenuItem(
            "script.ai_action_set_brightness",
            "Set Brightness",
            "Set room brightness",
            parameters={
                "type": "object",
                "properties": {
                    "room": {"type": "string", "enum": ["living_room", "bedroom"]},
                    "percentage": {"type": "integer", "minimum": 1, "maximum": 100},
                },
                "required": ["room", "percentage"],
            },
        ),
    ),
    signature="s3",
)

_INVENTED = Decision("script.ai_action_set_brightness", 0.9, {"room": "living_room", "percentage": 15})


class _AreaWs:
    def __init__(self, fail=False):
        self.fail = fail

    async def request_cached(self, msg_type, ttl=60.0):
        if self.fail:
            raise RuntimeError("ws down")
        assert msg_type == "config/area_registry/list"
        return [
            {"area_id": "living_room", "name": "Living Room"},
            {"area_id": "bedroom", "name": "Bedroom"},
            {"area_id": "hall", "name": "Hall"},
        ]


class _RecordingBackend:
    name = "fake"

    def __init__(self, decision):
        self.decision = decision
        self.messages = []

    async def classify(self, message, menu):
        self.messages.append(message)
        return self.decision


def _satellite(monkeypatch, area_id):
    scope = RunScope()
    if area_id is not None:
        scope = RunScope(request=RequestFacts(area_id=area_id, area_name=area_id.title()))
    monkeypatch.setattr(fpm, "scope_from_running_graph", lambda: scope)


async def _run(text, ws=None, tracer=None, backend=None):
    mw = FastPathMiddleware(backend or FakeBackend(_INVENTED), _FakeMenu(_ROOM_MENU),
                            threshold=0.0, tracer=tracer, ws=ws)
    fallback = AIMessage("llm")

    async def handler(request):
        return fallback

    resp = await mw.awrap_model_call(_request([HumanMessage(text)]), handler)
    return resp, fallback


async def test_satellite_area_overrides_invented_room(monkeypatch):
    _satellite(monkeypatch, "bedroom")
    resp, _ = await _run("dim the lights to 15%", ws=_AreaWs())
    assert resp.tool_calls[0]["args"]["params"] == {"room": "bedroom", "percentage": 15}


async def test_named_room_wins(monkeypatch):
    _satellite(monkeypatch, "bedroom")
    resp, _ = await _run("dim the living room lights to 15%", ws=_AreaWs())
    assert resp.tool_calls[0]["args"]["params"]["room"] == "living_room"


async def test_no_satellite_area_leaves_call_untouched(monkeypatch):
    _satellite(monkeypatch, None)
    resp, _ = await _run("dim the lights to 15%", ws=_AreaWs())
    assert resp.tool_calls[0]["args"]["params"]["room"] == "living_room"


async def test_unsupported_satellite_area_falls_through(monkeypatch):
    _satellite(monkeypatch, "hall")
    resp, fallback = await _run("dim the lights to 15%", ws=_AreaWs())
    assert resp is fallback


async def test_area_registry_error_leaves_call_untouched(monkeypatch):
    _satellite(monkeypatch, "bedroom")
    resp, _ = await _run("dim the lights to 15%", ws=_AreaWs(fail=True))
    assert resp.tool_calls[0]["args"]["params"]["room"] == "living_room"


async def test_room_override_recorded_on_span(monkeypatch):
    _satellite(monkeypatch, "bedroom")
    exp = InMemorySpanExporter()
    tp = TracerProvider()
    tp.add_span_processor(SimpleSpanProcessor(exp))
    await _run("dim the lights to 15%", ws=_AreaWs(), tracer=tp.get_tracer("test"))
    span = [s for s in exp.get_finished_spans() if s.name == "fast_path.classify"][0]
    assert span.attributes["gosling.fast_path.room_override"] == "overridden"


async def test_classifier_sees_raw_utterance(monkeypatch):
    _satellite(monkeypatch, "bedroom")
    backend = _RecordingBackend(_INVENTED)
    await _run("dim the lights to 15%", ws=_AreaWs(), backend=backend)
    assert backend.messages == ["dim the lights to 15%"]


async def test_reconnecting_ws_is_not_waited_on(monkeypatch):
    _satellite(monkeypatch, "bedroom")
    ws = _AreaWs(fail=True)
    ws.connected = False
    calls = []
    original = ws.request_cached

    async def spy(msg_type, ttl=60.0):
        calls.append(msg_type)
        return await original(msg_type, ttl)

    ws.request_cached = spy
    resp, _ = await _run("dim the lights to 15%", ws=ws)
    assert resp.tool_calls[0]["args"]["params"]["room"] == "living_room"
    assert calls == []
