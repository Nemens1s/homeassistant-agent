# Changelog

Notable changes to Agent Gosling. The add-on store shows this file.
Every merge to `main` is a release. A PR names the version its merge
produces: the next patch by default (the bump workflow sets it), or a
minor/major version set by hand in `pyproject.toml` + `config.yaml`
(the workflow then leaves it alone).

## 0.6.0

### Changed

- Thinking is on by default (`llm_thinking: true`), and `num_predict`
  defaults to 4096 so a reasoning block fits. On small hardware set
  `llm_thinking: false` and `num_predict: 512` for the old behaviour.
  The history budget reserves the whole `num_predict`, so with an 8k
  context about 1k tokens of history remain: raise `num_ctx` or lower
  `num_predict`.
- Non-streamed replies (Assist) drop an inline `<think>` block, so the
  model's reasoning is never read aloud.

### Added

- `llm_sampling: server` sends no sampling parameters, so the server, or a
  router in front of several models, picks them per model. The default
  (`agent`) keeps today's parameters; on llama.cpp-style servers the repeat
  penalty now also goes out as `repetition_penalty`.
- A busy LLM server (`503`) keeps the agent in command mode for its
  `Retry-After` (60 s without one, at most 300 s) instead of trying the
  model on every message. The client no longer retries a `503`, so the
  first message goes to command mode at once instead of after a silent wait.
- A startup warning when the server did not report its context size and
  `num_ctx` is unset.
- The log names the model that answered whenever it changes.

## 0.5.23

### Fixed

- Translated replies keep slash commands as typed: the offline message now
  says `/actions`, `/run` and `/help` in every language instead of
  translating them into words that are not commands.

## 0.5.22

### Fixed

- While the language model is offline, commands in a non-English language
  now reach the fast path translated to English, so they can run an action
  instead of ending in "did you mean" or the offline message. The question
  check reads the English too, the "do it later" check reads both texts, and
  the action-name matcher falls back to the English when the original words
  match nothing.

## 0.5.21

### Changed

- Internal: the tool registry is built once at startup and passed to
  everything that needs it; tool modules are no longer reloaded when the
  agent is rebuilt.

## 0.5.20

### Changed

- Internal: the eval and end-to-end harnesses now connect to Home Assistant
  and build their tools through the same startup steps as the add-on, so they
  keep matching production when that wiring changes. Evals now see the same
  shared action menu as the add-on, so scores from before and after this
  change are not strictly comparable.

### Fixed

- The Needle fast path's HTTP client is now closed when the add-on or the
  CLI shuts down.

## 0.5.19

### Changed

- All local databases (audit, notes, language overlay, retention, telemetry)
  now open SQLite the same way: autocommit, a busy timeout, WAL. A locked
  database no longer leaves the audit log, overlay or retention table stuck
  failing every later write. An audit database that cannot be opened now
  turns the audit log off with a warning instead of stopping startup, and
  `/api/health` reports it as `audit: false`.
- A saved note whose "fired" mark could not be written is no longer run,
  so a locked database cannot make it fire again on the next tick.

## 0.5.18

### Changed

- Internal: the add-on and the CLI now start up through the same named
  steps (`app/startup.py`), and shutdown runs in reverse startup order. The
  CLI also gets the shared action menu, as the add-on already did.
- Internal: unused imports removed; `ruff check app` is clean.

### Fixed

- Note firings stop at shutdown, before the stores they use are closed.

## 0.5.17

### Changed

- Internal tidy-up: the "AI Action:" alias prefix, the unavailable/unknown
  states and the LLM probe timeout are defined in one place, and the
  entity-id patterns live in one module. No change in behaviour.

## 0.5.16

### Changed

- The watched-devices list now comes from one state read instead of one
  read per device, which is faster before each model call. When no device
  could be read, it tries again after 5 seconds instead of 20. Watched
  devices that don't exist in Home Assistant are logged once as a warning.
- Short-lived caches (people, the action menu, script configs, registries)
  now share one fetch between requests that arrive together, and never keep
  a failed read.

## 0.5.15

### Changed

- The watched-devices list is now added to each model call in the same step
  as the request context, reply style and time, so the latest message is
  copied once instead of twice. A message with an image now gets the list too
  instead of silently losing it. The prompt is otherwise unchanged.

## 0.5.14

### Changed

- The request context, spoken reply style and current time are now added to
  each model call by one step instead of three, so the latest message is
  copied once for all three instead of three times. The prompt the model sees is unchanged.
- A little more room is kept free for those lines, so a long room or
  person name no longer pushes a full history past the context window.
- README: says where the add-on stores conversations (`/data`, kept across
  restarts) instead of pointing at an option the add-on no longer has.

## 0.5.13

### Changed

- Contributor guide (`CLAUDE.md`) shortened: each module now has a short
  summary that links to its decision record or design spec.

## 0.5.12

### Changed

- Requests from a signed-in Home Assistant user start faster: the list of
  people is read from Home Assistant at most once a minute instead of on
  every request, and the room and speaker are looked up together. The
  request trace now records how long that took and whether it timed out
  (`gosling.context.duration_ms`, `gosling.context.status`).

## 0.5.11

### Added

- A developer suite, `uv run python -m tests.e2e.run`, shows against your
  own Home Assistant which tier answers each message when the language model
  is up and when it is offline (templates, fast path, pre-fetch, fuzzy
  matcher), without calling the model or triggering anything.

### Changed

- Tool-selection evals now grade the model alone: pre-fetch and the action
  matcher no longer answer in eval runs (the fast path and the template
  tier never ran there).

### Fixed

- A question such as "what's in my living room" no longer goes to the fast
  path, which could answer it by turning the lights on. Questions now go to
  the language model, or get the offline reply while it is down. Commands
  that only end in a "?" added by speech recognition still use the fast path.

## 0.5.10

### Changed

- While the language model is offline, template commands (the HassIL tier)
  still work in every configured language: a matching sentence runs its
  action directly instead of getting the "offline" reply.
- The language model, the fast path and the translation service are now
  treated as independent: while the language model is offline, replies are
  still translated, and the fast path is still used. If the
  translation service is down too, the reply comes back in English at once:
  the translation service now has its own health check (`lang_mt_state` in
  `/api/health`), so a known-down service is skipped instead of waited on.

## 0.5.9

### Changed

- Actions run without the LLM now confirm in a plain sentence ("Ran Lights
  On, Living Room.") instead of "Done — triggered Lights On (room: living_room).".
  Room ids are said as room names, and no raw ids reach speech or
  translation. An action can set its own wording with a `SAY:` clause in its
  Home Assistant description ("SAY: {room} lights are on.").

## 0.5.8

### Changed

- New design rule (ADR 0012): anything code can check or enforce, such as
  reply format or ids in replies, gets a code-side guard rather than relying
  on a prompt instruction. No change in behaviour.

## 0.5.7

### Changed

- Voice (Assist) replies are short: the model is asked for one or two spoken
  sentences of plain text with no markdown, no lists, no entity ids and
  rounded numbers. Any markdown that still slips through is stripped from the
  reply in code before it is translated and spoken. Only requests that
  say they come from Assist (`channel: "assist"`) get this; the chat UI and
  other callers keep the long form.

## 0.5.6

### Changed

- Code comments removed from the codebase; a test now blocks new ones (with
  a shrinking allowance for the few files not cleaned up yet). No change in
  behaviour.

## 0.5.5

### Added

- Template commands (HassIL tier, `hassil_enabled`, off by default): common
  commands are matched against Home Assistant's own sentence templates in
  the user's own words (English, plus every configured language when the
  language layer is on), before any
  translation, Needle or LLM call. An `ai_*` script or automation declares
  the commands it answers with `INTENT:` lines in its HA description; a
  match runs it through the usual gate and audit log. Room and device names
  come from the HA registries. No config file. Guide:
  `docs/template-commands.md`. Telemetry path: `hassil`.

### Changed

- The agent refuses to run or schedule an `ai_*` automation that is turned
  off in Home Assistant (`action_disabled`, naming it by its friendly name).
  HA's `automation.trigger` runs it anyway, so a disabled automation could
  still be fired by the agent before.

## 0.5.4

### Changed

- The language layer's name glossary is now built from Home Assistant's area
  and entity registries (names and aliases, edited in the HA UI) and refreshes
  every 5 minutes; the hand-written `glossary.yaml` and the `glossary_path`
  setting are gone (a leftover file is reported once in the log). Names are
  matched as whole words only. Inflected forms are no longer listed per
  language: add the ones you need as aliases in HA. New guide:
  `docs/language-names.md`.

## 0.5.3

### Changed

- With the language layer on, the message language is now detected locally
  before lang-mt is called. A confidently English message skips lang-mt
  entirely (no translation delay); other languages are translated with an
  explicit source language instead of `auto`. Messages under three words,
  or where the local detection is unsure, still go to lang-mt with the
  prior language as a hint.
- New option `person_language_map` (a person entity and a language code from `languages`):
  the speaker's usual language is the prior for a new thread when detection
  is unsure; once a thread has a language, that one wins. Entries whose
  language is not in `languages` are ignored with a warning.
- English memory notes are no longer sent through lang-mt.

## 0.5.2

### Changed

- `schedule_at_time` now accepts common clock forms for `at` (`6pm`,
  `6 p.m.`, `18.00`, `18:00h`, `1800`, `noon`, `6 in the evening`,
  `half past six tonight`), so small models no longer get rejected and
  retry. A 12-hour time that does not say morning or evening
  (`half past six`) is still refused, never guessed.
- "Remind me at 18:00 to call mum" (also `in 20 minutes`, `tomorrow at
  7:30`) is scheduled without a model call to pick the tool: the pre-fetch
  saves the reminder and the model only confirms it. Anything the time
  grammar is unsure of (a weekday, two times, "then …", "if/when …",
  "every …") goes to the model as before.

## 0.5.1

### Changed

- New `audit_retention_days` (default 365, 0 keeps all): action audit rows
  older than this are deleted daily. **On upgrade, audit rows older than a
  year are deleted** a minute after boot; set it to 0 to keep them.

- `languages` now defaults to `[en]` everywhere (outside the add-on it
  used to include two more languages). Set the household's list in the add-on options.
- `get_entity_state` returns at most 12 attributes beyond the basics and
  replaces long lists and nested dicts (e.g. a weather forecast) with
  `"<n items>"`, flagging `attributes_truncated`. Live values come before
  capability lists; select options and group members stay in full.
- The history budget is computed from the measured size of the system prompt
  and tool schemas instead of a fixed 2048-token guess. A context window too
  small for them is logged as a warning at startup.

### Fixed

- A turn stopped at the step limit no longer leaves an unanswered tool call
  in the conversation, which broke the next turn on some chat templates.
- Script configs are cached for 60 s, cutting the per-turn REST calls of
  `list_actions`, action checks and the fast-path menu.
- The language detector's per-conversation memory is bounded (500 threads).

## 0.5.0

### Added

- Pre-fetch for single-intent reads (`prefetch_enabled`, on by default): a
  question that names one entity_id, asks about a room, or matches one
  zero-argument read tool (weather, batteries, presence, vacuum, errors,
  scheduled notes) runs that tool before the first model call, so the model
  only phrases the answer. Shows as `gosling.path = prefetch` in telemetry.

## 0.4.44

- Templated reply after a single successful agent `trigger_action` (no
  second model call).
