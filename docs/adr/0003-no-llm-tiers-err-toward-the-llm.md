# ADR 0003 — No-LLM tiers err toward the LLM

- Status: accepted · Recorded: 2026-12-09
- Code: `app/agent/middleware/{fast_path,action_match,prefetch}_middleware.py`, `app/degraded/matcher.py`, `app/degraded/router.py`, `app/tools/helpers/timegrammar.py`, `app/events/clock.py`, `app/constants.py`, `app/needle/menu.py`, `app/tools/helpers/confirmations.py`

## Decision
A false positive in a no-LLM tier runs the wrong thing; a false negative costs latency. Every rule biases toward handing the turn to the model.

- **Deferral guard.** A request about the future ("once the vacuum starts, stop it") must reach the LLM, which saves a note — classifying it would run the action now. Same rule in degraded mode.
- **Compound requests** ("lights on and close the blinds", "lights on. Is the door locked?") may need a second action or an answer, so the model sees the first result. A templated reply only when the call covers everything (a param value of "all").
- **Missing required params** fall through; the LLM resolves them.
- **Questions vs commands.** A text starting with a question word is a question. A trailing "?" alone is not: voice STT adds one to commands. "can you/could you …" is always a request (STT adds "?" or never punctuates); "will you …/would you …", "can the …", "will it …" stay questions.
- **Matcher vocabulary.** on/off and start/stop are NOT stop words — they tell "Lights On" from "Lights Off". Tokens are sorted so word order doesn't matter. Polite prefixes are dropped before scoring.
- **EXACT-MATCH** opts an action into firing with no LLM while the LLM is up. A flag, whole uppercase word, nothing after it read — prose saying "an exact match" never opts in. Leave it off anything whose name is also a status question ("Garage Door Open"). Flagged actions are matched against ALL actions: a flagged one wins only when no better unflagged one exists.
- **Fast-path menu** opt-in by description marker; text after it is what Needle matches. EXACT-MATCH, INTENT: and SAY: clauses are stripped from Needle's phrases. Unread descriptions keep last known values instead of blanking.
- **PreFetch.** An entity_id needs domain and object id ≥ 2 chars ("a.m", "u.s" are not ids). Room questions only on explicit inventory phrasing ("what's the temperature in the kitchen" is a state question). Argument-needing questions (time range, logbook, automations) get no pre-fetch. The HA existence check has a short timeout; a slow HA never holds the request. A reconnecting websocket is not waited on.
- **Confirmations.** Every no-LLM tier replies with trigger_action's `confirmation` sentence (`app/tools/helpers/confirmations.py`): the action's `SAY:` template, else "Ran <name>, <values>." (a bare name reads as a command). One builder, so no tier says it differently; no dash, parentheses or bare "Done" (lang-mt translates a full clause better). A value is said only when it is an area (by name), a field option, a number, on/off or a short phrase with no id in it: the model's params are open-ended, and TTS reads underscores while translation keeps ids. The template comes from the shared menu's last fetch, never a fresh one: the action already ran, and a rebuild is one HA call per action.
- **Synthetic call ids** are 24 hex chars (33 total) — under OpenAI's 40-char tool_call id limit, since the id is replayed to the model.
- **Time grammar.** 24-hour is house style; a 12-hour time only with a day part (6pm, "6 in the evening"); morning vs evening is never guessed. Bare "1800"/"18 00" read as years/room numbers, so "18 30" only right after "at"; without "at", "21.50" is as likely a setpoint. A time after "set … to" is what is being set. Two times, another day, a repeat or a condition → the model decides. The clock is read only for "tomorrow". `in_minutes` is capped so it can't overflow datetime.
- After a failed action listing, the tier is skipped for a while instead of retrying HA every turn (re-checked for requests queued behind the failure).
