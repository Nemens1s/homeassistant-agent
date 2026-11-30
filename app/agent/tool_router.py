"""Per-query tool subsetting.

17 tool schemas on every call is a heavy, permanent context tax on a small model
and a real driver of wrong selections. This narrows the menu to the latest user
message: a small CORE of general-purpose tools is always offered, and specialized
"intent shortcut" tools are added only when their keywords appear.

Design constraint: subsetting decides *availability*, never *choice*. It must never
hide a tool the model legitimately needs, so the general query tools
(search/list/state) stay in CORE as a fallback — a missed keyword degrades to a
slightly slower path, never a dead end. When in doubt it exposes more, not less.

Invariant: every phrase quoted in factory._TOOL_ROUTING must trigger the tool it
points at (or that tool is in CORE_TOOLS). The system prompt is fixed per build,
so the routing block cannot follow the per-message subset; instead the keywords
here must cover its examples. tests/test_tool_router.py checks this.
"""

from __future__ import annotations

# Always offered: general-purpose querying + the action discover/trigger pair.
# These cover any request even when no specialized keyword matches, so hiding a
# shortcut can only cost a step, never capability. list_actions is the short menu
# of what the agent may trigger; trigger_action runs one. (get_automations, the
# full read-only catalogue, is keyword-gated below — it is not the action path.)
CORE_TOOLS: frozenset[str] = frozenset({
    "search_entities",
    "get_entity_state",
    "list_entities",
    "load_skill",
    "list_actions",
    "trigger_action",
})

# Room/area overview intents. Both room tools are offered together so the model has
# list_devices for "what's in <room>" (device-level, one room) and get_areas for the
# room names / whole-home map — never a noisy entity list. Keyed on intent
# PHRASES, not the bare token "room" (which fires on entity_ids like
# sensor.living_room_temperature and distracts the model).
_ROOM_OVERVIEW: tuple[str, ...] = (
    "rooms", "areas", "which room", "what room", "list rooms", "in the",
    "what devices", "devices in", "home map", "topology", "layout", "overview",
    "all rooms", "every room", "what do i have", "what's in", "whats in", "in my",
    "which devices", "in here", "this room",
)

# "Do it later" phrasing → the note tools. Generous on purpose: a stray match
# only adds a schema, a miss makes the model act NOW instead of saving a note.
_DEFERRED: tuple[str, ...] = (
    "remind", "remember", "note", "once ", "when ", "after ", "later",
    "tomorrow", "tonight", "next time", "as soon as",
)
_NOTE_ADMIN: tuple[str, ...] = (
    "remind", "note", "cancel", "pending", "scheduled", "never mind", "nevermind",
)

# tool -> trigger substrings (matched against the lowercased message). Generous by
# design: false positives just add a schema; false negatives hide a shortcut.
_KEYWORDS: dict[str, tuple[str, ...]] = {
    "get_battery_status": ("batter", "charge", "charging", "power level", "low power", "low on"),
    "get_vacuum_state": ("vacuum", "roomba", "roborock", "hoover", "robot", "cleaning", "clean the"),
    "get_weather": ("weather", "forecast", "rain", "sunny", "snow", "wind", "outside", "humidity outside"),
    "get_person_locations": (
        # bare "home" catches "Is <name> home?"; over-exposing the person tool is
        # harmless (it's a candidate, not a forced choice).
        "home", "person", "people", "location", "where is", "presence", "away",
        "everyone", "nobody", "anyone", "anybody", "everybody", "someone",
        "somebody", "here",
    ),
    "get_history": (
        "history", "trend", "over time", "time series", "timeseries", "graph", "chart",
        "past ", "yesterday", "last week", "last hour", "last 24", "last 7", "last 30",
        "last month", "over the", "did ", " ran", "when did", "last time",
    ),
    "get_activity": (
        "logbook", "happened", "what happened", "event", "activity", "occurred", "occur",
        "recently", "log of", "automation", "run today",
    ),
    "get_error_log": (
        "error", "healthy", "health", "crash", "warning", "broken", "not working", "problem",
    ),
    "get_automations": (
        "automat", "routine", "trigger", "enabled", "disabled", "runs when", "run when",
    ),
    # Both device-level room tools share the overview triggers (see _ROOM_OVERVIEW).
    "get_areas": _ROOM_OVERVIEW,
    "list_devices": _ROOM_OVERVIEW,
    "schedule_on_state_change": _DEFERRED,
    "schedule_at_time": _DEFERRED + (
        "minute", " min ", " mins ", " hour ", " hours ", " h ", " at ", "o'clock", "o’clock", "pm ", "p.m",
        " noon", "midnight", "half past", "quarter to",
    ),
    "list_scheduled": _NOTE_ADMIN,
    "cancel_scheduled": _NOTE_ADMIN,
    "notify_user": ("[event]", "notify", "notification", "message me", "send me", "ping me"),
}


def select_tool_names(available: set[str] | frozenset[str], message: str) -> set[str]:
    """Return the subset of `available` tool names to expose for `message`.

    CORE tools (that are available) are always included; specialized tools are
    included when a keyword matches. Never returns empty as long as `available`
    is non-empty.
    """
    # Padded so a keyword like " min " also matches at either end.
    text = " " + message.lower() + " "
    selected = set()
    for name in available:
        if name in CORE_TOOLS:
            selected.add(name)
    for name in available:
        for kw in _KEYWORDS.get(name, ()):
            if kw in text:
                selected.add(name)
                break
    # Safety net: if somehow nothing matched (e.g. a tool set with no CORE members),
    # fall back to offering everything rather than starving the model.
    return selected or set(available)


def select_tools(tools: list, message: str) -> list:
    """Filter a list of tool objects (anything with a `.name`) by `select_tool_names`,
    preserving input order."""
    available = set()
    for t in tools:
        available.add(t.name)
    keep = select_tool_names(available, message)
    result = []
    for t in tools:
        if t.name in keep:
            result.append(t)
    return result
