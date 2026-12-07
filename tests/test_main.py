import json

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage
from langgraph.errors import GraphRecursionError

from app.config import Settings
from app.main import create_app


def _settings():
    # Nothing listens on these ports: lifespan must degrade, not crash.
    return Settings(
        _env_file=None,
        ha_base_url="http://127.0.0.1:59999",
        ha_token="t",
        llm_url="http://127.0.0.1:59998",
        ws_connect_timeout=0.5,
        clock_entity="sensor.europe_tallinn",
    )


class FakeAgent:
    async def ainvoke(self, payload, config=None):
        return {"messages": [AIMessage(content="hi there")]}


class FakeAgentRecursion:
    async def ainvoke(self, payload, config=None):
        raise GraphRecursionError("Recursion limit reached")


def test_health_degraded_without_backends():
    app = create_app(_settings())
    with TestClient(app) as client:
        resp = client.get("/api/health")
    body = resp.json()
    assert resp.status_code == 200
    assert body["status"] == "degraded"
    assert body["ha"] is False
    assert body["llm"] is False
    assert body["websocket"] is False


def test_prompt_endpoint_returns_code_owned_prompt():
    app = create_app(_settings())
    with TestClient(app) as client:
        resp = client.get("/api/prompt")
    assert resp.status_code == 200
    body = resp.json()
    assert body["prompt"].startswith("You are an assistant for this Home Assistant instance.")


def test_chat_returns_agent_reply():
    app = create_app(_settings())
    with TestClient(app) as client:
        client.app.state.agent = FakeAgent()
        resp = client.post("/api/chat", json={"message": "hello"})
    assert resp.status_code == 200
    assert resp.json()["reply"] == "hi there"


def test_chat_returns_graceful_reply_on_recursion_limit():
    app = create_app(_settings())
    with TestClient(app) as client:
        client.app.state.agent = FakeAgentRecursion()
        resp = client.post("/api/chat", json={"message": "hello"})
    assert resp.status_code == 200
    assert "stopped after" in resp.json()["reply"]


def test_frontend_served_at_root():
    app = create_app(_settings())
    with TestClient(app) as client:
        resp = client.get("/")
    assert resp.status_code == 200
    assert "html" in resp.headers["content-type"]


def test_hidden_command_chips_stay_hidden():
    # `.command-chips { display: flex }` beats the UA `[hidden]` rule, so the
    # chips need their own [hidden] rule or they are always visible.
    from pathlib import Path

    css = (Path(__file__).parent.parent / "frontend" / "style.css").read_text()
    compact = "".join(css.split())
    assert ".command-chips[hidden]{display:none;}" in compact


def test_lifespan_wires_audit_and_write_domains(monkeypatch, tmp_path):
    captured = {}

    def fake_build_agent(settings, ctx, checkpointer=None, fast_path=None, telemetry=None, enabled=None, fast_path_health=None):
        captured["audit"] = ctx.audit
        captured["rest"] = ctx.rest
        class A:
            async def ainvoke(self, *a, **k):
                return {"messages": []}
        return A()

    from app import main as main_mod
    monkeypatch.setattr(main_mod, "build_agent", fake_build_agent)
    settings = _settings()
    settings.allow_actions = True
    settings.audit_db_path = str(tmp_path / "a.db")
    app = create_app(settings)
    with TestClient(app):
        pass
    assert captured["audit"] is not None
    assert captured["rest"]._allowed_write_domains == ("automation", "script")


def test_lifespan_wires_durable_checkpointer(monkeypatch, tmp_path):
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    captured = {}

    def fake_build_agent(settings, ctx, checkpointer=None, fast_path=None, telemetry=None, enabled=None, fast_path_health=None):
        captured["checkpointer"] = checkpointer
        class A:
            async def ainvoke(self, *a, **k):
                return {"messages": []}
        return A()

    from app import main as main_mod
    monkeypatch.setattr(main_mod, "build_agent", fake_build_agent)
    settings = _settings()
    db = tmp_path / "checkpoints.sqlite"
    settings.checkpoint_db_path = str(db)
    app = create_app(settings)
    with TestClient(app):
        pass
    assert isinstance(captured["checkpointer"], AsyncSqliteSaver)


def _parse_sse(text):
    return [json.loads(line[len("data: "):])
            for line in text.splitlines() if line.startswith("data: ")]


class FakeStreamAgent:
    async def astream(self, payload, config=None, stream_mode=None):
        from langchain_core.messages import AIMessageChunk
        yield AIMessageChunk(content="hel"), {}
        yield AIMessageChunk(content="lo"), {}


def test_chat_stream_emits_protocol_events():
    app = create_app(_settings())
    with TestClient(app) as client:
        client.app.state.agent = FakeStreamAgent()
        resp = client.post("/api/chat/stream", json={"message": "hi"})
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    events = _parse_sse(resp.text)
    assert events[0] == {"type": "token", "text": "hel"}
    last = events[-1]
    assert last["type"] == "done"
    assert last["reply"] == "hello"
    # Telemetry is disabled here (no-op tracer, trace_id == 0), so request_id
    # is None — never the phantom all-zeros key that would collide in the label store.
    assert last["request_id"] is None


def test_chat_stream_runs_agent_within_root_span(tmp_path, reset_otel_provider):
    # The agent graph must run while the invoke_agent root span is CURRENT, so
    # child spans (chat, execute_tool, fast_path.classify) parent onto it and
    # share its trace_id — otherwise each orphan span becomes its own trace and
    # the exporter writes phantom empty `requests` rows.
    from opentelemetry import trace as ot
    from langchain_core.messages import AIMessageChunk

    captured = {}

    class SpanCheckAgent:
        async def astream(self, payload, config=None, stream_mode=None):
            span = ot.get_current_span()
            captured["trace_id"] = format(span.get_span_context().trace_id, "032x")
            yield AIMessageChunk(content="ok"), {}

    settings = _settings()
    # A real telemetry DB path installs a real recording provider (non-zero
    # trace ids), so we can compare the in-graph trace id to the request_id.
    settings.telemetry_db_path = str(tmp_path / "t.sqlite")
    app = create_app(settings)
    with TestClient(app) as client:
        client.app.state.agent = SpanCheckAgent()
        resp = client.post("/api/chat/stream", json={"message": "hi"})
    done = _parse_sse(resp.text)[-1]
    assert done["type"] == "done"
    # Agent ran INSIDE the root span → same trace id as the emitted request_id.
    assert captured["trace_id"] == done["request_id"]


def test_chat_stream_recursion_limit_is_error_event():
    from langgraph.errors import GraphRecursionError

    class Exploding:
        async def astream(self, payload, config=None, stream_mode=None):
            raise GraphRecursionError("limit")
            yield  # pragma: no cover — makes this an async generator

    app = create_app(_settings())
    with TestClient(app) as client:
        client.app.state.agent = Exploding()
        resp = client.post("/api/chat/stream", json={"message": "hi"})
    events = _parse_sse(resp.text)
    assert events[-1]["type"] == "error"


async def test_lifespan_teardown_survives_rest_close_failure():
    # ws.stop must run even if rest.aclose raises
    from app import main as main_mod

    calls = []

    class BadRest:
        async def aclose(self):
            calls.append("rest")
            raise RuntimeError("boom")

    class GoodWS:
        connected = False

        async def stop(self):
            calls.append("ws")

    # exercise the teardown helper directly
    with pytest.raises(RuntimeError):
        await main_mod._teardown(BadRest(), GoodWS())
    assert calls == ["rest", "ws"]


def test_lifespan_builds_fast_path_when_fast_path_enabled(monkeypatch):
    # Regression: build_fast_path_backend guards on registry.get("trigger_action"),
    # so the tool registry must be loaded BEFORE it runs in the lifespan. If it isn't,
    # the backend builds to None and FastPathMiddleware is silently never added.
    from app.tools import registry

    registry._reset_for_tests()
    captured = {}

    def fake_build_agent(settings, ctx, checkpointer=None, fast_path=None, telemetry=None, enabled=None, fast_path_health=None):
        # Does NOT call registry.load_all(), so only the lifespan can load it.
        captured["fast_path"] = fast_path
        class A:
            async def ainvoke(self, *a, **k):
                return {"messages": []}
        return A()

    from app import main as main_mod
    monkeypatch.setattr(main_mod, "build_agent", fake_build_agent)
    settings = _settings()
    settings.allow_actions = True
    settings.fast_path_enabled = True
    settings.fast_path_url = "http://needle.lan:8765"
    app = create_app(settings)
    with TestClient(app):
        pass
    assert captured["fast_path"] is not None
    registry._reset_for_tests()


def test_websocket_client_kept_when_ha_is_down():
    app = create_app(_settings())
    with TestClient(app) as client:
        ws = client.app.state.ws
        assert ws is not None  # reconnecting in the background, not dropped
        assert ws.connected is False


class RecordingAgent:
    def __init__(self):
        self.configs = []

    async def ainvoke(self, payload, config=None):
        self.configs.append(config)
        return {"messages": [AIMessage(content="ok")]}


def test_chat_passes_run_scope_to_the_graph():
    from app.agent.run_scope import LANGUAGE_KEY, SUPPRESS_NOTIFY_KEY

    app = create_app(_settings())
    agent = RecordingAgent()
    with TestClient(app) as client:
        client.app.state.agent = agent
        client.post("/api/chat", json={"message": "hello", "thread_id": "t9"})
    configurable = agent.configs[0]["configurable"]
    assert configurable["thread_id"] == "t9"
    assert configurable[LANGUAGE_KEY] == "en"
    assert configurable[SUPPRESS_NOTIFY_KEY] is False


def test_lifespan_builds_note_store():
    app = create_app(_settings())
    with TestClient(app) as client:
        assert client.app.state.notes is not None
        assert client.app.state.notes.available


def test_lifespan_subscribes_the_event_listener():
    app = create_app(_settings())
    with TestClient(app) as client:
        ws = client.app.state.ws
        # HA is down in tests: the subscription waits for the first connect.
        assert len(ws._subscriptions) == 1
        message = ws._subscriptions[0][0]
        assert message["trigger"]["entity_id"] == ["sensor.europe_tallinn"]


def test_create_app_makes_agent_info_logs_visible():
    import logging

    create_app(_settings())
    for name in ("agent", "fast_path"):
        logger = logging.getLogger(name)
        assert logger.getEffectiveLevel() <= logging.INFO, name
        assert logger.handlers, name  # uvicorn configures only its own loggers
    create_app(_settings())  # idempotent: building twice adds no second handler
    assert len(logging.getLogger("agent").handlers) == 1


def test_health_reports_tracker_state_and_stays_200():
    app = create_app(_settings())
    with TestClient(app) as client:
        resp = client.get("/api/health")
    body = resp.json()
    assert resp.status_code == 200
    for key in ("llm_state", "llm_since", "llm_error", "provider", "fast_path_state"):
        assert key in body
    assert body["llm_state"] in ("unknown", "down")
    assert body["llm"] is False
    assert body["fast_path_state"] is None


def test_health_llm_true_when_tracker_up():
    from app.health import UP

    app = create_app(_settings())
    with TestClient(app) as client:
        client.portal.call(client.app.state.llm_health.stop)
        client.app.state.llm_health.state = UP
        body = client.get("/api/health").json()
    assert body["llm"] is True
    assert body["llm_state"] == "up"


def test_unresolved_auto_provider_hot_swaps_agent_on_recovery(monkeypatch):
    from app.agent import llm_health as llm_health_mod

    async def boot_probe_failed(cfg, client=None):
        return cfg.model_copy(update={"llm_provider": "openai"})

    reresolve_calls = []

    async def now_llamacpp(cfg, client=None):
        reresolve_calls.append(1)
        return cfg.model_copy(update={"llm_provider": "llamacpp"})

    monkeypatch.setattr("app.main.resolve_llm_settings", boot_probe_failed)
    monkeypatch.setattr(llm_health_mod, "resolve_llm_settings", now_llamacpp)
    app = create_app(_settings())
    with TestClient(app) as client:
        state = client.app.state
        client.portal.call(state.llm_health.stop)
        assert state.llm_health.state == "down"
        old_agent = state.agent
        old_probe = state.llm_health._probe
        client.portal.call(state.llm_health.mark_up)
        assert state.settings.llm_provider == "llamacpp"
        assert state.agent is not old_agent
        assert reresolve_calls == [1]
        # The probe now targets the resolved provider, not the unresolved set.
        assert state.llm_health._probe is not old_probe
        # A later outage + recovery does not re-resolve again.
        swapped_agent = state.agent
        state.llm_health.mark_down("refused")
        client.portal.call(state.llm_health.mark_up)
        assert reresolve_calls == [1]
        assert state.agent is swapped_agent


async def test_glossary_refresh_task_swaps_the_glossary(monkeypatch):
    import asyncio

    import app.main as main
    from app.i18n.glossary import Glossary

    built = [None, Glossary([]), Glossary([])]
    calls = []

    async def fake_load(ws, rest, languages, states=None, entity_ids=None):
        calls.append(languages)
        return built[len(calls) - 1] if len(calls) <= len(built) else built[-1]

    class Adapter:
        enabled = True
        glossary = None

        def set_glossary(self, glossary):
            self.glossary = glossary

    monkeypatch.setattr(main, "load_glossary", fake_load)
    monkeypatch.setattr(main, "_GLOSSARY_RETRY_SECONDS", 0)
    monkeypatch.setattr(main, "_GLOSSARY_REFRESH_SECONDS", 0)
    monkeypatch.setattr(main, "ws_is_ready", lambda ws: True)
    adapter = Adapter()
    task = asyncio.create_task(main._refresh_glossary_forever(adapter, None, None, ["en"]))
    for _ in range(20):
        await asyncio.sleep(0)
        if len(calls) >= 3:
            break
    task.cancel()
    # First read failed (HA down) and kept nothing; later reads swapped in.
    assert len(calls) >= 3
    assert adapter.glossary is built[2]


async def test_glossary_refresh_logs_a_repeated_failure_once(monkeypatch, caplog):
    import asyncio

    import app.main as main

    calls = []

    async def failing_load(ws, rest, languages, states=None, entity_ids=None):
        calls.append(1)
        raise ValueError("bad row")

    class Adapter:
        enabled = True

        def set_glossary(self, glossary):
            raise AssertionError("nothing to swap in")

    monkeypatch.setattr(main, "load_glossary", failing_load)
    monkeypatch.setattr(main, "_GLOSSARY_RETRY_SECONDS", 0)
    monkeypatch.setattr(main, "ws_is_ready", lambda ws: True)
    with caplog.at_level("WARNING", logger=main.log.name):
        task = asyncio.create_task(main._refresh_glossary_forever(Adapter(), None, None, ["en"]))
        for _ in range(20):
            await asyncio.sleep(0)
            if len(calls) >= 3:
                break
        task.cancel()
    assert len(calls) >= 3
    assert caplog.text.count("glossary refresh failed") == 1


async def test_glossary_refresh_makes_no_requests_while_the_websocket_is_down(monkeypatch):
    import asyncio

    from app import main

    calls = []

    class Rest:
        async def list_states(self):
            calls.append("list_states")
            return []

    async def load(*args, **kwargs):
        calls.append("load_glossary")

    class Adapter:
        enabled = True

    monkeypatch.setattr(main, "load_glossary", load)
    monkeypatch.setattr(main, "_GLOSSARY_RETRY_SECONDS", 0)
    task = asyncio.create_task(main._refresh_glossary_forever(
        Adapter(), None, Rest(), ["en"], hassil=object()))
    await asyncio.sleep(0.05)
    task.cancel()
    assert calls == []
