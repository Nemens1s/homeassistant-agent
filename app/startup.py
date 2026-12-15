"""Named startup steps shared by the add-on (`app.main`), the CLI
(`app.cli`) and the eval and e2e harnesses (`tests/evals/run.py`,
`tests/e2e/run.py`, which pytest does not collect: run them after changing a
step). Each step builds one concern and registers its own cleanup on
the caller's `AsyncExitStack`, so teardown runs in reverse setup order and
both entry points wire the same objects the same way."""

from __future__ import annotations

import asyncio
import logging
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import Any, Callable

import httpx

from app.agent.factory import build_agent
from app.agent.llm_health import (
    build_fast_path_probe,
    build_lang_mt_probe,
    build_llm_probe,
    needs_reresolve,
    reresolve,
)
from app.audit import AuditSink
from app.config import Settings
from app.constants import WRITE_DOMAINS
from app.ha.rest import RestClient
from app.ha.websocket import WebSocketClient, ws_is_ready
from app.events.listener import EventListener
from app.events.runner import EventRunner
from app.health import DOWN, UNKNOWN, ServiceHealth
from app.i18n import build_language_adapter
from app.i18n.refresh import refresh_glossary_once
from app.i18n.store import LangOverlay
from app.intents import build_hassil_matcher
from app.memory.store import NoteStore
from app.needle.factory import build_fast_path_backend
from app.needle.menu import every_action_menu
from app.retention import RetentionJob, ThreadActivity
from app.telemetry.setup import get_tracer, init_telemetry, shutdown_telemetry
from app.telemetry.store import open_store
from app.tools.registry import ToolRegistry, load_registry
from app.tools.context import ToolContext

log = logging.getLogger("agent")

LANG_MT_HOLD_S = 30.0
"""lang-mt's /healthz answers while translation hangs, so a failed call keeps
it down this long whatever the probe says."""

_TOOLS_REFRESH_SECONDS = 300
_GLOSSARY_REFRESH_SECONDS = 300
_GLOSSARY_RETRY_SECONDS = 15


@dataclass
class HaClients:
    rest: RestClient
    ws: WebSocketClient | None
    audit: AuditSink


@dataclass
class LanguageLayer:
    adapter: Any
    overlay: LangOverlay | None


@dataclass
class Telemetry:
    provider: Any
    snapshot_conn: Any

    def agent_arg(self):
        """The `telemetry=` argument build_agent expects, or None when off."""
        if self.provider is None:
            return None
        return (get_tracer(), self.snapshot_conn)


@dataclass
class Health:
    client: httpx.AsyncClient
    llm: ServiceHealth
    unresolved: bool
    fast_path: ServiceHealth | None
    lang_mt: ServiceHealth | None


@dataclass
class Tools:
    ctx: ToolContext
    registry: ToolRegistry
    enabled: Any
    fast_path: Any


async def _close_quietly(close: Callable[[], Any]) -> None:
    try:
        result = close()
        if asyncio.iscoroutine(result):
            await result
    except Exception:
        pass


async def start_ha_clients(cfg: Settings, stack: AsyncExitStack,
                           ws_optional: bool = False,
                           ws_required: bool = False) -> HaClients:
    """REST (write domains only when `allow_actions`), audit sink and the
    websocket. A websocket that cannot connect retries in the background, is
    dropped (None) when *ws_optional*, or raises when *ws_required*."""
    write_domains = WRITE_DOMAINS if cfg.allow_actions else ()
    rest = RestClient(cfg.ha_base_url, cfg.ha_token,
                      allowed_write_domains=write_domains)
    stack.push_async_callback(rest.aclose)
    audit = AuditSink(cfg.audit_db_path)
    stack.callback(audit.close)
    ws: WebSocketClient | None = WebSocketClient(cfg.ws_url, cfg.ha_token)
    stack.push_async_callback(ws.stop)
    try:
        await ws.start(connect_timeout=cfg.ws_connect_timeout)
    except Exception as exc:
        if ws_required:
            raise
        if ws_optional:
            log.warning("websocket unavailable (%s) — area/automation tools degraded", exc)
            ws = None
        else:
            log.warning("websocket not connected yet (%s) — retrying in the background", exc)
            ws.start_background()
    return HaClients(rest=rest, ws=ws, audit=audit)


def start_language_layer(cfg: Settings, stack: AsyncExitStack) -> LanguageLayer:
    """The language adapter and its overlay store. Fails open to English
    inside the adapter (ADR 0007)."""
    adapter = build_language_adapter(cfg)
    stack.push_async_callback(_close_quietly, adapter.aclose)
    overlay = None
    if cfg.language_layer_enabled and cfg.checkpoint_db_path:
        overlay = LangOverlay(cfg.checkpoint_db_path)
        stack.callback(overlay.close)
    return LanguageLayer(adapter=adapter, overlay=overlay)


def start_note_store(cfg: Settings, stack: AsyncExitStack) -> NoteStore | None:
    """The note store, or None (notes off) when it is unavailable."""
    store = NoteStore(cfg.checkpoint_db_path)
    stack.callback(store.close)
    if store.available:
        return store
    return None


def start_telemetry(cfg: Settings, stack: AsyncExitStack,
                    snapshots: bool = True) -> Telemetry:
    """The tracer provider and, when *snapshots*, a connection for prompt
    snapshots. Both fail open to None."""
    provider = init_telemetry(cfg)
    if provider is not None:
        stack.callback(shutdown_telemetry, provider)
    snapshot_conn = None
    if snapshots and provider is not None and cfg.telemetry_db_path:
        try:
            snapshot_conn = open_store(cfg.telemetry_db_path)
        except Exception:
            log.warning("telemetry: could not open snapshot conn; skipping snapshot registration")
    if snapshot_conn is not None:
        stack.push_async_callback(_close_quietly, snapshot_conn.close)
    return Telemetry(provider=provider, snapshot_conn=snapshot_conn)


async def build_tools(run_cfg: Settings, clients: HaClients, stack: AsyncExitStack,
                      notes=None, language=None) -> Tools:
    """ToolContext, the enabled tool set and the fast path (None when it is
    off or fails to build; the agent runs alone). The fast path's backend is
    closed on teardown."""
    ctx = ToolContext(settings=run_cfg, rest=clients.rest, ws=clients.ws,
                      audit=clients.audit, notes=notes)
    if language is not None:
        ctx.lang = language
    ctx.action_menu = every_action_menu(clients.rest, clients.ws, run_cfg.notify_action)
    registry = load_registry()
    enabled = await registry.resolve_enabled(ctx)
    fast_path = None
    try:
        fast_path = build_fast_path_backend(run_cfg, clients.rest, ctx, registry)
    except Exception:
        log.exception("fast path failed to build; running agent-only")
    if fast_path is not None:
        stack.push_async_callback(_close_quietly, fast_path[0].aclose)
    return Tools(ctx=ctx, registry=registry, enabled=enabled, fast_path=fast_path)


def start_health(cfg: Settings, run_cfg: Settings, fast_path, language,
                 stack: AsyncExitStack) -> Health:
    """One HTTP client and a tracker per dependency (ADR 0004): the LLM
    (down from boot while an `auto` provider is unresolved), the fast path
    (only with one) and lang-mt (only with the language layer on, attached to
    the adapter). Trackers are started later, by start_background_loops."""
    client = httpx.AsyncClient()
    stack.push_async_callback(client.aclose)
    unresolved = needs_reresolve(cfg, run_cfg)
    initial = UNKNOWN
    if unresolved:
        initial = DOWN
    llm = ServiceHealth("llm", build_llm_probe(run_cfg, client, unresolved), initial=initial)
    stack.push_async_callback(llm.stop)
    fp_health = None
    if fast_path is not None:
        fp_health = ServiceHealth(
            "fast_path", build_fast_path_probe(run_cfg.fast_path_url, client),
        )
        stack.push_async_callback(fp_health.stop)
    mt_health = None
    if language.enabled:
        mt_health = ServiceHealth(
            "lang_mt", build_lang_mt_probe(run_cfg.lang_mt_url, client),
            passive_hold_s=LANG_MT_HOLD_S,
        )
        language.attach_health(mt_health)
        stack.push_async_callback(mt_health.stop)
    return Health(client=client, llm=llm, unresolved=unresolved,
                  fast_path=fp_health, lang_mt=mt_health)


def make_agent(settings: Settings, tools: Tools, checkpointer, telemetry: Telemetry,
               fp_health: ServiceHealth | None = None):
    return build_agent(
        settings, tools.ctx, tools.registry, checkpointer=checkpointer, fast_path=tools.fast_path,
        telemetry=telemetry.agent_arg(), enabled=tools.enabled, fast_path_health=fp_health,
    )


class AgentHolder:
    """The current agent and the settings it was built with. Every rebuild
    (tool set changed, provider resolved on recovery) hands the new pair to
    *publish*."""

    def __init__(self, tools: Tools, checkpointer, telemetry: Telemetry,
                 fp_health: ServiceHealth | None,
                 publish: Callable[[Any, Settings], None]) -> None:
        self.tools = tools
        self.checkpointer = checkpointer
        self.telemetry = telemetry
        self.fp_health = fp_health
        self.publish = publish
        self.agent = None
        self.settings: Settings | None = None

    def rebuild(self, settings: Settings) -> None:
        self.agent = make_agent(settings, self.tools, self.checkpointer,
                                self.telemetry, self.fp_health)
        self.settings = settings
        self.publish(self.agent, settings)


def build_hassil(run_cfg: Settings):
    """The HassIL matcher, or None when it is off or fails to build."""
    try:
        return build_hassil_matcher(run_cfg)
    except Exception:
        log.exception("hassil: matcher failed to build; running without it")
        return None


@dataclass
class Runtime:
    """Everything the add-on started, handed to the later steps as one."""
    cfg: Settings
    run_cfg: Settings
    clients: HaClients
    lang: LanguageLayer
    notes: Any
    telemetry: Telemetry
    tools: Tools
    health: Health
    checkpointer: Any
    agent: AgentHolder
    hassil: Any = None


def llm_recovery_hook(rt: Runtime) -> Callable[[], Any]:
    """Re-resolve an `auto` provider the first time the LLM comes back, then
    rebuild the agent and re-point the probe (ADR 0004)."""
    still_unresolved = [rt.health.unresolved]

    async def recovered() -> None:
        if not still_unresolved[0]:
            return
        fresh = await reresolve(rt.cfg, rt.agent.settings)
        if fresh is None:
            return
        log.info("llm: provider resolved to %s on recovery; rebuilding agent",
                 fresh.llm_provider)
        rt.agent.rebuild(fresh)
        rt.health.llm.set_probe(build_llm_probe(fresh, rt.health.client))
        still_unresolved[0] = False

    return recovered


def start_task(stack: AsyncExitStack, coro) -> asyncio.Task:
    """A background task cancelled on teardown."""
    task = asyncio.create_task(coro)
    stack.callback(task.cancel)
    return task


def start_background_loops(stack: AsyncExitStack, rt: Runtime) -> None:
    """The tools refresh, the glossary refresh (language layer or HassIL on)
    and the health trackers, with the LLM recovery hook."""
    start_task(stack, refresh_tools_forever(rt.tools, rt.agent))
    if rt.lang.adapter.enabled or rt.hassil is not None:
        start_task(stack, refresh_glossary_forever(
            rt.lang.adapter, rt.clients.ws, rt.clients.rest, rt.run_cfg.languages,
            hassil=rt.hassil, action_menu=rt.tools.ctx.action_menu,
        ))
    rt.health.llm.on_recovery(llm_recovery_hook(rt))
    for tracker in (rt.health.llm, rt.health.fast_path, rt.health.lang_mt):
        if tracker is not None:
            tracker.start()


async def start_event_listener(stack: AsyncExitStack, rt: Runtime,
                               current_agent: Callable[[], Any]) -> EventListener:
    """Note firings (ADR 0006). Stopped first on teardown, before the stores
    its handlers use are closed."""
    runner = EventRunner(current_agent, rt.run_cfg, rt.tools.ctx, rt.tools.registry)
    listener = EventListener(rt.clients.ws, rt.notes, runner, rt.run_cfg, rt.clients.rest)
    await listener.start()
    stack.callback(listener.stop)
    return listener


def start_retention(stack: AsyncExitStack, rt: Runtime) -> RetentionJob:
    """Daily pruning (ADR 0009); thread activity is optional."""
    activity = None
    if rt.run_cfg.checkpoint_db_path:
        try:
            activity = ThreadActivity(rt.run_cfg.checkpoint_db_path)
        except Exception:
            log.warning("retention: thread activity unavailable", exc_info=True)
    if activity is not None:
        stack.callback(activity.close)
    retention = RetentionJob(
        rt.run_cfg, telemetry_conn=rt.telemetry.snapshot_conn, checkpointer=rt.checkpointer,
        activity=activity, overlay=rt.lang.overlay, audit=rt.clients.audit,
    )
    retention.start()
    stack.callback(retention.stop)
    return retention


async def refresh_tools_forever(tools: Tools, agent: AgentHolder) -> None:
    """Re-resolve the enabled tools periodically and rebuild the agent when
    the set changed. A failed refresh keeps the current set."""
    while True:
        await asyncio.sleep(_TOOLS_REFRESH_SECONDS)
        try:
            if await tools.registry.refresh_enabled(tools.ctx, tools.enabled):
                agent.rebuild(agent.settings)
        except Exception:
            log.warning("tools: refresh failed; keeping the current set", exc_info=True)


async def refresh_glossary_forever(language, ws, rest, languages,
                                   hassil=None, action_menu=None) -> None:
    """Run refresh_glossary_once now and then periodically. A failed read
    keeps the current glossary (fail open)."""
    filled = False
    last_error = None
    while True:
        if not ws_is_ready(ws):
            await asyncio.sleep(_GLOSSARY_RETRY_SECONDS)
            continue
        try:
            glossary = await refresh_glossary_once(language, ws, rest, languages,
                                                   hassil=hassil, action_menu=action_menu)
            if glossary is not None:
                if not filled:
                    log.info("lang: glossary built from HA registries — %d entries",
                             len(glossary))
                filled = True
                last_error = None
        except Exception as exc:
            if repr(exc) != last_error:
                log.warning("lang: glossary refresh failed; keeping the current one",
                            exc_info=True)
            last_error = repr(exc)
        if filled:
            await asyncio.sleep(_GLOSSARY_REFRESH_SECONDS)
        else:
            await asyncio.sleep(_GLOSSARY_RETRY_SECONDS)
