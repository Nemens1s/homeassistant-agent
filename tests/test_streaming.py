import json

from langchain_core.messages import AIMessageChunk, ToolMessage
from langgraph.errors import GraphRecursionError

from app.agent.streaming import stream_events


class FakeAgent:
    def __init__(self, script):
        self._script = script

    async def astream(self, payload, config=None, stream_mode=None):
        assert stream_mode == "messages"
        for item in self._script:
            if isinstance(item, Exception):
                raise item
            yield item


async def _collect(agent):
    return [e async for e in stream_events(agent, "hi", "t1", 15)]


async def test_token_and_done_events():
    agent = FakeAgent([
        (AIMessageChunk(content="The "), {}),
        (AIMessageChunk(content="light is on."), {}),
    ])
    events = await _collect(agent)
    assert events[0] == {"type": "token", "text": "The "}
    assert events[-1] == {"type": "done", "reply": "The light is on."}


async def test_tool_call_and_result_events():
    chunk = AIMessageChunk(content="")
    chunk.tool_calls = [{"name": "get_entity_state",
                         "args": {"entity_id": "light.kitchen"}, "id": "c1"}]
    tool_msg = ToolMessage(content=json.dumps({"status": "ok", "data": {}}),
                           tool_call_id="c1", name="get_entity_state")
    agent = FakeAgent([(chunk, {}), (tool_msg, {}),
                       (AIMessageChunk(content="done"), {})])
    events = await _collect(agent)
    types = [e["type"] for e in events]
    assert types == ["tool_call", "tool_result", "token", "done"]
    assert events[0]["name"] == "get_entity_state"
    assert events[1]["status"] == "ok"


async def test_recursion_error_becomes_terminal_error_event():
    agent = FakeAgent([(AIMessageChunk(content="thinking"), {}),
                       GraphRecursionError("limit")])
    events = await _collect(agent)
    assert events[-1]["type"] == "error"
    assert "15" in events[-1]["message"]
    assert not any(e["type"] == "done" for e in events)


async def test_tool_result_error_status():
    tool_msg = ToolMessage(content=json.dumps({"status": "error",
                                               "error": {"code": "x", "message": "y"}}),
                           tool_call_id="c1", name="get_history")
    agent = FakeAgent([(tool_msg, {}), (AIMessageChunk(content="sorry"), {})])
    events = await _collect(agent)
    assert events[0] == {"type": "tool_result", "name": "get_history", "status": "error"}


async def test_stream_events_merges_extra_configurable():
    from app.agent.streaming import stream_events

    seen = {}

    class Agent:
        async def astream(self, payload, config=None, stream_mode=None):
            seen["config"] = config
            return
            yield

    async for _event in stream_events(
        Agent(), "hi", "t1", 5, extra_configurable={"gosling_language": "de"}
    ):
        pass
    assert seen["config"]["configurable"] == {"thread_id": "t1", "gosling_language": "de"}


async def test_outage_yields_llm_unavailable_instead_of_raising():
    import httpx

    agent = FakeAgent([(AIMessageChunk(content="Par"), {}), httpx.ConnectError("refused")])
    events = await _collect(agent)
    assert events[-1]["type"] == "llm_unavailable"
    assert "refused" in events[-1]["error"]
    assert events[-1]["hold_s"] is None


async def test_busy_server_outage_carries_the_hold():
    import httpx
    import openai

    request = httpx.Request("POST", "http://x/v1/chat/completions")
    busy = openai.InternalServerError(
        message="busy", response=httpx.Response(503, request=request), body=None,
    )
    agent = FakeAgent([busy])
    events = await _collect(agent)
    assert events[-1]["type"] == "llm_unavailable"
    assert events[-1]["hold_s"] == 60.0


async def test_non_outage_errors_still_raise():
    import pytest

    agent = FakeAgent([ValueError("bug")])
    with pytest.raises(ValueError):
        await _collect(agent)


def test_visible_reply_drops_an_inline_think_block():
    from langchain_core.messages import AIMessage

    from app.agent.streaming import visible_reply

    assert visible_reply(AIMessage(content="<think>plan the call</think>\n\nIt is 21 °C.")) == "It is 21 °C."


def test_visible_reply_drops_an_unclosed_think_block():
    from langchain_core.messages import AIMessage

    from app.agent.streaming import visible_reply

    assert visible_reply(AIMessage(content="Sure. <think>still reasoning when the budget ran out")) == "Sure."


def test_visible_reply_keeps_plain_text_and_reasoning_field_replies():
    from langchain_core.messages import AIMessage

    from app.agent.streaming import visible_reply

    assert visible_reply(AIMessage(content="snake_case 2 * 3")) == "snake_case 2 * 3"
    message = AIMessage(content="Done.", additional_kwargs={"reasoning_content": "why"})
    assert visible_reply(message) == "Done."
