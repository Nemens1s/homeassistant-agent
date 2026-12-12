from __future__ import annotations

from dataclasses import replace

from langchain.agents.middleware import AgentMiddleware

from app.agent.middleware.current_time_middleware import append_to_latest_user_turn
from app.agent.run_scope import ASSIST_CHANNEL, scope_from_running_graph

SPOKEN_REPLY_LINE = (
    "Reply style: when you answer the user, the answer will be spoken aloud. "
    "Use one or two short sentences of plain text: no markdown, no lists, no "
    "entity ids, numbers rounded."
)


class ReplyStyleMiddleware(AgentMiddleware):
    """For runs on the ``assist`` (voice) channel: puts a constant spoken-answer
    line on the latest user turn. Assist waits for the whole reply before
    speaking, so every extra sentence is dead air. The line is only a hint;
    ``app/api/spoken.py`` strips markdown from the reply in code. Other
    channels and event runs pass through untouched; the checkpointed messages
    and the system prompt are never changed."""

    def _prepare(self, request):
        if scope_from_running_graph().channel != ASSIST_CHANNEL:
            return request
        messages = append_to_latest_user_turn(list(request.messages), SPOKEN_REPLY_LINE)
        if messages is None:
            return request
        try:
            return replace(request, messages=messages)
        except TypeError:  # pragma: no cover
            return request.override(messages=messages)

    def wrap_model_call(self, request, handler):
        return handler(self._prepare(request))

    async def awrap_model_call(self, request, handler):
        return await handler(self._prepare(request))
