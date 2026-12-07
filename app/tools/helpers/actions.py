"""Checks that an action may be run by the agent: the single source for
trigger_action (acting now) and the schedule tools (acting later)."""

from __future__ import annotations

from app.constants import AI_AUTOMATION_PREFIX, AI_SCRIPT_PREFIX
from app.degraded.formatters import display_action_name
from app.needle.menu import fields_to_parameters
from app.tools.base import ToolResult, entity_domain


async def check_action(ctx, entity_id: str, params: dict) -> ToolResult | None:
    """None when *entity_id* with *params* may be triggered, else the error."""
    if entity_id == ctx.settings.notify_action:
        return ToolResult.error(
            "use_notify_user", "Send notifications with notify_user, not trigger_action."
        )
    domain = entity_domain(entity_id)
    if domain not in ("automation", "script"):
        return ToolResult.error(
            "invalid_params", "entity_id must start with 'automation.' or 'script.'"
        )
    ai_prefix = AI_AUTOMATION_PREFIX if domain == "automation" else AI_SCRIPT_PREFIX
    if not entity_id.startswith(ai_prefix):
        return ToolResult.error(
            "not_ai_controllable",
            f"{entity_id!r} is not an AI-controllable {domain}. Only "
            f"{domain}s whose entity_id starts with {ai_prefix!r} may be triggered.",
        )
    if domain == "automation":
        if params:
            return ToolResult.error("invalid_params", "automations do not take parameters.")
        return await _refuse_turned_off(ctx, entity_id)
    return await _validate_script_params(ctx, entity_id.split(".", 1)[1], params)


async def _refuse_turned_off(ctx, entity_id: str) -> ToolResult | None:
    """HA runs automation.trigger even on an automation turned off in its UI;
    off means the user does not want it run, now or later. The message names
    the automation by its friendly name: the no-LLM tiers read error
    messages to the user verbatim, and a raw id must never be shown, spoken
    or translated."""
    state = await ctx.rest.get_state(entity_id)
    if state.get("state") != "off":
        return None
    name = (state.get("attributes") or {}).get("friendly_name") or "That automation"
    name = display_action_name(name, entity_id)
    return ToolResult.error("action_disabled", f"{name} is turned off in Home Assistant.")


async def _validate_script_params(ctx, object_id: str, provided: dict):
    try:
        cfg = await ctx.rest.get_script_config(object_id)
    except Exception:
        return None  # can't validate -> let the script's guards handle it
    if cfg is None:
        return None
    schema = fields_to_parameters(cfg.get("fields") or {})
    declared = set(schema.get("properties", {}))
    unknown = set(provided) - declared
    if unknown:
        return ToolResult.error(
            "invalid_params", f"unknown parameter(s): {', '.join(sorted(unknown))}")
    missing = set(schema.get("required", [])) - set(provided)
    if missing:
        return ToolResult.error(
            "invalid_params", f"missing required parameter(s): {', '.join(sorted(missing))}")
    return None
