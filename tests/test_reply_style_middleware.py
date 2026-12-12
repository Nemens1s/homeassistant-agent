from langchain.agents import create_agent
from langchain.agents.middleware import ModelRequest
from langchain_core.tools import tool
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.agent.middleware import reply_style_middleware as rsm
from app.agent.middleware.reply_style_middleware import (
    SPOKEN_REPLY_LINE,
    VOICE_MAX_TOKENS,
    ReplyStyleMiddleware,
    voice_max_tokens,
)
from app.agent.run_scope import CHANNEL_KEY, RunScope, scope_configurable, scope_from_config
from app.config import Settings


def _settings(**overrides):
    values = {"llm_provider": "llamacpp", "num_predict": 512, "llm_thinking": False}
    values.update(overrides)
    return Settings(_env_file=None, **values)


def _model_request(messages):
    return ModelRequest(
        model=object(), messages=messages, system_message=None, tool_choice=None,
        tools=[], response_format=None, state={}, runtime=None,
    )


def _run(monkeypatch, channel, messages):
    monkeypatch.setattr(rsm, "scope_from_running_graph", lambda: RunScope(channel=channel))
    request = _model_request(messages)
    seen = []
    ReplyStyleMiddleware(_settings()).wrap_model_call(request, lambda r: seen.append(r) or AIMessage("ok"))
    return request, seen[0]


def _tool_round():
    call = AIMessage("", tool_calls=[{"name": "get_state", "args": {}, "id": "c1"}])
    return [HumanMessage("c"), call, ToolMessage("{}", tool_call_id="c1")]


def test_assist_appends_line_without_cap_on_first_call(monkeypatch):
    original, sent = _run(monkeypatch, "assist", [HumanMessage("a"), AIMessage("b"), HumanMessage("c")])
    assert sent.messages[2].content == "c\n\n" + SPOKEN_REPLY_LINE
    assert sent.messages[0].content == "a"
    assert sent.model_settings == {}
    assert original.messages[2].content == "c"


def test_assist_caps_tokens_after_tool_result(monkeypatch):
    original, sent = _run(monkeypatch, "assist", _tool_round())
    assert sent.messages[0].content == "c\n\n" + SPOKEN_REPLY_LINE
    assert sent.model_settings == {"max_tokens": VOICE_MAX_TOKENS}
    assert original.model_settings == {}


def test_assist_caps_even_without_human_turn(monkeypatch):
    messages = _tool_round()[1:]
    original, sent = _run(monkeypatch, "assist", messages)
    assert sent.messages == messages
    assert sent.model_settings == {"max_tokens": VOICE_MAX_TOKENS}


def test_ui_passes_through(monkeypatch):
    original, sent = _run(monkeypatch, "ui", [HumanMessage("hi")])
    assert sent is original


def test_event_run_passes_through(monkeypatch):
    original, sent = _run(monkeypatch, None, [HumanMessage("hi")])
    assert sent is original


def test_no_human_turn_passes_through(monkeypatch):
    original, sent = _run(monkeypatch, "assist", [AIMessage("b")])
    assert sent is original


def test_voice_budget_rules():
    assert voice_max_tokens(_settings()) == VOICE_MAX_TOKENS
    assert voice_max_tokens(_settings(num_predict=0)) == VOICE_MAX_TOKENS
    assert voice_max_tokens(_settings(num_predict=200)) is None
    assert voice_max_tokens(_settings(llm_thinking=True)) is None
    assert voice_max_tokens(_settings(llm_provider="openai")) is None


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


class _RecordingModel(FakeMessagesListChatModel):
    bound: list = []

    def bind_tools(self, tools, *, tool_choice=None, **kwargs):
        self.bound.append(kwargs)
        return self.bind(**kwargs)


async def _bound_settings(channel):
    @tool
    def get_state() -> str:
        """Read a state."""
        return "on"

    call = AIMessage("", tool_calls=[{"name": "get_state", "args": {}, "id": "c1"}])
    model = _RecordingModel(responses=[call, AIMessage("ok")], bound=[])
    agent = create_agent(model=model, tools=[get_state], middleware=[ReplyStyleMiddleware(_settings())])
    configurable = {"thread_id": "t"}
    configurable.update(scope_configurable("en", channel=channel))
    await agent.ainvoke({"messages": [HumanMessage("hi")]}, {"configurable": configurable})
    return model.bound


async def test_max_tokens_reaches_model_for_assist_only():
    bound = await _bound_settings("assist")
    assert "max_tokens" not in bound[0]
    assert bound[-1].get("max_tokens") == VOICE_MAX_TOKENS
    for kwargs in await _bound_settings("ui"):
        assert "max_tokens" not in kwargs
