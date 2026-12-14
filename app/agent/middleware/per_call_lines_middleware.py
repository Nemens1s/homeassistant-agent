from __future__ import annotations

from datetime import datetime

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import SystemMessage

from app.agent.history import latest_human
from app.agent.run_scope import ASSIST_CHANNEL, RequestFacts, RunScope, scope_from_running_graph

SPOKEN_REPLY_LINE = (
    "Reply style: when you answer the user, the answer will be spoken aloud. "
    "Use one or two short sentences of plain text: no markdown, no lists, no "
    "entity ids, numbers rounded."
)


def current_time_line() -> str:
    now = datetime.now().astimezone()
    return f"Current time: {now.isoformat(timespec='minutes')} ({now.tzname()})"


def request_context_line(facts: RequestFacts) -> str | None:
    """The line telling the model where the request came from, or None when
    nothing resolved. The area is worded as a default: a room the user names
    wins."""
    parts = []
    if facts.area_id is not None:
        parts.append(
            f'the request came from a device in area "{facts.area_name}" '
            f"(area_id: {facts.area_id})"
        )
    if facts.person_entity_id is not None:
        parts.append(f"speaker: {facts.person_name} ({facts.person_entity_id})")
    if not parts:
        return None
    line = "Request context: " + "; ".join(parts) + "."
    if facts.area_id is not None:
        line += " If the user names a room, use that room instead."
    return line


def per_call_lines(scope: RunScope, time_line: str) -> list[str]:
    """The per-call lines in their fixed order: request context, reply style
    (``assist`` channel only), then ``time_line``, always last."""
    lines = []
    context = request_context_line(scope.request)
    if context is not None:
        lines.append(context)
    if scope.channel == ASSIST_CHANNEL:
        lines.append(SPOKEN_REPLY_LINE)
    lines.append(time_line)
    return lines


def has_user_turn(messages: list) -> bool:
    """Whether append_to_latest_user_turn has a user turn to carry lines, so
    a caller can skip building lines that would be thrown away."""
    found = latest_human(messages)
    if found is None:
        return False
    return isinstance(found[1].content, (str, list))


async def build_lines(messages: list, scope: RunScope, time_line: str,
                      providers=()) -> list[str]:
    """Every per-call line in its fixed order: each provider's text (awaited
    in order, empty ones skipped; only when there is a user turn to carry
    it), then per_call_lines. The middleware's async path and the eval
    runner's plain runs both build their user turn through this."""
    lines = []
    if has_user_turn(messages):
        for provider in providers:
            text = await provider()
            if text:
                lines.append(text)
    lines.extend(per_call_lines(scope, time_line))
    return lines


def append_to_latest_user_turn(messages: list, lines: list[str]) -> list | None:
    """Copy of ``messages`` with ``lines`` appended to the latest user turn, or
    None when there is no user turn to carry them. Only that one message is
    copied; the originals are untouched."""
    if isinstance(lines, str):
        raise TypeError("lines must be a list of strings, not a str")
    found = latest_human(messages)
    if found is None:
        return None
    index, original = found
    if isinstance(original.content, str):
        content = original.content
        for line in lines:
            content = content + "\n\n" + line
    elif isinstance(original.content, list):
        content = list(original.content)
        for line in lines:
            content.append({"type": "text", "text": line})
    else:
        return None
    result = list(messages)
    result[index] = original.model_copy(update={"content": content})
    return result


class PerCallLinesMiddleware(AgentMiddleware):
    """Appends the per-call lines (<home_context>, request context, reply
    style, current time) to the latest user turn in one pass, for this model
    call only. The time is the very last text in the prompt so everything
    before it stays a cacheable prefix; with no user turn it falls back into
    the system prompt. The checkpointed messages are never changed.

    ``providers`` are async callables returning text (e.g.
    WatchedEntitiesContext.context_block); their lines lead, on the async
    path only."""

    def __init__(self, providers=()):
        super().__init__()
        self._providers = list(providers)

    def _apply(self, request, lines: list[str], time_line: str):
        messages = append_to_latest_user_turn(request.messages, lines)
        if messages is not None:
            return request.override(messages=messages)
        base = ""
        if request.system_message is not None:
            base = request.system_prompt + "\n\n"
        return request.override(system_message=SystemMessage(base + time_line))

    def wrap_model_call(self, request, handler):
        time_line = current_time_line()
        lines = per_call_lines(scope_from_running_graph(), time_line)
        return handler(self._apply(request, lines, time_line))

    async def awrap_model_call(self, request, handler):
        time_line = current_time_line()
        lines = await build_lines(request.messages, scope_from_running_graph(), time_line,
                                  self._providers)
        return await handler(self._apply(request, lines, time_line))
