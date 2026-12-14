from langchain.agents.middleware import ModelRequest
from langchain_core.messages import AIMessage, HumanMessage

from app.agent.middleware.per_call_lines_middleware import PerCallLinesMiddleware
from app.agent.middleware.watched_entities import WatchedEntitiesContext


class FakeRest:
    def __init__(self, states, fail=False):
        self.states, self.fail, self.calls = states, fail, 0

    async def list_states(self):
        self.calls += 1
        if self.fail:
            raise RuntimeError("boom")
        result = []
        for eid, state in self.states.items():
            result.append({"entity_id": eid, "state": state,
                           "attributes": {"friendly_name": eid.split(".")[1].title()}})
        return result


def _req(messages):
    return ModelRequest(
        model=object(), messages=messages, system_message=None, tool_choice=None,
        tools=[], response_format=None, state={}, runtime=None,
    )


def _mw(rest, ids, **kwargs):
    return PerCallLinesMiddleware([WatchedEntitiesContext(rest, ids, **kwargs).context_block])


async def _run(mw, req):
    seen = {}

    async def handler(r):
        seen["req"] = r
        return AIMessage(content="ok")

    await mw.awrap_model_call(req, handler)
    return seen["req"]


async def test_appends_block_to_latest_human_only():
    rest = FakeRest({"vacuum.x": "docked"})
    mw = _mw(rest, ["vacuum.x"])
    old = HumanMessage("earlier")
    latest = HumanMessage("start cleaning when I leave")
    out = await _run(mw, _req([old, AIMessage("hi"), latest]))
    assert out.messages[0].content == "earlier"
    assert "<home_context>" in out.messages[-1].content
    assert 'vacuum.x "X" = docked' in out.messages[-1].content
    assert latest.content == "start cleaning when I leave"


async def test_block_comes_first_then_time_last():
    mw = _mw(FakeRest({"vacuum.x": "docked"}), ["vacuum.x"])
    out = await _run(mw, _req([HumanMessage("hi")]))
    content = out.messages[-1].content
    assert content.startswith("hi\n\n<home_context>\n")
    assert "</home_context>\n\nCurrent time: " in content


async def test_multimodal_turn_gets_block_as_text_part():
    mw = _mw(FakeRest({"vacuum.x": "docked"}), ["vacuum.x"])
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}
    original = [{"type": "text", "text": "what is this?"}, image]
    out = await _run(mw, _req([HumanMessage(content=original)]))
    parts = out.messages[-1].content
    assert parts[:2] == original
    assert parts[2]["type"] == "text"
    assert parts[2]["text"].startswith("<home_context>")
    assert parts[-1]["text"].startswith("Current time: ")
    assert len(original) == 2


async def test_over_cap_passes_through():
    ids = []
    for i in range(31):
        ids.append(f"sensor.s{i}")
    mw = _mw(FakeRest({}), ids, cap=30)
    out = await _run(mw, _req([HumanMessage("hi")]))
    assert "<home_context>" not in out.messages[-1].content


async def test_failed_state_read_still_lists_entity():
    mw = _mw(FakeRest({}, fail=True), ["vacuum.x"])
    out = await _run(mw, _req([HumanMessage("hi")]))
    assert "- vacuum.x\n" in out.messages[-1].content


async def test_all_failed_block_is_retried_after_retry_s_not_ttl():
    now = [0.0]
    rest = FakeRest({"vacuum.x": "docked"}, fail=True)
    ctx = WatchedEntitiesContext(rest, ["vacuum.x"], ttl_s=60, retry_s=5,
                                 clock=lambda: now[0])
    assert "- vacuum.x\n" in await ctx.context_block()
    rest.fail = False
    now[0] = 4.0
    assert "- vacuum.x\n" in await ctx.context_block()
    assert rest.calls == 1
    now[0] = 6.0
    assert 'vacuum.x "X" = docked' in await ctx.context_block()
    assert rest.calls == 2


async def test_missing_ids_warned_once(caplog):
    now = [0.0]
    rest = FakeRest({"vacuum.x": "docked"})
    ctx = WatchedEntitiesContext(rest, ["sensor.gone"], ttl_s=1, clock=lambda: now[0])
    await ctx.context_block()
    now[0] = 10.0
    await ctx.context_block()
    warnings = []
    for record in caplog.records:
        if "not found" in record.getMessage():
            warnings.append(record)
    assert len(warnings) == 1
    assert rest.calls == 2


async def test_missing_entity_listed_bare_and_block_cached():
    rest = FakeRest({"vacuum.x": "docked"})
    ctx = WatchedEntitiesContext(rest, ["vacuum.x", "sensor.gone"], ttl_s=60)
    block = await ctx.context_block()
    assert "- sensor.gone\n" in block
    await ctx.context_block()
    assert rest.calls == 1


async def test_cache_expires_after_ttl():
    now = [0.0]
    rest = FakeRest({"vacuum.x": "docked"})
    ctx = WatchedEntitiesContext(rest, ["vacuum.x"], ttl_s=20, clock=lambda: now[0])
    await ctx.context_block()
    now[0] = 21.0
    await ctx.context_block()
    assert rest.calls == 2


async def test_states_cached_within_ttl():
    rest = FakeRest({"vacuum.x": "docked"})
    mw = _mw(rest, ["vacuum.x"], ttl_s=60)
    await _run(mw, _req([HumanMessage("a")]))
    await _run(mw, _req([HumanMessage("b")]))
    assert rest.calls == 1


async def test_no_ids_passes_through():
    mw = _mw(FakeRest({}), [])
    out = await _run(mw, _req([HumanMessage("hi")]))
    assert "<home_context>" not in out.messages[-1].content


async def test_no_human_message_passes_through():
    rest = FakeRest({"vacuum.x": "docked"})
    mw = _mw(rest, ["vacuum.x"])
    out = await _run(mw, _req([AIMessage("hi")]))
    assert out.messages[-1].content == "hi"
    assert "<home_context>" not in out.system_prompt
    assert rest.calls == 0


def test_sync_wrap_passes_through_unchanged():
    rest = FakeRest({"vacuum.x": "docked"})
    mw = _mw(rest, ["vacuum.x"])
    req = _req([HumanMessage("hi")])
    seen = {}

    def handler(r):
        seen["req"] = r
        return AIMessage(content="ok")

    mw.wrap_model_call(req, handler)
    assert "<home_context>" not in seen["req"].messages[-1].content
    assert rest.calls == 0


async def test_context_block_lists_watched_states():
    ctx = WatchedEntitiesContext(FakeRest({"vacuum.x": "docked"}), ["vacuum.x"])
    block = await ctx.context_block()
    assert block.startswith("<home_context>")
    assert 'vacuum.x "X" = docked' in block


async def test_context_block_empty_when_nothing_to_attach():
    assert await WatchedEntitiesContext(FakeRest({}), []).context_block() == ""
    ids = []
    for i in range(31):
        ids.append(f"sensor.s{i}")
    assert await WatchedEntitiesContext(FakeRest({}), ids, cap=30).context_block() == ""


async def test_latest_human_copied_once_per_call(monkeypatch):
    copies = []
    original_copy = HumanMessage.model_copy

    def counting_copy(self, *args, **kwargs):
        copies.append(self)
        return original_copy(self, *args, **kwargs)

    monkeypatch.setattr(HumanMessage, "model_copy", counting_copy)
    mw = _mw(FakeRest({"vacuum.x": "docked"}), ["vacuum.x"])
    await _run(mw, _req([HumanMessage("hi")]))
    assert len(copies) == 1
