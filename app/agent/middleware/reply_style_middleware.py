from __future__ import annotations

from dataclasses import replace

from langchain.agents.middleware import AgentMiddleware

from app.agent.middleware.current_time_middleware import append_to_latest_user_turn
from app.agent.run_scope import ASSIST_CHANNEL, scope_from_running_graph
from app.config import Settings

SPOKEN_REPLY_LINE = (
    "Reply style: when you answer the user, the answer will be spoken aloud. "
    "Use one or two short sentences of plain text: no markdown, no lists, no "
    "entity ids, numbers rounded."
)
VOICE_MAX_TOKENS = 500


def voice_max_tokens(settings: Settings) -> int | None:
    """The output budget for a voice answer, or None to keep the configured one.

    Only on llama.cpp with thinking off: reasoning tokens count against
    max_tokens, and a cloud endpoint may reason whatever ``llm_thinking``
    says, so a cap there could cut the answer off. A smaller configured
    budget already wins."""
    if settings.llm_provider != "llamacpp" or settings.llm_thinking:
        return None
    if settings.num_predict and settings.num_predict <= VOICE_MAX_TOKENS:
        return None
    return VOICE_MAX_TOKENS


def follows_tool_result(messages: list) -> bool:
    """True when the model is answering after tool results: the call most
    likely to be the spoken phrasing, not a batch of tool calls."""
    if not messages:
        return False
    return getattr(messages[-1], "type", None) == "tool"


class ReplyStyleMiddleware(AgentMiddleware):
    """For runs on the ``assist`` (voice) channel: puts a constant spoken-answer
    line on the latest user turn, and lowers ``max_tokens`` for calls that
    follow tool results (a tool-call step keeps the full budget, so its JSON
    is never cut off). Assist waits for the whole reply before speaking, so
    every extra sentence is dead air. Other channels and event runs pass
    through untouched; the checkpointed messages and the system prompt are
    never changed."""

    def __init__(self, settings: Settings) -> None:
        super().__init__()
        self._max_tokens = voice_max_tokens(settings)

    def _prepare(self, request):
        if scope_from_running_graph().channel != ASSIST_CHANNEL:
            return request
        messages = append_to_latest_user_turn(list(request.messages), SPOKEN_REPLY_LINE)
        if messages is None:
            messages = request.messages
        model_settings = request.model_settings
        if self._max_tokens is not None and follows_tool_result(request.messages):
            model_settings = dict(request.model_settings)
            model_settings["max_tokens"] = self._max_tokens
        if messages is request.messages and model_settings is request.model_settings:
            return request
        try:
            return replace(request, messages=messages, model_settings=model_settings)
        except TypeError:  # pragma: no cover
            return request.override(messages=messages, model_settings=model_settings)

    def wrap_model_call(self, request, handler):
        return handler(self._prepare(request))

    async def awrap_model_call(self, request, handler):
        return await handler(self._prepare(request))
