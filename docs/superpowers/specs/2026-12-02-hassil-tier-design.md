# HassIL tier — design note

Date: 2026-12-02 · Status: implemented

## Goal

Common commands ("turn on the lights in the bedroom") answered with no
translation call, no Needle call and no LLM call: in English, and with the
language layer on in every language listed in `languages`. HassIL matches the user's untranslated text against the sentence
templates Home Assistant maintains (`home-assistant-intents`), and a match goes
through the `ai_*` menu like every other action: `trigger_action`, the AI
gate, the audit log, telemetry.

HA's own local intent handling ("prefer handling commands locally") is not
used: it bypasses the gate, the audit log and the agent's telemetry.

## Pieces

- **Sentences.** The `home-assistant-intents` package bundles the templates
  for every language HA supports; `get_intents(<code>)` returns the dict
  `hassil.Intents.from_dict` loads. Nothing is vendored. A configured
  language the package does not cover is logged and skipped.
- **Mapping** (`app/intents/mapping.py`). Declared in Home Assistant, not
  in a file: each `ai_*` script or automation lists the commands it answers
  as `INTENT:` clauses in its description, e.g.
  `INTENT: HassTurnOn domain=light room={area}` — intent name, optional
  `domain=` / `name=` conditions, and script fields whose `"{slot}"` values
  are filled from the match. The descriptions are read through the same
  `MenuProvider` the fast path uses; the clauses are stripped from what
  Needle sees. Only declared intents are loaded (reloaded when the set
  changes): the matcher cannot claim a sentence that has no action. User
  guide: `docs/template-commands.md`.
- **Slot lists** (`app/intents/matcher.py`). `area` and `name` are built from
  the registry glossary (area/entity names and their HA aliases, per
  language), rebuilt on every glossary refresh; with the language layer off
  the glossary is limited to the areas and the entities rules name. Names
  are literal text, never template syntax. `name` only holds the
  entities some rule names (a one-word name the glossary skips falls back
  to its friendly name), so "turn on the dishwasher" with no rule does not
  match. The request's area (from Assist's device) is passed as hassil's
  intent context, so "turn off the lights" acts on the room the speaker is in.
- **Refresh.** Every 5 minutes, with the glossary (skipped without a
  request while the websocket is down). The action configs come from the
  one every-action menu shared with the strict action matcher
  (`ToolContext.action_menu`). Each refresh builds a new immutable
  snapshot of the matcher's state (templates, slot lists, rules, actions,
  names, entity areas) and swaps it in with one assignment; template
  parsing runs in a worker thread: one REST state list
  feeds the action menu (and its `INTENT:` rules) and the glossary. Nothing
  fires before the first read. An automation turned off in HA keeps its
  rules (they still make a match ambiguous) but never fires. The log lists
  the intents loaded per language whenever that set changes.

## Where it runs

At the HTTP edge, before translation. `ChatTurn.translate_in()` asks the
matcher first, in a worker thread (pure CPU, but a long miss across several
languages costs tens of milliseconds). It is skipped when `trigger_action`
is not an enabled tool; the middleware is not built then either.

- **Hit:** lang-mt is not called. The turn's `Inbound` records the matched
  language (source `hassil`). The English text the agent stores is the
  user's own sentence when they spoke English, else a plain English
  rewording ("turn on the lights in the Bedroom"), so the checkpointed
  history stays English and readable. The resolved call travels in
  `configurable` (`gosling_hassil_call`); `HassilMiddleware` (inside
  Telemetry, outside ActionMatch) turns it into a synthetic `trigger_action`
  call, then the templated reply. Graph, gate, audit, checkpoint and
  outbound translation are shared with every other path.
- **Miss:** today's path, unchanged.

One predicate, `hassil_runs` (`hassil_enabled`, `max_tier >= 2` and
`trigger_action` enabled), decides both whether the edge matches and whether
the agent carries the middleware, so a call in `configurable` always has a
middleware to run it. With
the language layer off only English is matched: another language would get
an English reply tagged with that language and no record of what was said.

## Guards

- **Deferral.** No per-language cue lists. The matcher only accepts a match
  of a whole template, and no template contains a deferral clause, so "turn
  on the lights when I get home" never matches and falls through to the
  agent, which schedules it. The tests pin this.
- **One clear answer.** A match must resolve to exactly one rule, counted
  over every rule before the menu check (two applicable rules fall through
  even when one points at an action that is off). When
  several configured languages match and disagree on the call, nothing
  fires.
- **One thing named.** Every whole-template match hassil finds
  (`recognize_all`) must resolve to the same call; two entities or areas
  sharing a name or alias fall through.
- **Rules that cannot run.** A clause with a malformed value, or fields the
  action does not take (checked against its HA fields when the menu is
  read), is logged once and never fires; it still counts for ambiguity.
  `check_action` (trigger_action and the schedule tools) refuses an
  automation turned off in HA, naming it by its friendly name. Parsing
  `INTENT:` clauses never logs; the HassIL refresh reports problems once
  per change.
- **Rooms are never dropped.** When the sentence names a room, a rule that
  does not pass `{area}` applies only if the entity it names is in that
  room ("the bedroom fan in the kitchen" is not the bedroom fan).
- **STT errors.** HassIL has no fuzzy slot matching. On a miss, only the
  spans hassil reports it could not fill an `area`/`name` slot with are
  candidates; one of ≥ 5 letters close (ratio ≥ 0.85) to exactly one known
  name is replaced and the match retried once. Ordinary words of the
  sentence ("all" vs a room "Hall") are never touched.

## Telemetry

Synthetic steps carry model `hassil` and call ids `hassil-…`, so the stored
path is `hassil`; telemetry migration 5 keeps them out of the model's tool
choices. The root span gets `gosling.hassil.intent` and
`gosling.hassil.language`; `gosling.lang.detected` is the matched language.

## While the LLM is down

The edge matches before the degraded router (commands still go straight to
it). A hit runs `trigger_action` through `CommandRouter.run_hassil` — the
router's `ToolRunner`, so the gate and audit apply, no graph, no
checkpoint — and replies with the same templated sentence, `degraded: true`,
`gosling.path=hassil`. The reply is translated by lang-mt, which has its own
host and health; if it fails the reply is English. A miss goes to the router
on the original words; its reply is translated the same way.

## Out of scope

Reads (`HassGetState`), replacing Needle, compound sentences, HA's
`conversation` integration, and the "natural confirmation" replies (the
templated reply is used until that lands).
