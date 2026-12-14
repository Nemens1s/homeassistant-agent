from __future__ import annotations

from langchain.agents.middleware import AgentMiddleware

from app.agent.history import latest_human
from app.agent.tool_router import select_tools


def latest_human_text(messages: list) -> str:
    """The most recent user message as plain text — the routing signal. Stays
    constant across a run's model calls (the human turn doesn't change while the
    agent loops), so the tool subset is stable within a run."""
    end = len(messages)
    while True:
        found = latest_human(messages[:end])
        if found is None:
            return ""
        index, message = found
        content = message.content
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = []
            for p in content:
                if isinstance(p, dict):
                    parts.append(p.get("text", ""))
                else:
                    parts.append(str(p))
            return " ".join(parts)
        end = index


class ToolSubsetMiddleware(AgentMiddleware):
    """Narrow the offered tool menu to the latest user message (see tool_router).
    Availability only — the model still chooses among what's offered."""

    def _prepare(self, request):
        text = latest_human_text(request.messages)
        if not text:
            return request
        tools = select_tools(list(request.tools), text)
        if not tools or len(tools) == len(request.tools):
            return request
        return request.override(tools=tools)

    def wrap_model_call(self, request, handler):
        return handler(self._prepare(request))

    async def awrap_model_call(self, request, handler):
        return await handler(self._prepare(request))
