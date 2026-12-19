"""The degraded-mode front door, consulted by both chat endpoints.

Slash commands are always handled here. Free text is handled here only while
the LLM is down: deferral guard -> fast path (if its service is up) -> fuzzy
action matcher -> "LLM offline" message. Returns None to let the agent
answer. The question check and the fast path read the English text (Needle
only knows English); the deferral guard reads both texts; the matcher tries
the user's own words first (action names may be in their language), then
the English. ChatTurn matches HassIL templates before calling in, and runs
a hit through run_hassil. Replies are English (ChatTurn translates
free-text replies) and never touch the conversation thread.
"""

from __future__ import annotations

import logging

from app.agent.llm_health import is_fast_path_outage
from app.agent.middleware.fast_path_middleware import has_deferral_cue
from app.degraded import Reply
from app.degraded.commands import (
    cmd_actions,
    cmd_cancel,
    cmd_help,
    cmd_notes,
    cmd_run,
    list_action_rows,
    run_action_row,
)
from app.degraded.formatters import format_did_you_mean, format_trigger
from app.tools.helpers.confirmations import display_action_name
from app.degraded.matcher import match_action, starts_as_question
from app.degraded.tools import ToolRunner

log = logging.getLogger("agent.degraded")

DEFERRAL_REPLY = "I can't schedule things while my language model is offline. Try again later."


def offline_message(llm_health) -> str:
    since = ""
    if llm_health is not None:
        since = f" (since {llm_health.since_hhmm()})"
    return (
        f"My language model is offline{since}, so I can only handle simple commands "
        "right now. Try /actions, /run <name>, or /help."
    )


class CommandRouter:
    def __init__(self, ctx, tool_registry, enabled, llm_health, fast_path=None, fp_health=None) -> None:
        self._ctx = ctx
        self._registry = tool_registry
        self._enabled = enabled
        self._llm_health = llm_health
        self._fast_path = fast_path
        self._fp_health = fp_health

    @staticmethod
    def is_command(text: str) -> bool:
        return text.strip().startswith("/")

    async def handle(self, text: str, thread_id: str,
                     english: str | None = None) -> Reply | None:
        """*english* is *text* translated to English; None or blank when it
        already is (or translating it failed)."""
        stripped = text.strip()
        runner = ToolRunner(self._ctx, self._registry, self._enabled, thread_id)
        if stripped.startswith("/"):
            reply_text = await self._command(stripped, runner)
            return Reply(reply_text, "command", runner.calls)
        if self._llm_health is not None and self._llm_health.is_down:
            english_text = stripped
            if english is not None and english.strip():
                english_text = english.strip()
            reply_text = await self._fallback(stripped, english_text, runner)
            return Reply(reply_text, "degraded", runner.calls)
        return None

    async def run_hassil(self, call: dict, thread_id: str) -> Reply:
        """Run a HassIL match ChatTurn resolved, without the agent graph: the
        trigger_action call goes through the adapter (gate + audit), and the
        reply is the same confirmation sentence the other paths give."""
        runner = ToolRunner(self._ctx, self._registry, self._enabled, thread_id)
        params = call.get("params") or {}
        envelope = await runner.run(
            "trigger_action", {"entity_id": call["entity_id"], "params": params},
        )
        name = display_action_name(call.get("name") or "", call["entity_id"])
        return Reply(format_trigger(envelope, name, params), "hassil", runner.calls)

    async def _command(self, text: str, runner) -> str:
        parts = text[1:].split(maxsplit=1)
        name = ""
        if parts:
            name = parts[0].lower()
        arg = ""
        if len(parts) > 1:
            arg = parts[1]
        if name == "actions":
            return await cmd_actions(arg, runner)
        if name == "run":
            return await cmd_run(arg, runner)
        if name == "notes":
            return await cmd_notes(arg, runner)
        if name == "cancel":
            return await cmd_cancel(arg, runner)
        return await cmd_help(arg, runner, self._llm_health)

    async def _fallback(self, text: str, english: str, runner) -> str:
        if has_deferral_cue(text) or has_deferral_cue(english):
            return DEFERRAL_REPLY
        fast = await self._try_fast_path(english, runner)
        if fast is not None:
            return fast
        if runner.has("list_actions") and runner.has("trigger_action"):
            rows = await list_action_rows(runner)
            if isinstance(rows, list):
                match = match_action(text, rows)
                no_match = match.winner is None and not match.candidates
                if no_match and english != text:
                    match = match_action(english, rows)
                if match.winner is not None:
                    return await run_action_row(match.winner, {}, runner)
                if match.candidates:
                    return format_did_you_mean(match.candidates, rows)
        return offline_message(self._llm_health)

    async def _try_fast_path(self, text: str, runner) -> str | None:
        if self._fast_path is None or not runner.has("trigger_action"):
            return None
        if self._fp_health is not None and self._fp_health.is_down:
            return None
        if starts_as_question(text):
            return None
        backend, menu_provider = self._fast_path
        try:
            menu = await menu_provider.get()
            if not menu.items:
                return None
            decision = await backend.classify(text, menu)
        except Exception as exc:
            if self._fp_health is not None and is_fast_path_outage(exc):
                self._fp_health.mark_down(exc)
            log.warning("degraded: fast path failed (%s); trying the matcher", exc)
            return None
        threshold = self._ctx.settings.fast_path_confidence_threshold
        if decision.entity_id is None or decision.confidence < threshold:
            return None
        item = None
        for candidate in menu.items:
            if candidate.entity_id == decision.entity_id:
                item = candidate
                break
        if item is None:
            return None
        required = item.parameters.get("required") or []
        for key in required:
            if key not in decision.arguments:
                return None
        envelope = await runner.run(
            "trigger_action", {"entity_id": item.entity_id, "params": decision.arguments},
        )
        return format_trigger(envelope, display_action_name(item.name, item.entity_id),
                              decision.arguments)
