# ADR 0001 — Prompt-cache-friendly prompts and middleware order

- Status: accepted · Recorded: 2026-12-09 (moved out of code comments)
- Code: `app/agent/factory.py`, `app/agent/middleware/__init__.py`, `per_call_lines_middleware.py`, `watched_entities.py`, `context_window_middleware.py`, `tool_subset_middleware.py`

## Context
llama.cpp reuses its KV cache only for a byte-identical prompt prefix. Several middlewares add per-call text; several no-LLM classifiers must see the user's raw words.

## Decision
- The system prompt is byte-identical between calls. Everything per-call goes at the END.
- The current time has minute precision, so every model call inside one run (tool call → result → answer) sends the same bytes. With no user turn, the time falls back into the system prompt so it is never lost; the request-context and reply-style lines are dropped on that call.
- Middleware order, outermost first:
  1. ToolSubset first — it trims the menu before the model call is assembled.
  2. Telemetry outside ActionMatch and FastPath, so their synthetic responses are recorded as model calls (the Metrics path count).
  3. Hassil — the match was made at the HTTP edge on untranslated text; the middleware only runs the resolved call. Same predicate at edge and agent, so a matched call always has the middleware.
  4. ActionMatch just before FastPath: a message that plainly names one action needs neither Needle nor the LLM.
  5. FastPath; its templated-reply depth is English-only cues, so only when the language layer guarantees English.
  6. PreFetch: inside FastPath (Needle sees the raw message), outside PerCallLines (decision sees text before `<home_context>`). The reminder rule needs the clock and ACTION tier.
  7. PerCallLines innermost: one middleware appends the per-call lines to the latest user turn in one pass (one copy of that message for all of them; a multimodal turn gets each as a text part), in a fixed order:
     - `<home_context>` (watched entities, from the `WatchedEntitiesContext` line provider; async path only, one TTL-cached state read, ADR 0013), for the LLM only. A fast-path hit with the block attached matched nothing, so every request fell through. Line providers are async callables passed to `PerCallLinesMiddleware(providers=...)`. `build_lines()` is the one function that orders the lines, and the eval runner's plain runs call it too, so the eval user turn always matches what production sends. "The latest user turn" is decided in one place, `latest_human()` in `app/agent/history.py`, which tool subsetting and the event runner also use.
     - request context (area, speaker); inner to FastPath so the classifier never sees it.
     - reply style: on the `assist` channel only, a constant spoken-answer line, never the system prompt. No per-channel `max_tokens`: a voice cap could cut a later tool call's JSON, and `num_predict` already bounds runaway generations. Markdown is stripped from the reply in code (`app/api/spoken.py`). Constant bytes, so every call in a run still matches the cached prefix.
     - current time, last: the very last thing in the prompt; everything before it stays a cacheable prefix.
- Request-rewriting middlewares use `request.override(...)` (langchain v1's immutable copy), never `dataclasses.replace` with a fallback.
- The history budget reserves room for chat-template framing and per-call additions the trimmer never sees (time line, request context, reply-style line, `<home_context>` only while ≤ WATCHED_ENTITIES_CAP entities). The budget has a floor; below it the server truncates (warning logged at build).

## Consequences
Reordering middleware or adding per-call text anywhere but the end silently costs prefix-cache hits or breaks classifiers. `tests/test_fast_path_wiring.py` pins the order.
