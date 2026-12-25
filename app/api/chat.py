"""/api/chat (Assist, non-streaming) and /api/chat/stream (web UI, SSE).

Both endpoints run the same turn: commands go to the deterministic
CommandRouter; while the LLM is down free text tries the HassIL tier, then
the router on the original words (lang-mt translating the reply); everything
else is translated in, run through
the agent and translated out. `ChatTurn` holds that shared sequence so the
two endpoints only differ in how they deliver the answer."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from langgraph.errors import GraphRecursionError
from opentelemetry import trace
from pydantic import BaseModel

from app.agent.history import close_dangling_turn, close_stopped_turn, ran_action_this_turn
from app.agent.llm_health import is_llm_outage, outage_hold_s
from app.agent.middleware.telemetry_middleware import first_step_path
from app.agent.run_scope import (
    ASSIST_CHANNEL,
    HASSIL_CALL_KEY,
    RequestFacts,
    facts_configurable,
    normalize_channel,
    scope_configurable,
)
from app.agent.streaming import stream_events, visible_reply
from app.api.spoken import to_spoken_text
from app.degraded import Reply
from app.degraded.router import CommandRouter, offline_message
from app.i18n import Inbound, set_language_attributes
from app.intents import hassil_runs
from app.telemetry import conventions as C
from app.telemetry.setup import get_tracer
from app.tools.helpers.request_context import resolve_request_facts

log = logging.getLogger("agent")

router = APIRouter()

_CONTEXT_TIMEOUT_S = 1.5


class RequestContext(BaseModel):
    """Raw HA ids Gosling forwards from Assist; the agent resolves them."""

    model_config = {"extra": "ignore"}

    device_id: str | None = None
    satellite_id: str | None = None
    user_id: str | None = None


class ChatRequest(BaseModel):
    model_config = {"extra": "ignore"}

    message: str
    thread_id: str = "default"
    channel: str | None = None
    context: RequestContext | None = None


class ChatResponse(BaseModel):
    reply: str
    request_id: str | None = None
    language: str | None = None
    reply_en: str | None = None
    degraded: bool = False


def _set_span(span, **attributes) -> None:
    """Telemetry is best-effort: a failing span never fails the request.
    None values are skipped (OTel attributes cannot be None)."""
    try:
        for key, value in attributes.items():
            if value is None:
                continue
            span.set_attribute(key, value)
    except Exception:
        pass


_INTERNAL_ERROR = "Sorry, something went wrong on my side. Please try again."


def _recursion_message(limit: int) -> str:
    return (f"I stopped after {limit} tool steps without reaching an answer. "
            "Try a more specific question.")


class ChatTurn:
    """One chat turn: routing, translation, and the bookkeeping after the
    agent answers. The endpoint drives the agent call itself."""

    def __init__(self, state, req: ChatRequest, span, endpoint: str, channel: str) -> None:
        self._state = state
        self._req = req
        self._span = span
        self._endpoint = endpoint
        self._channel = channel
        self._language = state.language
        self.inbound = None
        self.facts = RequestFacts()
        self.hassil = None
        trace_id = span.get_span_context().trace_id
        self.request_id = format(trace_id, "032x") if trace_id else None

    @property
    def is_spoken(self) -> bool:
        """True when the caller said the reply will be spoken (Assist)."""
        return normalize_channel(self._req.channel) == ASSIST_CHANNEL

    def wants_router(self) -> bool:
        """Commands are answered deterministically, in English, at any time."""
        return CommandRouter.is_command(self._req.message)

    def llm_is_down(self) -> bool:
        llm_health = getattr(self._state, "llm_health", None)
        return llm_health is not None and llm_health.is_down

    @property
    def reply_language(self) -> str:
        """The language the reply is in: English when nothing was
        translated or translating it failed."""
        if self.inbound is None or self.inbound.error:
            return "en"
        return self.inbound.language

    async def router_reply(self) -> Reply:
        """The router's answer to the raw message (a command)."""
        return await self._route(self._req.message)

    async def _route(self, text: str, english: str | None = None) -> Reply:
        """The router's answer, or the generic offline reply if it fails —
        a router bug must never turn into a 500."""
        llm_health = getattr(self._state, "llm_health", None)
        try:
            reply = await self._state.router.handle(text, self._req.thread_id, english=english)
        except Exception:
            log.exception("degraded: router failed")
            reply = None
        if reply is None:
            reply = Reply(offline_message(llm_health), "degraded")
        if self.is_spoken:
            reply.text = to_spoken_text(reply.text)
        _set_span(self._span, **{C.GOSLING_PATH: reply.kind})
        return reply

    async def degraded_reply(self) -> Reply:
        """Free text while the LLM is down, without the agent graph or the
        checkpoint. A HassIL hit runs its action directly; anything else goes
        to the router with both the user's original words (action names may
        be non-English) and their English translation (for the fast path).
        lang-mt runs on its own host, so it still detects the language and
        translates the reply; it fails open."""
        await self.resolve_context()
        if await self.translate_in():
            reply = await self._hassil_reply()
        else:
            reply = await self._route(self._req.message, self.inbound.english_text)
        return await self._translate_reply(reply)

    async def _hassil_reply(self) -> Reply:
        """Never falls back to the router: the action may already have run."""
        try:
            reply = await self._state.router.run_hassil(self.hassil.as_call(),
                                                        self._req.thread_id)
        except Exception:
            log.exception("degraded: hassil call failed")
            reply = Reply(_INTERNAL_ERROR, "hassil")
        if self.is_spoken:
            reply.text = to_spoken_text(reply.text)
        _set_span(self._span, **{C.GOSLING_PATH: "hassil"})
        return reply

    async def _translate_reply(self, reply: Reply) -> Reply:
        """Translate a degraded reply into the user's language, keeping the
        English in reply.text_en. lang-mt fails open, so a dead lang-mt
        leaves the reply in English."""
        english = reply.text
        translated = await self._language.outbound(english, self.inbound)
        set_language_attributes(self._span, self._language, self.inbound,
                                reply_native=translated)
        _set_span(self._span, **{C.GOSLING_OUTPUT_TEXT: english})
        reply.text = translated
        if translated != english:
            reply.text_en = english
        return reply

    async def translate_in(self) -> bool:
        """Translate the user's message into self.inbound; everything after
        this is English. A HassIL match on the user's own words skips
        translation; returns whether one did."""
        matched = await self._match_hassil()
        if matched:
            self.inbound = Inbound(
                english_text=self.hassil.english,
                language=self.hassil.language,
                confidence=1.0,
                original_text=self._req.message,
                translated=False,
                source="hassil",
            )
            self._language.remember_language(self._req.thread_id, self.hassil.language)
        else:
            self.inbound = await self._language.inbound(
                self._req.message, self._req.thread_id, self.facts.person_entity_id
            )
        set_language_attributes(self._span, self._language, self.inbound)
        _set_span(self._span, **{
            C.GOSLING_INPUT_TEXT: self.inbound.english_text,
            C.GOSLING_ENDPOINT: self._endpoint,
            C.GOSLING_CHANNEL: self._channel,
        })
        return matched

    async def _match_hassil(self) -> bool:
        """Match the untranslated message against the HassIL templates.
        Fails open: any error is a miss and the turn goes on as usual."""
        matcher = getattr(self._state, "hassil", None)
        if matcher is None:
            return False
        if not hassil_runs(self._state.settings, getattr(self._state, "enabled_tools", None)):
            return False
        try:
            self.hassil = await asyncio.to_thread(
                matcher.match, self._req.message,
                area_id=self.facts.area_id, area_name=self.facts.area_name,
            )
        except Exception:
            log.warning("hassil: match failed; continuing without it", exc_info=True)
            self.hassil = None
        if self.hassil is None:
            return False
        _set_span(self._span, **{
            C.GOSLING_HASSIL_INTENT: self.hassil.intent,
            C.GOSLING_HASSIL_LANGUAGE: self.hassil.language,
        })
        return True

    async def resolve_context(self) -> None:
        """Resolve the forwarded ids to an area and a speaker. Fails open: a
        slow or failing lookup leaves the facts empty."""
        context = self._req.context
        ctx = getattr(self._state, "ctx", None)
        if context is None:
            return
        _set_span(self._span, **{
            C.GOSLING_DEVICE_ID: context.device_id,
            C.GOSLING_SATELLITE_ID: context.satellite_id,
        })
        if ctx is None:
            return
        started = time.monotonic()
        status = "resolved"
        try:
            self.facts = await asyncio.wait_for(
                resolve_request_facts(ctx, context.device_id, context.user_id),
                timeout=_CONTEXT_TIMEOUT_S,
            )
        except TimeoutError:
            log.debug("chat: request context timed out")
            status = "timeout"
            self.facts = RequestFacts()
        except Exception:
            log.debug("chat: request context not resolved", exc_info=True)
            status = "error"
            self.facts = RequestFacts()
        _set_span(self._span, **{
            C.GOSLING_CONTEXT_AREA: self.facts.area_id,
            C.GOSLING_CONTEXT_PERSON: self.facts.person_entity_id,
            C.GOSLING_CONTEXT_DURATION_MS: round((time.monotonic() - started) * 1000),
            C.GOSLING_CONTEXT_STATUS: status,
        })

    def configurable(self) -> dict:
        configurable = scope_configurable(self.inbound.language, channel=self._req.channel)
        configurable.update(facts_configurable(self.facts))
        if self.hassil is not None:
            configurable[HASSIL_CALL_KEY] = self.hassil.as_call()
        return configurable

    async def finish(self, reply_en: str) -> tuple[str, str | None]:
        """Translate the agent's English answer back. Returns the reply and
        the English text (None when nothing was translated). A spoken
        reply loses its markdown first, so lang-mt and TTS get plain text;
        the history overlay and telemetry keep what the model wrote, which
        is what the checkpoint holds."""
        outgoing_en = reply_en
        if self.is_spoken and isinstance(reply_en, str):
            outgoing_en = to_spoken_text(reply_en)
        reply = await self._language.outbound(outgoing_en, self.inbound)
        set_language_attributes(self._span, self._language, self.inbound, reply_native=reply)
        self._record_native_turn(reply_en, reply)
        path = first_step_path.get()
        _set_span(self._span, **{C.GOSLING_OUTPUT_TEXT: reply_en, C.GOSLING_PATH: path})
        if reply == outgoing_en:
            return reply, None
        return reply, outgoing_en

    def _record_native_turn(self, reply_en: str, reply: str) -> None:
        """Keep the native texts for /api/history; English stays in the graph."""
        overlay = getattr(self._state, "lang_overlay", None)
        inbound = self.inbound
        if overlay is None or inbound.language == "en":
            return
        overlay.record(
            self._req.thread_id,
            language=inbound.language,
            original_text=inbound.original_text,
            english_text=inbound.english_text,
            reply_en=reply_en,
            reply_native=reply if reply != reply_en else None,
        )

    async def after_outage(self, exc: Exception, hold_s: float | None = None) -> Reply:
        """The LLM died mid-turn: mark it down (held for hold_s when the
        server said it is busy) and answer in degraded mode.
        The router gets the original text (action names may be
        non-English) and its English translation (for the fast path); the
        reply is translated back."""
        llm_health = getattr(self._state, "llm_health", None)
        if llm_health is not None:
            llm_health.mark_down(exc, hold_s=hold_s)
        agent = self._state.agent
        thread_id = self._req.thread_id
        tool_registry = getattr(self._state, "tool_registry", None)
        if tool_registry is not None and await ran_action_this_turn(agent, thread_id, tool_registry):
            text = ("I started on that, but my language model went offline before I "
                    "could finish. Check the result before trying again. "
                    + offline_message(llm_health))
            return await self._translate_reply(Reply(text, "degraded"))
        await close_dangling_turn(agent, thread_id)
        reply = await self._route(self._req.message, self.inbound.english_text)
        return await self._translate_reply(reply)


@router.post("/api/chat", response_model=ChatResponse)
async def chat(req: ChatRequest, request: Request) -> ChatResponse:
    log.info("chat thread=%s len=%d", req.thread_id, len(req.message))
    state = request.app.state
    tracer = get_tracer()

    with tracer.start_as_current_span(C.SPAN_INVOKE_AGENT) as span:
        turn = ChatTurn(state, req, span, "/api/chat", req.channel or "assist")
        if turn.wants_router():
            reply = await turn.router_reply()
            _set_span(span, **{C.GOSLING_OUTCOME: "ok"})
            return ChatResponse(reply=reply.text, degraded=True, language="en")
        if turn.llm_is_down():
            reply = await turn.degraded_reply()
            _set_span(span, **{C.GOSLING_OUTCOME: "ok"})
            return ChatResponse(reply=reply.text, request_id=turn.request_id,
                                reply_en=reply.text_en, degraded=True,
                                language=turn.reply_language)

        await turn.resolve_context()
        await turn.translate_in()
        english = turn.inbound.english_text
        configurable = {"thread_id": req.thread_id}
        configurable.update(turn.configurable())
        try:
            result = await state.agent.ainvoke(
                {"messages": [{"role": "user", "content": english}]},
                config={
                    "configurable": configurable,
                    "recursion_limit": state.settings.recursion_limit,
                },
            )
            reply, reply_en = await turn.finish(visible_reply(result["messages"][-1]))
            _set_span(span, **{C.GOSLING_OUTCOME: "ok"})
            return ChatResponse(
                reply=reply,
                request_id=turn.request_id,
                language=turn.inbound.language,
                reply_en=reply_en,
            )

        except GraphRecursionError:
            await close_stopped_turn(state.agent, req.thread_id)
            _set_span(span, **{C.GOSLING_OUTCOME: "recursion_limit", C.GOSLING_PATH: "agent"})
            return ChatResponse(
                reply=_recursion_message(state.settings.recursion_limit),
                request_id=turn.request_id,
            )

        except Exception as exc:
            if is_llm_outage(exc):
                reply = await turn.after_outage(exc, hold_s=outage_hold_s(exc))
                _set_span(span, **{C.GOSLING_OUTCOME: "llm_unavailable"})
                return ChatResponse(reply=reply.text, request_id=turn.request_id,
                                    reply_en=reply.text_en, degraded=True,
                                    language=turn.reply_language)
            log.exception("chat: agent run failed")
            await close_dangling_turn(state.agent, req.thread_id)
            _set_span(span, **{C.GOSLING_OUTCOME: "error", C.GOSLING_PATH: "agent"})
            return ChatResponse(reply=_INTERNAL_ERROR, request_id=turn.request_id)


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event, separators=(',', ':'))}\n\n"


def _reply_frames(reply: Reply, request_id, language: str = "en") -> list[str]:
    frames = []
    for call in reply.tool_calls:
        frames.append(_sse({"type": "tool_call", "name": call["name"], "args": {}}))
        frames.append(_sse({"type": "tool_result", "name": call["name"],
                            "status": call["status"]}))
    frames.append(_sse({"type": "done", "reply": reply.text, "reply_en": reply.text_en,
                        "language": language, "degraded": True, "request_id": request_id}))
    return frames


@router.post("/api/chat/stream")
async def chat_stream(req: ChatRequest, request: Request) -> StreamingResponse:
    log.info("chat/stream thread=%s len=%d", req.thread_id, len(req.message))
    state = request.app.state
    tracer = get_tracer()

    async def sse() -> AsyncIterator[str]:
        outcome = "ok"
        span = tracer.start_span(C.SPAN_INVOKE_AGENT)
        try:
            with trace.use_span(span, end_on_exit=False):
                turn = ChatTurn(state, req, span, "/api/chat/stream", req.channel or "ui")
                if turn.wants_router():
                    reply = await turn.router_reply()
                    for frame in _reply_frames(reply, turn.request_id):
                        yield frame
                    return
                if turn.llm_is_down():
                    reply = await turn.degraded_reply()
                    for frame in _reply_frames(reply, turn.request_id, turn.reply_language):
                        yield frame
                    return

                await turn.resolve_context()
                await turn.translate_in()
                english = turn.inbound.english_text
                async for event in stream_events(
                    state.agent,
                    english,
                    req.thread_id,
                    state.settings.recursion_limit,
                    extra_configurable=turn.configurable(),
                ):
                    kind = event.get("type")
                    if kind == "done":
                        reply, reply_en = await turn.finish(event.get("reply", ""))
                        yield _sse({
                            **event,
                            "reply": reply,
                            "reply_en": reply_en,
                            "language": turn.inbound.language,
                            "request_id": turn.request_id,
                        })
                    elif kind == "error":
                        outcome = "error"
                        yield _sse({**event, "request_id": turn.request_id})
                    elif kind == "llm_unavailable":
                        outcome = "llm_unavailable"
                        reply = await turn.after_outage(
                            ConnectionError(event.get("error", "")), hold_s=event.get("hold_s"),
                        )
                        for frame in _reply_frames(reply, turn.request_id, turn.reply_language):
                            yield frame
                    else:
                        yield _sse(event)

        except GeneratorExit:
            outcome = "cancelled"
        except Exception:
            log.exception("chat/stream: agent run failed")
            await close_dangling_turn(state.agent, req.thread_id)
            outcome = "error"
            yield _sse({"type": "error", "message": _INTERNAL_ERROR})
        finally:
            _set_span(span, **{C.GOSLING_OUTCOME: outcome})
            span.end()

    return StreamingResponse(
        sse(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache"},
    )
