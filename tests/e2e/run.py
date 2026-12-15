"""End-to-end check of the tiers that answer without a model, against live
HA. Every case runs twice through the real HTTP-edge code (`ChatTurn`):

- down: the LLM is marked down, so the turn takes the degraded path the
  add-on takes during an outage (HassIL, deferral guard, Needle, fuzzy
  matcher, offline reply).
- up: the turn is translated in like a normal one, then the agent's no-LLM
  middlewares (HassIL, action match, Needle fast path, pre-fetch) decide in
  production order; `none` means the model would have been called.

Nothing in the home is triggered: service calls go to a recording stand-in,
the real REST client underneath has no write domains at all, and the
AI-actions switch reads as on. The LLM client is never built (its
constructor raises). Needle and lang-mt are the live services the settings
point at. Usage:

    uv run python -m tests.e2e.run                       # uses .env settings
    uv run python -m tests.e2e.run --needle-url http://host:8765 --lang-mt-url http://host:10100
    uv run python -m tests.e2e.run --only hassil_ --save  # results to .e2e/
    uv run python -m tests.e2e.run --menu                 # what the home offers
"""

import argparse
import asyncio
import json
import os
import sys
import time
from contextlib import AsyncExitStack, contextmanager
from datetime import datetime
from pathlib import Path
from dataclasses import dataclass, field, replace

import yaml
from dotenv import dotenv_values
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables.config import var_child_runnable_config
from opentelemetry import trace

from app import startup
from app.agent.factory import _action_rows_provider, tool_names
from app.agent.middleware import build_middleware
from app.agent.middleware import (
    ActionMatchMiddleware,
    ActionReplyMiddleware,
    ContextWindowMiddleware,
    FastPathMiddleware,
    HassilMiddleware,
    HistoryCapMiddleware,
    LoopGuardResetMiddleware,
    PerCallLinesMiddleware,
    PreFetchMiddleware,
    ToolSubsetMiddleware,
)
from app.agent.middleware.telemetry_middleware import TelemetryMiddleware
from app.agent.middleware.telemetry_middleware import synthetic_path
from app.agent.run_scope import RequestFacts
from app.api.chat import ChatRequest, ChatTurn, RequestContext
from app.config import load_settings
from app.degraded.router import DEFERRAL_REPLY, CommandRouter
from app.ha.rest import RestClient
from app.health import DOWN, ServiceHealth
from app.intents import build_hassil_matcher
from app.i18n.refresh import refresh_glossary_once
from app.tools.adapter import LoopGuard, build_tools

CASES_FILE = Path(__file__).parent / "cases.yaml"
LOCAL_CASES_FILE = Path(__file__).parent / "cases.local.yaml"
RESULTS_DIR = Path(__file__).parent.parent.parent / ".e2e"

FIRST_STEP_LAYERS = (ToolSubsetMiddleware, HassilMiddleware, ActionMatchMiddleware,
                     FastPathMiddleware, PreFetchMiddleware)
"""The layers that decide the first step without a model, run in
build_middleware's order. ToolSubset is kept because it narrows the tools
pre-fetch sees."""

PASS_THROUGH_LAYERS = (ContextWindowMiddleware, LoopGuardResetMiddleware, HistoryCapMiddleware,
                       TelemetryMiddleware, ActionReplyMiddleware, PerCallLinesMiddleware)
"""Layers that only shape the prompt or act after a tool result; they never
answer a first step on their own."""


@dataclass
class FirstStepRequest:
    """The fields of langchain's ModelRequest the first-step layers read;
    ``override`` mirrors ModelRequest's, which ToolSubset calls."""

    messages: list
    tools: list
    runtime: object = None
    state: dict = field(default_factory=dict)

    def override(self, **overrides):
        return replace(self, **overrides)


class LlmBuilt(AssertionError):
    """The suite promises zero LLM calls; building a client breaks it."""


@contextmanager
def no_llm_client():
    """Make any attempt to build the chat model fail loudly."""
    from langchain_openai import ChatOpenAI

    original = ChatOpenAI.__init__

    def refuse(self, *args, **kwargs):
        raise LlmBuilt("the e2e suite must not build an LLM client")

    ChatOpenAI.__init__ = refuse
    try:
        yield
    finally:
        ChatOpenAI.__init__ = original


class RecordingRest:
    """The real REST client for reads; writes are recorded, not sent. The
    AI-actions switch reads as on, so the gate never hides a routing result."""

    def __init__(self, rest: RestClient, switch: str) -> None:
        self._rest = rest
        self._switch = switch
        self.calls: list[dict] = []

    def __getattr__(self, name):
        return getattr(self._rest, name)

    async def get_state(self, entity_id: str) -> dict:
        if entity_id == self._switch:
            return {"entity_id": entity_id, "state": "on", "attributes": {}}
        return await self._rest.get_state(entity_id)

    async def call_service(self, domain, service, entity_id=None, data=None) -> list:
        self.calls.append({"domain": domain, "service": service,
                           "entity_id": entity_id, "data": dict(data or {})})
        return []


class NeedleSpy:
    """The live Needle backend, remembering what it answered."""

    def __init__(self, backend) -> None:
        self._backend = backend
        self.name = backend.name
        self.decisions: list = []

    async def classify(self, text, menu):
        decision = await self._backend.classify(text, menu)
        self.decisions.append(decision)
        return decision


def _needle_note(spy: NeedleSpy, start: int) -> str:
    notes = []
    for decision in spy.decisions[start:]:
        target = decision.entity_id or "abstain"
        notes.append(f"needle→{target} {decision.confidence:.2f}")
    return ", ".join(notes)


def _service_to_call(service_call: dict) -> dict:
    """A recorded HA service call as the trigger_action call that made it."""
    entity_id = service_call["entity_id"]
    if entity_id is None:
        entity_id = f"{service_call['domain']}.{service_call['service']}"
    params = dict(service_call["data"])
    return {"tool": "trigger_action", "args": {"entity_id": entity_id, "params": params}}


def _subset_mismatch(expected, actual, where: str) -> str:
    """Why *actual* does not contain *expected*, or "" when it does. Strings
    compare case-insensitively (HA names vary in case)."""
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return f"{where}={actual!r}, expected {expected!r}"
        for key, value in expected.items():
            problem = _subset_mismatch(value, actual.get(key), f"{where}.{key}")
            if problem:
                return problem
        return ""
    if isinstance(expected, str) and isinstance(actual, str):
        if expected.lower() == actual.lower():
            return ""
    elif expected == actual:
        return ""
    return f"{where}={actual!r}, expected {expected!r}"


def grade(expected: dict | None, got: dict) -> str:
    """Why the outcome misses the expectation, or "" when it meets it."""
    if not expected:
        return ""
    if "tier" in expected and expected["tier"] != got["tier"]:
        return f"tier {got['tier']}, expected {expected['tier']}"
    want_call = expected.get("call")
    if want_call is None:
        return ""
    call = got.get("call")
    if call is None:
        return "no call"
    if want_call.get("tool") and want_call["tool"] != call["tool"]:
        return f"called {call['tool']}, expected {want_call['tool']}"
    return _subset_mismatch(want_call.get("args") or {}, call["args"], "args")


class Harness:
    """The slice of app.state ChatTurn reads, built the way the lifespan
    builds it, with the LLM down and writes recorded."""

    def __init__(self, settings, ctx, registry, rest, enabled, hassil, language, fast_path,
                 spy) -> None:
        self.settings = settings
        self.ctx = ctx
        self.rest = rest
        self.enabled_tools = enabled
        self.hassil = hassil
        self.language = language
        self.spy = spy
        self.lang_overlay = None
        self.agent = None
        self.llm_health = ServiceHealth("llm", _never_up, initial=DOWN)
        self.router = CommandRouter(ctx, registry, enabled, self.llm_health, fast_path=fast_path)
        self.needle_answered = False
        router_fast_path = self.router._try_fast_path

        async def recording_fast_path(text, runner):
            answer = await router_fast_path(text, runner)
            self.needle_answered = answer is not None
            return answer

        self.router._try_fast_path = recording_fast_path
        tools = build_tools(ctx, registry, settings.max_tier, enabled=enabled)
        self.tools = tools
        middleware = build_middleware(
            settings, LoopGuard(), "", 0, fast_path=fast_path, rest=ctx.rest,
            ws=ctx.ws, action_rows=_action_rows_provider(ctx, tools),
            enabled_tools=tool_names(tools),
        )
        self.tiers = []
        for layer in middleware:
            if isinstance(layer, FIRST_STEP_LAYERS):
                self.tiers.append(layer)
            elif not isinstance(layer, PASS_THROUGH_LAYERS):
                raise SystemExit(f"{type(layer).__name__} is new to build_middleware; "
                                 "add it to FIRST_STEP_LAYERS or PASS_THROUGH_LAYERS")

    def turn(self, case: dict, facts: RequestFacts | None, mode: str) -> ChatTurn:
        context = None
        if case.get("device_id"):
            context = RequestContext(device_id=case["device_id"])
        req = ChatRequest(message=case["message"], thread_id=f"e2e-{case['id']}-{mode}",
                          channel=case.get("channel"), context=context)
        turn = ChatTurn(self, req, trace.INVALID_SPAN, "e2e", req.channel or "e2e")
        if facts is not None:
            turn.facts = facts
        return turn

    async def down(self, case: dict, facts: RequestFacts | None) -> dict:
        self.rest.calls.clear()
        self.needle_answered = False
        needle_start = len(self.spy.decisions) if self.spy else 0
        turn = self.turn(case, facts, "down")
        reply = await turn.degraded_reply()
        tier = _down_tier(reply, self.needle_answered)
        got = {"tier": tier, "reply": reply.text}
        if self.rest.calls:
            got["call"] = _service_to_call(self.rest.calls[-1])
        statuses = []
        for call in reply.tool_calls:
            if call["name"] == "trigger_action":
                statuses.append(call["status"])
        if statuses and statuses[-1] != "ok":
            got["action_status"] = statuses[-1]
        if turn.hassil is not None:
            got["language"] = turn.hassil.language
        elif turn.inbound is not None:
            got["language"] = turn.inbound.language
        if self.spy is not None:
            got["needle"] = _needle_note(self.spy, needle_start)
        return got

    async def up(self, case: dict, facts: RequestFacts | None) -> dict:
        needle_start = len(self.spy.decisions) if self.spy else 0
        turn = self.turn(case, facts, "up")
        await turn.resolve_context()
        await turn.translate_in()
        configurable = {"thread_id": turn._req.thread_id}
        configurable.update(turn.configurable())
        request = FirstStepRequest(messages=[HumanMessage(turn.inbound.english_text)],
                                   tools=list(self.tools))
        token = var_child_runnable_config.set({"configurable": configurable})
        try:
            message = await self._first_step(request)
        finally:
            var_child_runnable_config.reset(token)
        got = {"tier": "none", "english": turn.inbound.english_text}
        if message is not None:
            got["tier"] = synthetic_path(message.response_metadata.get("model_name"))
            call = message.tool_calls[0]
            got["call"] = {"tool": call["name"], "args": call["args"]}
        if self.spy is not None:
            got["needle"] = _needle_note(self.spy, needle_start)
        return got

    async def _first_step(self, request) -> AIMessage | None:
        """The synthetic first step the no-LLM tiers produce, or None when
        the request reaches the model."""
        async def model(_request):
            return None

        handler = model
        for layer in reversed(self.tiers):
            handler = _wrapped(layer, handler)
        return await handler(request)


def _wrapped(layer, inner):
    async def call(request):
        return await layer.awrap_model_call(request, inner)
    return call


async def _never_up() -> bool:
    return False


def _down_tier(reply, needle_answered: bool) -> str:
    """Which degraded step answered. An action that ran and came back with
    an error still counts for the step that chose it."""
    english = reply.text_en or reply.text
    if reply.kind == "hassil":
        return "hassil"
    if english == DEFERRAL_REPLY:
        return "deferral"
    if needle_answered:
        return "needle"
    for call in reply.tool_calls:
        if call["name"] == "trigger_action":
            return "matcher"
    if english.startswith("Did you mean"):
        return "did_you_mean"
    if "language model is offline" in english:
        return "offline"
    return "other"


def _dotenv(key: str) -> str:
    """*key* from the environment, else from .env (Settings ignores keys it
    has no field for, so they never reach os.environ)."""
    if os.environ.get(key):
        return os.environ[key]
    return dotenv_values(".env").get(key) or ""


def _run_settings(args):
    """The settings a full turn runs with: every no-LLM tier on, and nothing
    written to the add-on's audit log or checkpoint database (notes and the
    language overlay stay in memory)."""
    settings = load_settings()
    needle_url = args.needle_url or settings.fast_path_url or _dotenv("NEEDLE_REMOTE_URL")
    update = {
        "allow_actions": True,
        "hassil_enabled": True,
        "fast_path_enabled": bool(needle_url),
        "fast_path_url": needle_url,
        "language_layer_enabled": not args.no_language_layer,
        "audit_db_path": "",
        "checkpoint_db_path": "",
    }
    if args.lang_mt_url:
        update["lang_mt_url"] = args.lang_mt_url
    threshold = args.needle_threshold
    if threshold is None and _dotenv("NEEDLE_CONFIDENCE_THRESHOLD"):
        threshold = float(_dotenv("NEEDLE_CONFIDENCE_THRESHOLD"))
    if threshold is not None:
        update["fast_path_confidence_threshold"] = threshold
    return settings.model_copy(update=update)


async def _area_facts(ws, area: str) -> RequestFacts:
    areas = await ws.request_cached("config/area_registry/list")
    for entry in areas:
        if entry.get("area_id") == area or (entry.get("name") or "").lower() == area.lower():
            return RequestFacts(entry["area_id"], entry.get("name"), None, None)
    raise SystemExit(f"case area {area!r} is not an area in this home")


async def _print_menu(harness: Harness) -> None:
    menu = await harness.ctx.action_menu.get()
    print("actions (ai_*):")
    for item in menu.items:
        flags = []
        if item.exact_match:
            flags.append("EXACT-MATCH")
        if not item.enabled:
            flags.append("disabled")
        for rule in item.intents:
            flags.append(f"INTENT:{rule.intent}")
        fields = list((item.parameters.get("properties") or {}).keys())
        print(f"  {item.entity_id}  {item.name!r}  fields={fields}  {' '.join(flags)}")
    areas = await harness.ctx.ws.request_cached("config/area_registry/list")
    print("areas:", ", ".join(sorted(a["area_id"] for a in areas)))


def _line(label: str, got: dict) -> str:
    text = f"{label}={got['tier']}"
    call = got.get("call")
    if call:
        text += f" {call['tool']}({json.dumps(call['args'], ensure_ascii=False)})"
    if got.get("action_status"):
        text += f" → {got['action_status']}"
    if got.get("needle"):
        text += f" [{got['needle']}]"
    return text


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--needle-url", help="Needle service (default: fast_path_url / NEEDLE_REMOTE_URL)")
    parser.add_argument("--needle-threshold", type=float,
                        help="fast_path_confidence_threshold (default: NEEDLE_CONFIDENCE_THRESHOLD, else settings)")
    parser.add_argument("--lang-mt-url", help="lang-mt service (default: lang_mt_url)")
    parser.add_argument("--no-language-layer", action="store_true",
                        help="English only: no lang-mt, HassIL matches English only")
    parser.add_argument("--cases", help="case file (default: cases.local.yaml if present, else cases.yaml)")
    parser.add_argument("--only", help="run the cases whose id starts with this")
    parser.add_argument("--save", action="store_true", help="write results under .e2e/")
    parser.add_argument("--menu", action="store_true", help="print the home's actions and areas, then exit")
    parser.add_argument("-v", "--verbose", action="store_true", help="print replies and translations")
    args = parser.parse_args()

    settings = _run_settings(args)
    with no_llm_client():
        return await _run(settings, args)


async def _run(settings, args) -> int:
    """Wire HA through the production startup steps. The websocket is
    required, and the real REST client gets no write domains: writes go to
    RecordingRest. No LLM is ever built."""
    async with AsyncExitStack() as stack:
        client_cfg = settings.model_copy(update={"allow_actions": False})
        try:
            clients = await startup.start_ha_clients(client_cfg, stack, ws_required=True)
        except Exception as exc:
            raise SystemExit(f"cannot reach Home Assistant's websocket at {settings.ws_url}: {exc}")
        rest = RecordingRest(clients.rest, settings.ai_actions_switch)
        clients = replace(clients, rest=rest)
        notes = startup.start_note_store(settings, stack)
        language = startup.start_language_layer(settings, stack).adapter
        tools = await startup.build_tools(settings, clients, stack, notes=notes, language=language)
        if settings.fast_path_enabled and tools.fast_path is None:
            raise SystemExit(f"Needle fast path failed to build for {settings.fast_path_url}")
        ctx = tools.ctx
        ws = clients.ws
        spy = None
        router_fast_path = None
        if tools.fast_path is not None:
            spy = NeedleSpy(tools.fast_path[0])
            router_fast_path = (spy, tools.fast_path[1])
        hassil = build_hassil_matcher(settings)
        glossary = await refresh_glossary_once(language, ws, rest, settings.languages,
                                               hassil=hassil, action_menu=ctx.action_menu)
        if glossary is None:
            raise SystemExit("could not read the HA registries; HassIL has no names to match")
        harness = Harness(settings, ctx, tools.registry, rest, tools.enabled, hassil, language,
                          router_fast_path, spy)
        if args.menu:
            await _print_menu(harness)
            return 0
        return await _run_cases(harness, settings, args)


async def _run_cases(harness: Harness, settings, args) -> int:
    cases_file = CASES_FILE
    if args.cases:
        cases_file = Path(args.cases)
    elif LOCAL_CASES_FILE.exists():
        cases_file = LOCAL_CASES_FILE
    print(f"cases: {cases_file}")
    cases = yaml.safe_load(cases_file.read_text()) or []
    if args.only:
        selected = []
        for case in cases:
            if case["id"].startswith(args.only):
                selected.append(case)
        cases = selected
    if not cases:
        print("no cases to run")
        return 1
    print(f"HA {settings.ha_base_url} · needle {settings.fast_path_url or 'off'} "
          f"(threshold {settings.fast_path_confidence_threshold}) · "
          f"lang-mt {settings.lang_mt_url if settings.language_layer_enabled else 'off'} · "
          f"languages {settings.languages} · LLM: never built\n")
    output = {"started_at": datetime.now().isoformat(timespec="seconds"),
              "ha": settings.ha_base_url, "needle": settings.fast_path_url,
              "needle_threshold": settings.fast_path_confidence_threshold,
              "languages": settings.languages, "cases": {}}
    passed = 0
    t0 = time.monotonic()
    for case in cases:
        facts = None
        if case.get("area"):
            facts = await _area_facts(harness.ctx.ws, case["area"])
        start = time.monotonic()
        down = await harness.down(case, facts)
        up = await harness.up(case, facts)
        duration = time.monotonic() - start
        problems = []
        for label, got in (("down", down), ("up", up)):
            problem = grade(case.get(label), got)
            if problem:
                problems.append(f"{label}: {problem}")
        ok = not problems
        passed += ok
        status = "PASS" if ok else "FAIL"
        print(f"  {status}  {case['id']}  «{case['message']}»")
        print(f"        {_line('down', down)}")
        print(f"        {_line('up', up)}")
        for problem in problems:
            print(f"        ✗ {problem}")
        if args.verbose:
            print(f"        reply: {down['reply']}")
            print(f"        english: {up['english']}")
        output["cases"][case["id"]] = {
            "passed": ok, "problems": problems, "message": case["message"],
            "expected": {"down": case.get("down"), "up": case.get("up")},
            "down": down, "up": up, "duration_s": round(duration, 2),
        }
    elapsed = time.monotonic() - t0
    output["score"] = f"{passed}/{len(cases)}"
    output["elapsed"] = round(elapsed, 1)
    print(f"\nscore: {passed}/{len(cases)}  [{elapsed:.1f}s]")
    if args.save:
        RESULTS_DIR.mkdir(exist_ok=True)
        name = output["started_at"].replace(":", "-") + ".json"
        (RESULTS_DIR / name).write_text(json.dumps(output, indent=2, ensure_ascii=False))
        print(f"saved .e2e/{name}")
    return 0 if passed == len(cases) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
