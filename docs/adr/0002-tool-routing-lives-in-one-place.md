# ADR 0002 — Tool routing lives in the system prompt; menus are subset by keywords

- Status: accepted · Recorded: 2026-12-09
- Code: `app/agent/factory.py`, `app/agent/tool_router.py`, `app/agent/middleware/prefetch_middleware.py`

## Decision
- The CHOOSING A TOOL block is the single source of truth for choosing BETWEEN tools. Tool descriptions state only what each tool does and is not for; cross-tool routing lives in one place that sees the whole taxonomy and cannot drift as tools are renamed. Kept terse — it rides on every call.
- It is built from fragments `(tools named, text)`. A fragment is emitted only when every tool it names is on this build's menu, so a small model is never routed to a schema it cannot see. A line covering two tools is split per tool, so disabling one keeps the other's guidance.
- The block is appended LAST (just before HOUSEHOLD INSTRUCTIONS). Placing it right after the shortened base prompt put it too far from the question for the small model: "what devices are in the Living room?" picked `get_areas` over `list_devices`. Moving it closest to the query fixed it (measured during the 2026-10-12 config UX cleanup).
- Action/scheduling guidance is added conditionally (ACTIONS, DOING THINGS LATER), never in the base prompt, so a read-only install never sees it.
- Every phrase quoted in routing must trigger its tool in `tool_router._KEYWORDS` (or the tool is CORE); `tests/test_tool_router.py` enforces it.
- Tool subsetting keywords are generous on purpose: a false positive adds a schema, a false negative hides a shortcut. CORE (general querying + `list_actions`/`trigger_action`) is always offered, so hiding a shortcut costs a step, never capability. `get_automations` (the full read-only catalogue) is keyword-gated — it is not the action path.
- Room tools are offered together and keyed on intent PHRASES, not the bare token "room" (which fires on `sensor.living_room_temperature`). Bare "home" catches "Is <name> home?".
- "Do it later" phrasing is generous: a miss makes the model act NOW instead of saving a note.
- If nothing matches, offer everything rather than starve the model.
- PreFetch triggers are NOT the router keywords: there a hit is a choice, so every pattern is word-bounded and narrow. Each trigger must also be a router keyword of its tool (`tests/test_deterministic_evals.py`).
