from __future__ import annotations

from langchain.agents.middleware import AgentMiddleware

from app.agent.middleware.context_window_middleware import ContextWindowMiddleware
from app.agent.middleware.current_time_middleware import CurrentTimeMiddleware
from app.agent.middleware.history_cap_middleware import HistoryCapMiddleware
from app.agent.middleware.loop_guard_reset_middleware import LoopGuardResetMiddleware
from app.agent.middleware.reply_style_middleware import ReplyStyleMiddleware
from app.agent.middleware.request_context_middleware import RequestContextMiddleware
from app.agent.middleware.tool_subset_middleware import ToolSubsetMiddleware
from app.agent.middleware.action_match_middleware import ActionMatchMiddleware
from app.agent.middleware.fast_path_middleware import ActionReplyMiddleware, FastPathMiddleware
from app.agent.middleware.hassil_middleware import HassilMiddleware
from app.agent.middleware.prefetch_middleware import PreFetchMiddleware
from app.agent.middleware.watched_entities_middleware import WatchedEntitiesMiddleware
from app.config import Settings
from app.intents import hassil_runs
from app.tools.adapter import LoopGuard


def build_middleware(
    settings: Settings,
    guard: LoopGuard,
    base_prompt: str,
    budget: int,
    fast_path=None,
    telemetry_tracer=None,
    telemetry_store_conn=None,
    rest=None,
    fast_path_health=None,
    ws=None,
    action_rows=None,
    enabled_tools=None,
) -> list[AgentMiddleware]:
    middleware: list[AgentMiddleware] = [
        ContextWindowMiddleware(base_prompt, budget),
        LoopGuardResetMiddleware(guard),
    ]
    if settings.max_history_messages > 0:
        middleware.append(HistoryCapMiddleware(settings.max_history_messages))
    if settings.enable_tool_subsetting:
        middleware.insert(0, ToolSubsetMiddleware())
    if telemetry_tracer is not None:
        from app.agent.middleware.telemetry_middleware import TelemetryMiddleware
        middleware.append(TelemetryMiddleware(telemetry_tracer))
    if hassil_runs(settings, enabled_tools):
        middleware.append(HassilMiddleware())
    if action_rows is not None and settings.max_tier >= 2:
        middleware.append(ActionMatchMiddleware(action_rows))
    if fast_path is not None and settings.max_tier >= 2:
        backend, menu_provider = fast_path
        middleware.append(FastPathMiddleware(
            backend,
            menu_provider,
            settings.fast_path_confidence_threshold,
            tracer=telemetry_tracer,
            store_conn=telemetry_store_conn,
            health=fast_path_health,
            ws=ws,
        ))
    if settings.max_tier >= 2 and settings.language_layer_enabled:
        middleware.append(ActionReplyMiddleware())
    if settings.prefetch_enabled:
        clock_entity = None
        if settings.max_tier >= 2:
            clock_entity = settings.clock_entity or None
        middleware.append(PreFetchMiddleware(rest, ws, clock_entity=clock_entity))
    if settings.watched_entities and rest is not None:
        middleware.append(WatchedEntitiesMiddleware(rest, settings.watched_entities))
    middleware.append(RequestContextMiddleware())
    middleware.append(ReplyStyleMiddleware(settings))
    middleware.append(CurrentTimeMiddleware())
    return middleware
