"""Add-on entrypoint: FastAPI app factory. Run with
`uvicorn app.main:create_app --factory` — the factory keeps construction
config-injected and testable (no import-time singletons)."""

from __future__ import annotations

import logging
import os
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app import startup
from app.agent.checkpointer import open_checkpointer
from app.agent.llm_probe import resolve_llm_settings, warn_if_num_ctx_unknown
from app.api import actions as actions_api
from app.api import chat as chat_api
from app.api import notes as notes_api
from app.api import system as system_api
from app.api import telemetry as telemetry_api
from app.config import Settings, load_settings, warn_if_llm_unset
from app.degraded.router import CommandRouter

_FRONTEND_DIR = Path(__file__).parent.parent / "frontend"

log = logging.getLogger("agent")

_APP_LOGGERS = ("agent", "fast_path")


def _configure_app_logging() -> None:
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    for name in _APP_LOGGERS:
        logger = logging.getLogger(name)
        if logger.handlers:
            continue
        handler = logging.StreamHandler()
        handler.setFormatter(formatter)
        logger.addHandler(handler)
        if logger.level == logging.NOTSET:
            logger.setLevel(logging.INFO)


def _disable_langsmith() -> None:
    """The add-on traces through its own telemetry only (ADR 0009)."""
    os.environ.pop("LANGSMITH_TRACING", None)
    os.environ.pop("LANGCHAIN_TRACING_V2", None)


def _publisher(app: FastAPI):
    def publish(agent, settings: Settings) -> None:
        app.state.agent = agent
        app.state.settings = settings

    return publish


async def _start_core(app: FastAPI, cfg: Settings, stack: AsyncExitStack):
    """Clients, stores and telemetry: everything before the LLM settings."""
    _disable_langsmith()
    telemetry = startup.start_telemetry(cfg, stack)
    app.state.telemetry = telemetry.provider
    app.state.telemetry_store = telemetry.snapshot_conn
    clients = await startup.start_ha_clients(cfg, stack)
    app.state.rest = clients.rest
    app.state.ws = clients.ws
    app.state.audit = clients.audit
    lang = startup.start_language_layer(cfg, stack)
    app.state.language = lang.adapter
    app.state.lang_overlay = lang.overlay
    notes = startup.start_note_store(cfg, stack)
    app.state.notes = notes
    return telemetry, clients, lang, notes


async def _start(app: FastAPI, cfg: Settings, stack: AsyncExitStack) -> None:
    """Every startup step in order; teardown is the stack unwinding."""
    telemetry, clients, lang, notes = await _start_core(app, cfg, stack)
    run_cfg = await resolve_llm_settings(cfg)
    warn_if_num_ctx_unknown(run_cfg)
    tools = await startup.build_tools(run_cfg, clients, stack, notes=notes, language=lang.adapter)
    app.state.ctx = tools.ctx
    app.state.enabled_tools = tools.enabled
    app.state.tool_registry = tools.registry
    health = startup.start_health(cfg, run_cfg, tools.fast_path, lang.adapter, stack)
    app.state.llm_health = health.llm
    app.state.fp_health = health.fast_path
    app.state.mt_health = health.lang_mt
    checkpointer = await stack.enter_async_context(open_checkpointer(run_cfg))
    agent = startup.AgentHolder(tools, checkpointer, telemetry, health.fast_path,
                                _publisher(app))
    agent.rebuild(run_cfg)
    rt = startup.Runtime(
        cfg=cfg, run_cfg=run_cfg, clients=clients, lang=lang, notes=notes,
        telemetry=telemetry, tools=tools, health=health, checkpointer=checkpointer,
        agent=agent, hassil=startup.build_hassil(run_cfg),
    )
    app.state.hassil = rt.hassil
    app.state.router = CommandRouter(tools.ctx, tools.registry, tools.enabled, health.llm,
                                     fast_path=tools.fast_path, fp_health=health.fast_path)
    startup.start_background_loops(stack, rt)
    app.state.event_listener = await startup.start_event_listener(
        stack, rt, lambda: app.state.agent)
    startup.start_retention(stack, rt)


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or load_settings()
    _configure_app_logging()
    warn_if_llm_unset(cfg)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with AsyncExitStack() as stack:
            await _start(app, cfg, stack)
            yield

    app = FastAPI(lifespan=lifespan)

    app.include_router(chat_api.router)
    app.include_router(system_api.router)
    app.include_router(actions_api.router)
    app.include_router(notes_api.router)
    app.include_router(telemetry_api.router)

    app.mount("/", StaticFiles(directory=_FRONTEND_DIR, html=True), name="frontend")
    return app
