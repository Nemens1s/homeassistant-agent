"""Runs the action a HassIL match at the HTTP edge resolved to.

The match itself happens in ChatTurn, on the user's untranslated text (see
app/intents). On a hit the edge skips translation and puts the resolved call
in the run's config; this middleware turns it into a synthetic
trigger_action call, which the agent's tool node runs (gate + audit + loop
guard apply), then the templated reply. No model call either way.
"""

from __future__ import annotations

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import HumanMessage

from app.agent.middleware.fast_path_middleware import (
    is_synthetic_result,
    synthetic_trigger_call,
    templated_reply,
)
from app.agent.run_scope import hassil_call_from_running_graph
from app.telemetry import conventions

HASSIL_PREFIX = conventions.HASSIL_PREFIX
# The "model" of the synthetic response; telemetry counts the path by it.
HASSIL_MODEL = conventions.HASSIL_MODEL


class HassilMiddleware(AgentMiddleware):
    async def awrap_model_call(self, request, handler):
        messages = request.messages
        last = messages[-1] if messages else None

        # Step after the HassIL tool call → templated reply.
        if is_synthetic_result(last, HASSIL_PREFIX):
            return templated_reply(messages)

        if not isinstance(last, HumanMessage):
            return await handler(request)
        call = hassil_call_from_running_graph()
        if call is None:
            return await handler(request)
        return synthetic_trigger_call(HASSIL_PREFIX, HASSIL_MODEL, call["entity_id"],
                                      call.get("params") or {}, call.get("name") or "")
