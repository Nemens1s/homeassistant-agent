from datetime import datetime

import pytest

from langchain.agents.middleware import ModelRequest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from app.agent.middleware import per_call_lines_middleware as pcl
from app.agent.middleware.per_call_lines_middleware import (
    SPOKEN_REPLY_LINE,
    PerCallLinesMiddleware,
    append_to_latest_user_turn,
    build_lines,
    current_time_line,
    latest_human,
    request_context_line,
)
from app.agent.run_scope import RequestFacts, RunScope

_AREA = RequestFacts(area_id="living_room", area_name="Living Room")
_PERSON = RequestFacts(person_name="Alice", person_entity_id="person.alice")
_BOTH = RequestFacts("living_room", "Living Room", "Alice", "person.alice")


def _model_request(messages, system_message=None):
    return ModelRequest(
        model=object(), messages=messages, system_message=system_message, tool_choice=None,
        tools=[], response_format=None, state={}, runtime=None,
    )


def _run(monkeypatch, scope, messages, system_message=None):
    monkeypatch.setattr(pcl, "scope_from_running_graph", lambda: scope)
    request = _model_request(messages, system_message)
    seen = []

    def handler(r):
        seen.append(r)
        return AIMessage("ok")

    PerCallLinesMiddleware().wrap_model_call(request, handler)
    return request, seen[0]


def _with_time(messages):
    return append_to_latest_user_turn(messages, [current_time_line()])


def test_line_area_and_person():
    assert request_context_line(_BOTH) == (
        'Request context: the request came from a device in area "Living Room" '
        "(area_id: living_room); speaker: Alice (person.alice). "
        "If the user names a room, use that room instead."
    )


def test_line_area_only():
    assert request_context_line(_AREA) == (
        'Request context: the request came from a device in area "Living Room" '
        "(area_id: living_room). If the user names a room, use that room instead."
    )


def test_line_person_only():
    assert request_context_line(_PERSON) == "Request context: speaker: Alice (person.alice)."


def test_line_empty_is_none():
    assert request_context_line(RequestFacts()) is None


def test_appends_line_without_mutating_original():
    msgs = [HumanMessage("dim the lights to 15%")]
    result = append_to_latest_user_turn(msgs, ["X"])
    assert msgs[0].content == "dim the lights to 15%"
    assert result[0].content == "dim the lights to 15%\n\nX"


def test_line_only_on_latest_user_turn():
    msgs = [HumanMessage("a"), AIMessage("b"), HumanMessage("c")]
    result = append_to_latest_user_turn(msgs, ["X"])
    assert result[0].content == "a"
    assert result[1].content == "b"
    assert result[2].content == "c\n\nX"


def test_no_user_turn_is_none():
    assert append_to_latest_user_turn([AIMessage("b")], ["X"]) is None


def test_current_time_goes_on_latest_human_only():
    old = HumanMessage("earlier")
    latest = HumanMessage("what time is it?")
    out = _with_time([old, AIMessage("hi"), latest, AIMessage("", tool_calls=[])])
    assert out[0].content == "earlier"
    assert out[2].content.startswith("what time is it?\n\nCurrent time: ")
    assert f"Current time: {datetime.now().year}-" in out[2].content
    assert latest.content == "what time is it?"


def test_current_time_is_minute_precision():
    out = _with_time([HumanMessage("hi")])
    stamp = out[0].content.split("Current time: ")[1].split(" ")[0]
    assert stamp.count(":") == 2


def test_current_time_multimodal_adds_text_part():
    out = _with_time([HumanMessage([{"type": "text", "text": "look"}])])
    assert out[0].content[-1]["text"].startswith("Current time: ")


def test_multimodal_gets_one_text_part_per_line():
    out = append_to_latest_user_turn([HumanMessage([{"type": "text", "text": "look"}])], ["A", "B"])
    assert out[0].content[1:] == [{"type": "text", "text": "A"}, {"type": "text", "text": "B"}]


def test_current_time_without_human_falls_back_to_system(monkeypatch):
    _, sent = _run(monkeypatch, RunScope(), [AIMessage("only ai")], SystemMessage("Base."))
    assert sent.system_message.content.startswith("Base.\n\nCurrent time: ")
    assert sent.messages[0].content == "only ai"


def test_fallback_carries_only_the_time(monkeypatch):
    scope = RunScope(request=_BOTH, channel="assist")
    _, sent = _run(monkeypatch, scope, [AIMessage("only ai")], SystemMessage("Base."))
    assert sent.system_message.content.startswith("Base.\n\nCurrent time: ")
    assert "Request context" not in sent.system_message.content
    assert SPOKEN_REPLY_LINE not in sent.system_message.content


def test_str_lines_are_rejected():
    with pytest.raises(TypeError):
        append_to_latest_user_turn([HumanMessage("hi")], "X")


def test_no_facts_ui_channel_adds_only_time(monkeypatch):
    original, sent = _run(monkeypatch, RunScope(channel="ui"), [HumanMessage("hi")])
    assert sent.messages[0].content.startswith("hi\n\nCurrent time: ")
    assert "Request context" not in sent.messages[0].content
    assert SPOKEN_REPLY_LINE not in sent.messages[0].content
    assert original.messages[0].content == "hi"


def test_event_run_has_no_reply_style(monkeypatch):
    _, sent = _run(monkeypatch, RunScope(channel=None), [HumanMessage("hi")])
    assert SPOKEN_REPLY_LINE not in sent.messages[0].content


def test_all_lines_in_order_with_time_last(monkeypatch):
    scope = RunScope(request=_BOTH, channel="assist")
    original, sent = _run(monkeypatch, scope, [HumanMessage("a"), AIMessage("b"), HumanMessage("c")])
    expected = "c\n\n" + request_context_line(_BOTH) + "\n\n" + SPOKEN_REPLY_LINE + "\n\nCurrent time: "
    assert sent.messages[2].content.startswith(expected)
    assert sent.messages[2].content.rsplit("\n\n", 1)[1].startswith("Current time: ")
    assert sent.messages[0].content == "a"
    assert original.messages[2].content == "c"
    assert sent.model_settings == {}


def test_assist_keeps_lines_after_tool_result(monkeypatch):
    call = AIMessage("", tool_calls=[{"name": "get_state", "args": {}, "id": "c1"}])
    messages = [HumanMessage("c"), call, ToolMessage("{}", tool_call_id="c1")]
    _, sent = _run(monkeypatch, RunScope(channel="assist"), messages)
    assert sent.messages[0].content.startswith("c\n\n" + SPOKEN_REPLY_LINE + "\n\nCurrent time: ")
    assert sent.messages[2] is messages[2]


def test_only_latest_human_message_is_copied(monkeypatch):
    messages = [HumanMessage("a"), AIMessage("b"), HumanMessage("c")]
    _, sent = _run(monkeypatch, RunScope(request=_AREA, channel="assist"), messages)
    assert sent.messages[0] is messages[0]
    assert sent.messages[1] is messages[1]
    assert sent.messages[2] is not messages[2]


async def test_async_appends_request_context(monkeypatch):
    facts = RequestFacts("bedroom", "Bedroom", None, None)
    monkeypatch.setattr(pcl, "scope_from_running_graph", lambda: RunScope(request=facts))
    seen = []

    async def handler(r):
        seen.append(r)
        return AIMessage("ok")

    await PerCallLinesMiddleware().awrap_model_call(_model_request([HumanMessage("hi")]), handler)
    assert seen[0].messages[0].content.startswith("hi\n\nRequest context: ")
    assert '"Bedroom" (area_id: bedroom)' in seen[0].messages[0].content


def test_latest_human_finds_latest_user_turn():
    first, last = HumanMessage("a"), HumanMessage("b")
    messages = [first, AIMessage("x"), last, ToolMessage("r", tool_call_id="1")]
    assert latest_human(messages) == (2, last)
    assert latest_human([AIMessage("x")]) is None


async def test_build_lines_puts_providers_first_in_order():
    async def one():
        return "one"

    async def empty():
        return ""

    async def two():
        return "two"

    lines = await build_lines([HumanMessage("hi")], RunScope(), "T", [one, empty, two])
    assert lines == ["one", "two", "T"]


async def test_build_lines_skips_providers_without_user_turn():
    calls = []

    async def provider():
        calls.append(1)
        return "block"

    assert await build_lines([AIMessage("x")], RunScope(), "T", [provider]) == ["T"]
    assert calls == []
