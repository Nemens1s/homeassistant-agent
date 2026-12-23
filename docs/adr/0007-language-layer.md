# ADR 0007 — Language layer detection and masking rules

- Status: accepted · Recorded: 2026-12-09
- Code: `app/i18n/*`, `app/api/chat.py`, `app/startup.py`

## Decision
- Local detection first. lingua's confidences sum to 1 over the configured languages, so "top wins" is meaningless with two; a local result must be ≥ 0.9 (not `min_confidence`, which is lang-mt's scale).
- Short (1–2 word) or unsure text goes to lang-mt with the prior as a hint: a confident lang-mt detection overrides the prior; an unsure one falls back to it. A guessed source is redone with the believed language. Harness text (notes, notifications) uses the same local-first path, so English never round-trips.
- Thread language is kept for the most recently used threads only (LRU); every new UI conversation is a new thread. `resolve_context()` runs first: the speaker is the language prior.
- Placeholders use `[E1]` brackets: NLLB's sentencepiece vocabulary has no ⟦⟧ (→ `<unk>`).
- Glossary: names shorter than a minimum mask too much text; no `original_name` fallback (it is often just "Temperature"). Longest match first, whole words, a dot joins word chars (`light.kitchen`). Each form once, first wins. Patterns are compiled at refresh, not on request. `get_entries` is chunked to stay under the websocket's 1 MiB message limit (exceeding it drops the shared connection).
- Outbound text also masks slash commands (`/actions`), numbered after the names and restored verbatim: MT translates them as words (`/actions` → `/акции`). Only a `/` that starts a word counts, so URLs, paths, `on/off` and `1/2` pass through.
- Streaming: tokens go out in English (can't translate incrementally); `done` carries the native reply the frontend swaps in.
- `/api/history` overlay exists only with durable threads; rows before the match belong to turns the history cap dropped.
