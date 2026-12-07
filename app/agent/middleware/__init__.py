from __future__ import annotations

from langchain.agents.middleware import AgentMiddleware

from app.agent.middleware.context_window_middleware import ContextWindowMiddleware
from app.agent.middleware.current_time_middleware import CurrentTimeMiddleware
from app.agent.middleware.history_cap_middleware import HistoryCapMiddleware
from app.agent.middleware.loop_guard_reset_middleware import LoopGuardResetMiddleware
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
        # First so it trims the menu before the model call is assembled.
        middleware.insert(0, ToolSubsetMiddleware())
    # TelemetryMiddleware is outer to ActionMatch and FastPath, so their
    # synthetic responses are recorded as model calls (the Metrics path count).
    if telemetry_tracer is not None:
        from app.agent.middleware.telemetry_middleware import TelemetryMiddleware
        middleware.append(TelemetryMiddleware(telemetry_tracer))
    # A HassIL match was made at the HTTP edge (on the untranslated text);
    # this only runs the call it resolved to. The edge matches under the same
    # predicate, so a matched call always has it.
    if hassil_runs(settings, enabled_tools):
        middleware.append(HassilMiddleware())
    # The strict action matcher runs just before the fast path: a message that
    # plainly names one action needs neither Needle nor the LLM.
    if action_rows is not None and settings.max_tier >= 2:
        middleware.append(ActionMatchMiddleware(action_rows))
    # FastPath sits just inside ActionMatch.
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
    # The fast path's depth: templates the reply after the model's own single
    # successful trigger_action, skipping the second model call. English-only
    # cues, so only when the language layer guarantees English text.
    if settings.max_tier >= 2 and settings.language_layer_enabled:
        middleware.append(ActionReplyMiddleware())
    # Inside FastPath (Needle sees the raw message), outside WatchedEntities
    # (the decision sees the text before <home_context> is appended).
    if settings.prefetch_enabled:
        # The reminder rule needs the clock, and the ACTION tier to fire the task.
        clock_entity = None
        if settings.max_tier >= 2:
            clock_entity = settings.clock_entity or None
        middleware.append(PreFetchMiddleware(rest, ws, clock_entity=clock_entity))
    if settings.watched_entities and rest is not None:
        # Innermost: it appends the home_context block to the user's text for
        # the LLM only. ToolSubset routing and the fast-path classifier, both
        # outer to it, must see the raw message; a fast-path hit with the
        # block attached matches nothing, so every request fell through.
        middleware.append(WatchedEntitiesMiddleware(rest, settings.watched_entities))
    # The request's area/speaker line: inner to FastPath so the classifier
    # never sees it, outer to CurrentTime so the time stays last.
    middleware.append(RequestContextMiddleware())
    # Innermost of all, for the same reason, and so the time is the very last
    # thing in the prompt: everything before it stays a cacheable prefix.
    middleware.append(CurrentTimeMiddleware())
    return middleware
