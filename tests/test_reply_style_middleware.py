from langchain.agents.middleware import ModelRequest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.agent.middleware import reply_style_middleware as rsm
from app.agent.middleware.reply_style_middleware import SPOKEN_REPLY_LINE, ReplyStyleMiddleware
from app.agent.run_scope import CHANNEL_KEY, RunScope, scope_configurable, scope_from_config


def _model_request(messages):
    return ModelRequest(
        model=object(), messages=messages, system_message=None, tool_choice=None,
        tools=[], response_format=None, state={}, runtime=None,
    )


def _run(monkeypatch, channel, messages):
    monkeypatch.setattr(rsm, "scope_from_running_graph", lambda: RunScope(channel=channel))
    request = _model_request(messages)
    seen = []
    ReplyStyleMiddleware().wrap_model_call(request, lambda r: seen.append(r) or AIMessage("ok"))
    return request, seen[0]


def test_assist_appends_line_to_latest_user_turn(monkeypatch):
    original, sent = _run(monkeypatch, "assist", [HumanMessage("a"), AIMessage("b"), HumanMessage("c")])
    assert sent.messages[2].content == "c\n\n" + SPOKEN_REPLY_LINE
    assert sent.messages[0].content == "a"
    assert original.messages[2].content == "c"
    assert sent.model_settings == {}


def test_assist_keeps_line_after_tool_result(monkeypatch):
    call = AIMessage("", tool_calls=[{"name": "get_state", "args": {}, "id": "c1"}])
    messages = [HumanMessage("c"), call, ToolMessage("{}", tool_call_id="c1")]
    original, sent = _run(monkeypatch, "assist", messages)
    assert sent.messages[0].content == "c\n\n" + SPOKEN_REPLY_LINE
    assert sent.messages[2] is messages[2]


def test_ui_passes_through(monkeypatch):
    original, sent = _run(monkeypatch, "ui", [HumanMessage("hi")])
    assert sent is original


def test_event_run_passes_through(monkeypatch):
    original, sent = _run(monkeypatch, None, [HumanMessage("hi")])
    assert sent is original


def test_no_human_turn_passes_through(monkeypatch):
    original, sent = _run(monkeypatch, "assist", [AIMessage("b")])
    assert sent is original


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
