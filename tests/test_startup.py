import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app import main as main_mod
from app import startup
from app.config import Settings
from app.main import create_app


def _settings():
    return Settings(
        _env_file=None,
        ha_base_url="http://127.0.0.1:59999",
        ha_token="t",
        llm_url="http://127.0.0.1:59998",
        ws_connect_timeout=0.5,
    )


class FakeTracker:
    def __init__(self, name, log):
        self.name = name
        self.log = log

    def start(self):
        self.log.append(f"start {self.name}")

    async def stop(self):
        self.log.append(f"exit {self.name}")



def _record(stack, log, name):
    log.append(f"enter {name}")
    stack.callback(log.append, f"exit {name}")


def _install_fake_steps(monkeypatch, log):
    def start_telemetry(cfg, stack, snapshots=True):
        _record(stack, log, "telemetry")
        return SimpleNamespace(provider=None, snapshot_conn=None)

    async def start_ha_clients(cfg, stack, ws_optional=False, ws_required=False):
        _record(stack, log, "ha_clients")
        return SimpleNamespace(rest=object(), ws=None, audit=object())

    def start_language_layer(cfg, stack):
        _record(stack, log, "language")
        return SimpleNamespace(adapter=SimpleNamespace(enabled=False), overlay=None)

    def start_note_store(cfg, stack):
        _record(stack, log, "notes")
        return None

    async def build_tools(run_cfg, clients, stack, notes=None, language=None):
        log.append("enter tools")
        return SimpleNamespace(ctx=SimpleNamespace(action_menu=None), registry=None,
                               enabled=[], fast_path=None)

    def start_health(cfg, run_cfg, fast_path, language, stack):
        _record(stack, log, "health")
        return SimpleNamespace(llm=FakeTracker("llm_health", log), fast_path=None, lang_mt=None)

    @asynccontextmanager
    async def open_checkpointer(run_cfg):
        log.append("enter checkpointer")
        try:
            yield object()
        finally:
            log.append("exit checkpointer")

    def make_agent(settings, tools, checkpointer, telemetry, fp_health=None):
        return object()

    def build_hassil(run_cfg):
        return None

    def start_background_loops(stack, rt):
        _record(stack, log, "loops")

    async def start_event_listener(stack, rt, current_agent):
        _record(stack, log, "events")

    def start_retention(stack, rt):
        _record(stack, log, "retention")

    fakes = {
        "start_telemetry": start_telemetry,
        "start_ha_clients": start_ha_clients,
        "start_language_layer": start_language_layer,
        "start_note_store": start_note_store,
        "build_tools": build_tools,
        "start_health": start_health,
        "make_agent": make_agent,
        "build_hassil": build_hassil,
        "start_background_loops": start_background_loops,
        "start_event_listener": start_event_listener,
        "start_retention": start_retention,
    }
    for name, fake in fakes.items():
        monkeypatch.setattr(startup, name, fake)
    monkeypatch.setattr(main_mod, "open_checkpointer", open_checkpointer)


def test_lifespan_tears_down_in_reverse_setup_order(monkeypatch):
    log = []
    _install_fake_steps(monkeypatch, log)
    with TestClient(create_app(_settings())):
        log.append("serving")

    assert log == [
        "enter telemetry",
        "enter ha_clients",
        "enter language",
        "enter notes",
        "enter tools",
        "enter health",
        "enter checkpointer",
        "enter loops",
        "enter events",
        "enter retention",
        "serving",
        "exit retention",
        "exit events",
        "exit loops",
        "exit checkpointer",
        "exit health",
        "exit notes",
        "exit language",
        "exit ha_clients",
        "exit telemetry",
    ]


class FakeBackend:
    def __init__(self):
        self.closed = False

    async def aclose(self):
        self.closed = True


def test_build_tools_closes_the_fast_path_backend_on_teardown(monkeypatch):
    backend = FakeBackend()

    class EmptyRegistry:
        async def resolve_enabled(self, ctx):
            return []

    monkeypatch.setattr(startup, "load_registry", EmptyRegistry)
    monkeypatch.setattr(startup, "every_action_menu", lambda rest, ws, notify: None)
    monkeypatch.setattr(startup, "build_fast_path_backend",
                        lambda cfg, rest, ctx, registry: (backend, object()))
    clients = startup.HaClients(rest=object(), ws=None, audit=object())

    async def run():
        async with AsyncExitStack() as stack:
            tools = await startup.build_tools(_settings(), clients, stack)
            assert tools.fast_path[0] is backend
            assert not backend.closed
        assert backend.closed

    asyncio.run(run())
