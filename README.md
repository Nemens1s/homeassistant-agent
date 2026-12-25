# Agent Gosling

Chat agent for Home Assistant backed by a local llama.cpp server (or any OpenAI-compatible cloud model).
Runs as a HA App with an ingress-based chat UI and optionally as a voice assistant via Assist.

## Install

### App (Add-on)

1. In HA: Settings → Add-ons → ⋮ → Repositories → add `https://github.com/Nemens1s/homeassistant-agent`
2. Agent Gosling appears under the custom repository — Install it.
3. On the **Configuration** tab set at minimum `llm_url` and `llm_model`, then Start.
4. The sidebar panel opens the chat UI through Ingress.

### Assist companion component

Lets Agent Gosling act as the conversation agent in HA voice pipelines.

1. HACS → Custom repositories → add `https://github.com/Nemens1s/hass-agent-gosling` → category: Integration → Install, then restart HA.
2. Settings → Devices & Services → Add Integration → **Agent Gosling**. Set the App base URL (default `http://agent-gosling:8099`).
3. Settings → Voice assistants → select **Agent Gosling** as the conversation agent.

**Security note:** the component→App hop is unauthenticated and assumes both sit in the same LAN trust domain. If the App port is ever exposed beyond the host, put an API token in front of it first.

**Assist wants a fast model:** the component uses a 90 s HTTP timeout and Assist pipelines favor fast responses — a slow answer stalls the whole voice turn. Long-running questions belong in the chat UI, not Assist.

## Key Options

The Configuration tab shows only this minimal set; everything else has a
sane default and stays hidden until you explicitly set it (see "Advanced
options" below).

| Key | Default | Notes |
|---|---|---|
| `llm_url` | `` | llama.cpp (llama-server) URL, or any OpenAI-compatible base URL |
| `llm_model` | `` | Model id (llama-server ignores it; cloud endpoints require it) |
| `api_key` | `` | Cloud provider key (stored as password) |
| `allow_actions` | `false` | `false` = read-only; `true` = allows `trigger_action`/`notify_user`/scheduling |
| `ai_actions_switch` | `input_boolean.ai_triggered_actions` | Home-level AI kill switch; empty disables it |
| `notify_action` | `script.ai_action_notify` | The only script `notify_user` may call |
| `extra_instructions` | `` | Household-specific text appended after the built-in base prompt (see `/api/prompt` on the Metrics tab) |
| `watched_entities` | `[]` | Entities the agent may watch for state-triggered notes; empty = off. Up to 30 are also given to the model with their current state on every message, so it can use them directly without a search tool call |
| `clock_entity` | `` | World Clock sensor for time-triggered notes/scheduling; empty = off |
| `event_confirmations_enabled` | `true` | Send a confirmation message when a fired note acts |
| `person_name_map` | `[]` | Rename people for the agent (`ha_name` → `name`) |
| `language_layer_enabled` | `false` | Accept non-English messages via the lang-mt translation service |
| `languages` | `[en]` | Languages detection may choose between; add `de`, `fr` etc. to enable them. This is the only place a language is added |

Setting `allow_actions: true` unlocks `trigger_action` and `notify_user`, letting the agent fire `automation.ai_*` / `script.ai_*` and send notifications. All action-tier calls are logged to `/data/audit.db` (SQLite; rows older than `audit_retention_days`, default 365, are pruned daily) and gated behind `ai_actions_switch`.

### Advanced options

The base system prompt itself is code-owned (not configurable) — `extra_instructions`
is appended after it under a "HOUSEHOLD INSTRUCTIONS" heading. The full assembled
prompt (base + conditional sections + your `extra_instructions`) is viewable at
`GET /api/prompt`, and in a collapsible panel on the Metrics tab.

Everything else (LLM sampling knobs like `temperature`/`top_p`/`num_ctx`,
`llm_provider`, `recursion_limit`, `max_rows`,
`max_history_messages`, `enable_tool_subsetting`, the `fast_path_*` keys,
`person_name_exclude`, the `lang_mt_*`/`default_language`/`min_confidence`
language-layer tuning, `telemetry_enabled`, the `telemetry_retention_days`/
`thread_retention_days`/`audit_retention_days` pruning windows, and the `memory_note_*`/
`time_note_grace_minutes` note-scheduling knobs) stays in the add-on schema
with a code default and is hidden from the Configuration tab until you add
it yourself. `checkpoint_db_path` and `telemetry_db_path` are no longer
configurable at all — the add-on fixes them to `/data` paths via
environment variables in `run.sh`. `disabled_tools`
(a list of tool names) switches specific tools off regardless of tier or
whether a matching entity exists in this home. `skills_enabled` (hidden,
default `false`) turns on user-supplied troubleshooting playbooks — see
"Skills (optional)" above.

`llm_thinking` (hidden, default `true`) controls reasoning on the llamacpp
path: off sends `chat_template_kwargs: {enable_thinking: false}` so the model
answers without a `<think>` block (faster, and more accurate on small models
in the evals). The OpenAI-compatible path never sends that field. `num_predict`
defaults to 4096 so a reasoning block plus the answer or a tool call fit; on
small hardware set `llm_thinking: false` and `num_predict: 512`. The history
budget reserves the whole `num_predict`: with an 8k context only about 1k
tokens of history remain, so raise `num_ctx` or lower `num_predict`.

`llm_sampling` (hidden, default `agent`) says who picks the sampling
parameters. `agent` sends `temperature`, `top_p` and, on llamacpp, `min_p`,
`top_k` and the repeat penalty (as both `repeat_penalty` and
`repetition_penalty`, since llama.cpp-style servers spell it differently).
`server` sends none of them: the server's own defaults apply. `seed` and
`max_tokens` are always sent.

**Behind a model router** (one OpenAI-compatible address that loads models on
demand and answers an alias with whichever is loaded): set `llm_url` to the
router, `llm_model` to its alias, `llm_sampling: server` so each model's
defaults in the router apply, and `num_ctx` to the smallest context among the
models behind the alias (the router has no `/props`, and the agent warns at
startup while `num_ctx` is unset). Thinking is then the router's call too,
per model. When the router answers `503` (its GPU is busy), the agent stays
in command mode for the `Retry-After` it sends (60 s without one, at most
300 s) before trying the model again.

If you run a multilingual model without turning on the language layer,
set `enable_tool_subsetting: false` — the small-model tool-subsetting
heuristic is tuned on English tool descriptions and can mis-rank tools for
non-English prompts.

**Provider auto-detection:** with `llm_provider: auto` (the default), the app
probes `llm_url` once at startup — `/props` for llama.cpp (llama-server) —
and falls back to a plain OpenAI-compatible client if it does not answer or
`api_key` is set. For llama.cpp specifically, `num_ctx`
is also read from `/props` (`default_generation_settings.n_ctx`) and used
automatically, so you don't need to duplicate the server's context size in
options. The probe never blocks startup indefinitely (3 s timeout per
request) and never fails the add-on — an unreachable backend just falls back
to the OpenAI-compatible client, same as before this behavior existed.

## Language layer

With `language_layer_enabled: true`, messages in the languages listed in
`languages` are translated to English through the lang-mt service, and the
reply is translated back. Room and device names are protected from the
translation model using the names and aliases from Home Assistant's area and
entity registries. See [docs/language-names.md](docs/language-names.md) for
how to add the spellings (and inflected forms) your household uses.

## Exact-match actions

A message that plainly names one action ("stop vacuum", "can you turn the
lights on?") can run that action straight away, with no fast-path call and no
LLM call. Only actions whose HA description carries the `EXACT-MATCH` flag
(one uppercase word; nothing after it is read) are eligible, and only when
`allow_actions: true`:

```yaml
alias: "AI Action: Stop Vacuum"
description: "Stops the robot vacuum. EXACT-MATCH. FAST-PATH: stop the vacuum"
```

The match is strict but not literal: every meaningful word of the message
must be part of the action's name, one action must clearly win over every
other action (flagged or not), and the message must not be a question or
about later ("when I leave …"). "Can you …" / "could you …" count as
requests; "will you …" / "would you …" stay questions. Actions that take script fields
never qualify. Anything else goes on to the fast path and the LLM as usual.
Leave the flag off any action whose name could also be read as a status
question (voice input often has no "?"): "Garage Door Open" must not open the
garage when someone asks whether it is.

## Template commands

With `hassil_enabled: true`, common commands ("turn on the lights in the
bedroom") are matched against Home Assistant's own sentence templates in the
user's own words, with no translation and no LLM call: in English, plus
every language in `languages` when the language layer is on. Which `ai_*`
action answers which command is declared in the action's HA description:

```yaml
description: "Turns on a room's lights. INTENT: HassTurnOn domain=light room={area}"
```

Everything is set up in the HA UI; see
[docs/template-commands.md](docs/template-commands.md).

## Fast path

An optional low-latency path: an external inference service maps a user
message straight to one `ai_*` action, skipping the LLM entirely. Off by
default (`fast_path_enabled: false`); requires `allow_actions: true` as well,
since it only ever triggers an action.

Only automations/scripts whose HA description opts in are eligible. Add a
`FAST-PATH:` marker to the description — the text after the marker is what
the service matches requests against:

```yaml
alias: "AI: start vacuum"
id: ai_action_start_vacuum
description: "FAST-PATH: start the vacuum / clean the house"
triggers: []
actions:
  - action: vacuum.start
    target:
      entity_id: vacuum.my_vacuum
```

Set `fast_path_url` to the service's base URL; the app POSTs to `<url>/classify`:

```json
{
  "message": "turn on the vacuum",
  "tools": [
    {"name": "start_vacuum", "description": "start the vacuum / clean the house", "parameters": {}}
  ],
  "signature": "<menu cache signature>"
}
```

and expects a decision back as JSON:

```json
{
  "confidence": 0.0,
  "function_calls": [
    {"name": "start_vacuum", "arguments": {}}
  ]
}
```

`function_calls` empty or absent means "no match" (falls through to the
agent). `confidence` is optional; a missing value is treated as `0.0`. Set
`fast_path_confidence_threshold` to require a minimum confidence before
firing (default `0.0` fires on any emitted call — correct for models that
don't report a calibrated confidence); the router falls through to the
normal agent on any network error, a low-confidence decision, or no match.

| Key | Default | Notes |
|---|---|---|
| `fast_path_enabled` | `false` | Requires `allow_actions: true` as well |
| `fast_path_url` | `` | Base URL of the remote fast-path service |
| `fast_path_confidence_threshold` | `0.0` | Fire only at/above this confidence |

### Confirmations

When an action runs without the LLM (fast path, exact match, template
commands, command mode, scheduled tasks), the reply is one short sentence.
Set its wording per action with a `SAY:` clause in the HA description;
`{field}` placeholders are the script's field names, and a room field's area
id is said as the area's name:

```yaml
description: "Turns on a room's lights. NEEDLE: turn the lights on in a room. SAY: {room} lights are on."
```

The clause runs to the next marker or the end of the line, and is never sent
to the fast-path service. Put it last in a `>-` description, which joins the
lines. Without one, or when a placeholder has no value, the reply is the
action's name and its values: "Ran Lights On, Living Room." A value is said
only when it is a room, one of the field's options, a number (with the unit
its field description names), on/off, or a short phrase; entity ids, device
ids and long free text are never said. The wording is read from the action
list Gosling already keeps, so right after a restart, before that list is
first read, an action may confirm with the generic sentence.

## Degraded mode (LLM offline)

Gosling probes its LLM server (llama.cpp `/health`,
others `/models`) every 15 s while it is down and every 60 s while it is up,
and marks it down immediately when a request fails to connect. While the LLM
is down:

- Requests fail in about 3 s instead of hanging, and the web UI shows an
  "LLM offline — command mode" banner.
- Typed text is matched against your `ai_*` action names. One clear match
  runs (still subject to the AI-actions switch) when every word you typed is
  part of the action's name and the text is not a question ("is the garage
  door open?" never opens it); otherwise you get a numbered "did you mean"
  list. Anything else gets an "LLM offline" reply.
- Requests about later ("when…", "at 18:00…") are refused, never run now.

Slash commands work at any time, LLM or not, and always answer in English:
`/actions`, `/run <number or name> [key=value …]`, `/notes`,
`/cancel <id>`, `/help`. They are not saved in the conversation.

If the fast path is configured, its `/health` is probed the same way; while
it is down, requests skip it instead of waiting out its timeout.
`/api/health` reports `llm_state`, `llm_since`, `fast_path_state` and always
returns HTTP 200 (so the Supervisor watchdog never restart-loops the add-on).

## Tools

The agent's tool menu is assembled once at add-on start: every tool allowed
by `allow_actions` (tier), not named in `disabled_tools`, and — for a few
helper tools — backed by a matching entity in this home.

Core tools (always offered, subject only to tier and `disabled_tools`):

| Tool | Needs |
|---|---|
| `get_entity_state` | REST |
| `list_entities` | REST + WS registries |
| `get_history` | REST |
| `get_activity` | REST (logbook) |
| `get_error_log` | REST |
| `get_areas` | WS registries |
| `get_automations` | REST |
| `list_actions` | REST |
| `search_entities` | REST + WS registries |
| `list_devices` | WS registries |
| `schedule_on_state_change` / `schedule_at_time` / `list_scheduled` / `cancel_scheduled` | agent-local memory store |
| `trigger_action` / `notify_user` | REST; ACTION tier; gated behind `ai_actions_switch` |

Helper tools register only when this home has something for them to use:

| Tool | Registered when |
|---|---|
| `get_vacuum_state` | a `vacuum.*` entity exists |
| `get_battery_status` | an entity with `device_class: battery` exists |
| `get_weather` | a `weather.*` entity exists |
| `get_person_locations` | a `person.*` entity exists |
| `load_skill` | `skills_enabled: true` and at least one skill file in the skills folder parses — see "Skills (optional)" below |

These checks run once at add-on start. After adding a device that should
unlock one of these tools, restart the add-on. If Home Assistant can't be
reached at startup, every tool is registered anyway — a tool with nothing
behind it then returns a clear error instead of silently disappearing.

`disabled_tools: [get_weather, ...]` turns off any tool by name, core or
helper — the obvious result is the agent can no longer do that thing.

### Skills (optional)

Skills are step-by-step troubleshooting playbooks the agent can load by name
with `load_skill` (e.g. "my automation didn't fire last night — why?").
Nothing ships in the image: drop your own markdown files, each starting with
a frontmatter block giving `name` and `description`, into the skills folder
(default `/config/gosling/skills`) and set the hidden `skills_enabled`
option to `true`. See `docs/examples/skills/` for the format. Skills are
prompt text only — they add troubleshooting steps the agent can follow, and
cannot widen what it can do beyond `automation.ai_*`/`script.ai_*`.

`get_vacuum_state` discovers its own entities: it uses the first `vacuum.*`
entity (sorted by entity_id) and looks for a room sensor on the same device.
Set the hidden `vacuum_entity` option to pick a specific vacuum when this
home has more than one. The room is left out of the answer when no
`_current_room` sensor exists on that device.

Each tool skipped by a probe is logged once at startup as
`tool=<name> not registered: nothing in this home to use it on`.

## Streaming & persistence

The chat UI streams over Server-Sent Events from `POST /api/chat/stream`. In the add-on, conversations are stored in `/data/checkpoints.sqlite` and survive restarts. Outside the add-on, set `checkpoint_db_path` to persist them; left empty, they are kept in memory only.

## Standalone (non-App) deployment

The same image runs as a plain Docker container configured via `.env` — for example on the PC, reachable over the LAN. Point the component's base URL at that host.

## Dev Setup

```bash
uv sync        # creates .venv and installs all deps from uv.lock
```

Create `.env` (never committed):

```
HA_BASE_URL=http://homeassistant.local:8123
HA_TOKEN=<long-lived token>
LLM_URL=http://llm_url:llm_port
LLM_MODEL=qwen2.5:7b
```

```bash
uv run python -m app.cli                          # capability REPL
uv run python -m tests.evals.run                  # tool-selection scoring
uv run python -m tests.e2e.run                    # no-LLM tiers against live HA
uv run uvicorn app.main:create_app --factory --port 8099  # local server
```

### Evals

Tool-selection evals need `.env`, a reachable HA and a running LLM server. Cases live in `tests/evals/cases.yaml`. The header comment there explains each key.

```bash
uv run python -m tests.evals.run --save-results   # plain: grades the first tool call
uv run python -m tests.evals.run -v               # verbose: runs the whole agent, saves full traces
```

- **Plain** runs only ask the model which tool it would call first. No tool executes.
- **Verbose** (`-v`) runs the full agent against real HA, so ACTION-tier tools (`trigger_action`, `notify_user`) really fire. A case passes when the expected call happens at any point, no forbidden tool is called, and the run ends with an answer. The first-call result is kept as the separate "direct" score.

Results are saved as JSON in `.evals/` (git-ignored). To browse them:

```bash
uv run python -m tests.evals.view        # opens http://127.0.0.1:8765/
uv run python -m tests.evals.view --port 9000 --no-open
```

The viewer is read-only and only reachable from this machine. Pick up to 3 runs to compare them case by case.

- Each cell shows the result and how long the case took.
  - ✓ right tool first
  - ✓↪ got there after other calls
  - ✓* passed, but a tool call errored
  - ✗ failed
  - — case not in that run
- Filters: any failed, runs disagree, reached but not first call, passed with tool errors, plus a search over case, prompt, tool and reason.
- Click a cell to see that run's prompt, expectation, result and full trace. Click a run's time in the column header to sort its cases by time, slowest first.
- The selected runs are kept in the URL. Reload the page to pick up new runs.

The viewer is dev tooling under `tests/evals/` and isn't part of the App image.

Evals grade the model only: pre-fetch and the action matcher are switched off
in eval runs, and the fast path and the template tier are never built there. Those tiers have
their own suite.

### E2E suite for the no-LLM tiers

`tests/e2e/` checks, against live HA, which tier answers each message and with
which call: HassIL templates, the strict action matcher, the Needle fast path,
pre-fetch, the deferral guard and the degraded-mode fuzzy matcher. It needs
`.env` and a reachable HA, plus the Needle and lang-mt services if you use
them. It never builds an LLM client. `tests/e2e/cases.yaml` holds example
cases and explains each key; put cases for your own home in
`tests/e2e/cases.local.yaml` (git-ignored, used when present).

```bash
uv run python -m tests.e2e.run --menu        # the actions and areas your home offers
uv run python -m tests.e2e.run               # every case
uv run python -m tests.e2e.run --only hassil_ --save -v
uv run python -m tests.e2e.run --needle-url http://needle:8765 --lang-mt-url http://lang-mt:10100
```

Each case runs twice through the real chat edge (`ChatTurn`):

- **down**: the LLM is marked offline, so you see what the add-on does during
  an outage: a HassIL hit, Needle, the fuzzy matcher, a "did you mean" list,
  the deferral reply or the offline reply.
- **up**: the message is translated in as usual, then the agent's no-LLM
  middlewares decide in production order. `none` means the model would be
  called.

Nothing in the home is triggered: service calls are recorded, not sent, and the
AI-actions switch reads as on. HassIL, the fast path and the language layer are
switched on for the run whatever the settings say. Needle's confidence
threshold is shown in the header; set it with `--needle-threshold`. Results go
to `.e2e/` with `--save` (git-ignored).

Deploy to HA during dev (needs SSH access):

```bash
HA_SSH_HOST=192.168.1.x HA_TOKEN=<token> ./scripts/deploy.sh --component --restart
```

## Architecture

```
HA Supervisor host (App container)
  ├─ FastAPI app (app/main.py) — chat UI + /api/chat + /api/health
  ├─ LangGraph ReAct agent (app/agent/) — tool registry with tier gating
  ├─ Tool registry / tiers (app/tools/) — read + control tools
  ├─ Skills loader (app/skills/) — parses user-supplied Markdown playbooks from
  │  skills_path at runtime; off by default (skills_enabled)
  ├─ WS client (app/ha/websocket.py) — WebSocket connection to HA, cached registries
  ├─ LLM factory (app/agent/llm.py) — ChatOpenAI (llama.cpp or cloud), model knobs forwarded
  └─ REST adapter (app/ha/rest.py) — GET-only (+ allowlisted writes at tier 2)
```
