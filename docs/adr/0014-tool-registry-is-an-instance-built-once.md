# ADR 0014 — Tool registry is an instance built once

- Status: accepted · Recorded: 2026-12-14
- Code: `app/tools/registry.py`, `app/tools/adapter.py`, `app/tools/base.py`, `app/tools/read/*`, `app/tools/memory/*`, `app/tools/action/*`, `app/startup.py`, `app/main.py`, `app/agent/factory.py`, `app/agent/history.py`, `app/degraded/router.py`, `app/degraded/tools.py`, `app/events/runner.py`, `app/needle/factory.py`

## Context
The registry was a module-level dict. Each tool module filled it with `register(...)` when it was imported, and `load_all()` cleared it and `importlib.reload`ed every tool module. That ran at boot and again on every agent rebuild (tool set changed, `auto` provider resolved), so the running server redefined every params model and `ToolDefinition` while the previous agent still held the old ones. Consumers looked tools up globally, and the tests reset the global around almost every case.

## Decision
- Tool modules have no import side effects. Each exports one `TOOL = ToolDefinition(...)`. Adding a tool is still one module plus one line in `_DEFAULT_MODULES`.
- `load_registry()` imports each module once with `importlib.import_module` and builds a `ToolRegistry` from their `TOOL`s. A module without one fails loudly; a duplicate name raises. Nothing is reloaded or cleared.
- `startup.build_tools` builds the registry once and puts it on `Tools.registry`. Everything that needs tools receives it explicitly: `build_agent`, `adapter.build_tools`, `CommandRouter` / `ToolRunner`, `EventRunner`, `build_fast_path_backend`, `ran_action_this_turn` (via `app.state.tool_registry`), and the tools refresh loop.
- The registry is deliberately not on `ToolContext`. Handlers must not be able to reach other tools; passing it only to the builders keeps that structural.

## Consequences
An agent rebuild reuses the same `ToolDefinition` objects. Tests share one registry (`TOOL_REGISTRY` from `tests/tool_registry.py`; `ToolDefinition` is frozen, so sharing is safe) or build a small `ToolRegistry([...])` of their own; no reset boilerplate.
