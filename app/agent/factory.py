"""Builds the agent: LLM + tier-filtered tools + middleware that keeps a
small model healthy (history trimmed to a token budget, current time appended
to the latest user turn on every call)."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from langchain.agents import create_agent
from langchain_core.messages import SystemMessage
from langchain_core.messages.utils import count_tokens_approximately
from langchain_core.utils.function_calling import convert_to_openai_tool
from app.agent.memory import BoundedMemorySaver

from app.agent.llm import build_llm
from app.agent.middleware import build_middleware
from app.agent.middleware.action_match_middleware import ActionRowsProvider
from app.agent.middleware.watched_entities import WATCHED_ENTITIES_CAP
from app.config import Settings
from app.constants import AI_AUTOMATION_PREFIX_ACTION, AI_SCRIPT_PREFIX_ACTION
from app.needle.menu import every_action_menu
from app.skills import list_skills
from app.telemetry.snapshots import register_prompt, register_toolset
from app.tools.adapter import LoopGuard, build_tools
from app.tools.context import ToolContext
from app.tools.registry import ToolRegistry

log = logging.getLogger("agent.factory")

_TEMPLATE_ALLOWANCE = 200
_MIN_HISTORY_BUDGET = 1024
_PER_CALL_LINES_ALLOWANCE = 160
_PER_WATCHED_ENTITY_TOKENS = 20

_ACTION_ROWS_TTL_S = 60

_BASE_PROMPT = (
    "You are an assistant for this Home Assistant instance. "
    "Answer questions about the home using the available tools, and always "
    "look up real data with tools instead of guessing. "
    "Once a tool returns an answer, do not overthink it — present the "
    "information as you found it. "
    "Be concise and factual, follow instructions precisely, and do not do "
    "anything extra that wasn't asked."
)

_TOOL_ROUTING_HEADER = "\n\nCHOOSING A TOOL:\n"

_TOOL_ROUTING: tuple[tuple[frozenset[str], str], ...] = (
    (
        frozenset({"search_entities"}),
        "- A name/keyword you must resolve to an entity → search_entities to get the "
        "entity_id; ",
    ),
    (
        frozenset({"get_entity_state"}),
        "if the exact entity_id is already given, get_entity_state directly.\n",
    ),
    (
        frozenset({"list_devices"}),
        "- 'What's in <room>' / 'what devices are in <room>' / 'what do I have' → "
        "list_devices (device-level; pass area= for one room). ",
    ),
    (
        frozenset({"get_areas"}),
        "get_areas ONLY for the list of room names or the whole-home map. ",
    ),
    (
        frozenset(),
        "Never enumerate individual entities for a whole room.\n",
    ),
    (
        frozenset({"list_entities"}),
        "- The entities/sensors of ONE named device → list_entities(device=). "
        "Filtered fleets ('which lights are on') → list_entities with domain/state.\n",
    ),
    (
        frozenset({"get_battery_status"}),
        "- Battery questions → get_battery_status (already covers every device; no search first).\n",
    ),
    (
        frozenset({"get_activity"}),
        "- 'What happened' / 'did automation X fire' across the house → get_activity; ",
    ),
    (
        frozenset({"get_history"}),
        "'did device X run?' / state timeline of ONE entity over time → get_history.\n",
    ),
    (
        frozenset({"get_automations"}),
        "- Automations (enabled? triggers? config?) → get_automations.",
    ),
)


def _all_enabled(names: frozenset[str], enabled: set[str] | frozenset[str] | None) -> bool:
    return enabled is None or names <= enabled


def _tool_routing(enabled: set[str] | frozenset[str] | None) -> str:
    """The CHOOSING A TOOL block for this build's tool set (None = every tool).
    Built once per agent build, never per message: the prompt must stay
    byte-identical between calls for llama.cpp's prefix cache."""
    text = ""
    for names, fragment in _TOOL_ROUTING:
        if not _all_enabled(names, enabled):
            continue
        at_line_start = text == "" or text.endswith("\n")
        if at_line_start and not fragment.startswith("- "):
            fragment = "- " + fragment
        text += fragment
    text = text.rstrip("\n ")
    if not text:
        return ""
    return _TOOL_ROUTING_HEADER + text


def tool_names(tools) -> set[str]:
    """Names of built tools (anything with a `.name`)."""
    names = set()
    for tool in tools:
        names.add(tool.name)
    return names


_MEMORY_NOTES = (
    "\n\nDOING THINGS LATER: you cannot create automations, and you never need to. "
    "When the user wants something to happen LATER - 'once/when/after X happens, do Y' "
    "or 'at 18:00 / in 20 minutes, do Y' - schedule it instead of creating an automation: "
    "schedule_on_state_change when a device changes state, schedule_at_time for a clock "
    "time. Do NOT act now. If one action from list_actions does it, pass its entity_id as "
    "action_entity_id (and action_params) - call list_actions first if you need to. Put "
    "anything the user wants to be told in reminder. Only if no single action fits, set "
    "no_single_action=true: you will be called back with an [EVENT] message and carry "
    "out the instruction yourself. Confirm in one sentence what you scheduled. Messages that "
    "start with [EVENT] come from the home itself: follow them exactly. Never tell the "
    "user to create an automation for this."
)


def build_system_prompt(
    settings: Settings, skills_dir: Path, enabled: set[str] | frozenset[str] | None = None,
) -> str:
    prompt = _BASE_PROMPT
    if settings.skills_enabled:
        metas = list_skills(skills_dir)
        if metas:
            skill_lines = []
            for meta in metas:
                skill_lines.append(f"- {meta.name}: {meta.description}")
            lines = "\n".join(skill_lines)
            prompt += (
                "\n\nSKILL PLAYBOOKS — step-by-step guides for TROUBLESHOOTING and DIAGNOSIS "
                "only (e.g. an automation didn't fire, a device stopped responding). "
                "Diagnosing why an automation failed → load_skill. "
                "ONLY when the request is to diagnose or troubleshoot a problem, make your "
                "first tool call load_skill(name) using a name exactly from this list. "
                "For ordinary requests — listing things, checking states or history, running "
                "or toggling devices — do NOT load a skill; use the other tools directly:\n"
                + lines
            )
    action_tools = frozenset({"list_actions", "trigger_action"})
    if settings.max_tier >= 2 and _all_enabled(action_tools, enabled):
        prompt += (
            "\n\nACTIONS (to do NOW): real-world actions (turning on lights, stopping the "
            "vacuum, etc.) can only be performed by triggering AI-controllable automations "
            "or scripts - entity_ids starting with 'automation.ai_' or 'script.ai_'. You "
            "cannot control lights, switches, or other entities directly. To act now, first "
            "call list_actions, then trigger the matching one with trigger_action. If none "
            "matches, tell the user the action is not possible yet. Every action also "
            "requires the home's AI-actions switch to be on, or it is refused. If the user "
            "wants it to happen LATER (when something happens, or at a time), this section "
            "does not apply - see DOING THINGS LATER."
        )
    note_tools = frozenset({"schedule_on_state_change", "schedule_at_time"})
    if (settings.watched_entities or settings.clock_entity) and _all_enabled(note_tools, enabled):
        prompt += _MEMORY_NOTES
    prompt += _tool_routing(enabled)
    extra = settings.extra_instructions.strip()
    if extra:
        prompt += "\n\nHOUSEHOLD INSTRUCTIONS:\n" + extra
    return prompt


def _register_snapshots(conn, base_prompt: str, tools) -> None:
    """Record what this build offers the model. Idempotent per content hash,
    so a rebuild with unchanged tools writes nothing."""
    try:
        register_prompt(conn, base_prompt)
        register_toolset(conn, tools)
    except Exception:
        log.warning("telemetry: snapshot registration failed (non-fatal)", exc_info=True)


def _action_rows_provider(ctx: ToolContext, tools) -> ActionRowsProvider | None:
    """Every action, each marked whether it carries EXACT-MATCH, for the
    strict action matcher; or None when this agent cannot trigger actions."""
    if "trigger_action" not in tool_names(tools):
        return None
    prefixes = (AI_AUTOMATION_PREFIX_ACTION, AI_SCRIPT_PREFIX_ACTION)
    menu_provider = ctx.action_menu
    if menu_provider is None:
        menu_provider = every_action_menu(
            ctx.rest, ctx.ws, ctx.settings.notify_action, prefixes=prefixes,
            ttl_s=_ACTION_ROWS_TTL_S, skip_disabled=True,
        )
    return ActionRowsProvider(menu_provider, prefixes=prefixes)


def history_budget(settings: Settings, base_prompt: str, tools) -> int:
    """Tokens left for the trimmed history: the context window minus the
    reply (num_predict) minus what rides on every call and the trimmer never
    sees (system prompt + tool schemas, counted the way the trimmer counts,
    plus allowances for the per-call lines and the watched-entities block)."""
    schemas = []
    for tool in tools:
        schemas.append(convert_to_openai_tool(tool))
    fixed_text = base_prompt + "\n" + json.dumps(schemas, separators=(",", ":"))
    measured = count_tokens_approximately([SystemMessage(content=fixed_text)])
    measured += _TEMPLATE_ALLOWANCE + _PER_CALL_LINES_ALLOWANCE
    watched = len(settings.watched_entities)
    if 0 < watched <= WATCHED_ENTITIES_CAP:
        measured += watched * _PER_WATCHED_ENTITY_TOKENS
    budget = settings.num_ctx - settings.num_predict - measured
    log.info("context: num_ctx=%d num_predict=%d prompt_and_schemas=%d history_budget=%d",
             settings.num_ctx, settings.num_predict, measured, budget)
    if budget < _MIN_HISTORY_BUDGET:
        log.warning(
            "context: num_ctx=%d is too small for num_predict=%d plus %d tokens of prompt "
            "and tool schemas; history budget floored at %d, the server will truncate",
            settings.num_ctx, settings.num_predict, measured, _MIN_HISTORY_BUDGET)
        budget = _MIN_HISTORY_BUDGET
    return budget


def build_agent(
    settings: Settings, ctx: ToolContext, registry: ToolRegistry, checkpointer=None, fast_path=None,
    telemetry=None, enabled=None, fast_path_health=None,
):
    """Build the agent.

    Args:
        telemetry: Optional tuple ``(tracer, store_conn)``.  The tracer is
            forwarded to ``TelemetryMiddleware``.  ``store_conn`` (may be
            None) receives the prompt and toolset snapshots of this build and
            the fast path's menu snapshots.
        enabled: Optional set of tool names to offer (see
            ``ToolRegistry.resolve_enabled``). ``None`` builds every tool allowed
            by tier, which is the current behaviour.
        fast_path_health: ServiceHealth of the fast-path service; the
            middleware skips classification while it is down.
    """
    llm = build_llm(settings)
    guard = LoopGuard()
    tools = build_tools(ctx, registry, settings.max_tier, guard=guard, enabled=enabled)
    base_prompt = build_system_prompt(settings, ctx.skills_dir, tool_names(tools))
    budget = history_budget(settings, base_prompt, tools)

    telemetry_tracer = None
    telemetry_store_conn = None
    if telemetry is not None:
        telemetry_tracer, telemetry_store_conn = telemetry
    if telemetry_store_conn is not None:
        _register_snapshots(telemetry_store_conn, base_prompt, tools)

    return create_agent(
        model=llm,
        tools=tools,
        middleware=build_middleware(
            settings,
            guard,
            base_prompt,
            budget,
            fast_path=fast_path,
            telemetry_tracer=telemetry_tracer,
            telemetry_store_conn=telemetry_store_conn,
            rest=ctx.rest,
            fast_path_health=fast_path_health,
            ws=ctx.ws,
            action_rows=_action_rows_provider(ctx, tools),
            enabled_tools=tool_names(tools),
        ),
        checkpointer=checkpointer or BoundedMemorySaver(),
    )
