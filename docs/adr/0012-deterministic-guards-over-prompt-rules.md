# ADR 0012 — Deterministic guards over prompt rules

- Status: accepted · Recorded: 2026-12-12
- Code: `app/api/spoken.py`, `app/agent/middleware/per_call_lines_middleware.py`, `app/tools/adapter.py`, `app/ha/rest.py`

## Context
The agent runs on small local models (4B to 9B). They follow style and format instructions most of the time, not every time. A rule kept only in the prompt fails silently. For example, a voice reply asked for "no markdown" still comes back with `**`, and TTS reads it aloud. Task 11 (PR #55) first shipped the prompt line alone.

## Decision
- When code can check or enforce something deterministically, code does it. A prompt instruction may also ask for it, so the model gets it right first time, but it is only a hint and never the guarantee.
- Applies to output format (markdown, lists, length markers), ids leaking into user-visible text, value ranges, and anything else a function can test or rewrite.
- The guard lives at the narrowest seam that sees every case, e.g. `ChatTurn` for replies (`app/api/spoken.py`) and the tool adapter for tool output. Not inside one tool or one path.
- A guard that rewrites text keeps the original wherever the original is the record (checkpoint-matched overlays, telemetry). Only the outgoing text is rewritten.
- This is the same stance as the structural read-only guarantee (ADR 0005): safety comes from tier gating and allowlists, never from asking the model nicely.

## Consequences
A PR that adds a prompt rule a function could enforce also adds that function, or says why it can't be done in code. The `gosling-pre-pr` checklist has an item for it. Rules that only judgement can check, such as "be concise" or "answer in two sentences", stay prompt-only.
