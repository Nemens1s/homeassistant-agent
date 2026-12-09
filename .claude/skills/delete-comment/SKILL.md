---
name: delete-comment
description: Triage and delete `#` comments in homeassistant-agent (app/, tests/) under the comment ratchet. Use when asked to /delete-comment, to purge comments from files still listed in .comment-baseline.json, or when the comment ratchet test fails.
---

# /delete-comment

The repo bans `#` comments in `app/` and `tests/`. `scripts/comments.py` enforces it
through `tests/test_comment_ratchet.py`: files in `.comment-baseline.json` may keep at
most their listed count; every other file must have none. Tool pragmas (`noqa`,
`type: ignore`, `pragma: no cover`, `fmt:`) are not comments.

Arguments: optional file paths. With none, work through `.comment-baseline.json`
(`uv run python scripts/comments.py report` shows counts).

## Steps

1. Branch first (never commit to `main`; no worktrees).
2. Read every comment in scope *with the code around it*. Categorise each:
   - **Tautology** — repeats what the code says. Delete.
   - **Stale** — describes code/behaviour that no longer exists, plan steps,
     review rounds, "see note below". Delete.
   - **Excuse** — justifies a hack (placeholder values, compat shims, unused
     fields, "kept for future", speculative fallbacks, loose typing for tests).
     Delete AND write an issue note (below). Verify the hack is real by reading
     the code before filing.
   - **Decision Record** — a non-obvious *why* (ordering constraints, thresholds
     with a measured reason, external limits, safety invariants). Move into an ADR
     (below), then delete.
   When unsure between Tautology and Decision Record, ask: would a competent
   reader of this code make the wrong change without it? Yes → Decision Record.
3. Strip: `uv run python scripts/comments.py strip <files>` (keeps pragmas, drops
   comment-only lines, verifies the file still parses). Fix by hand anything it
   leaves odd (e.g. a block that is now empty needs `pass`).
4. If a comment was really documentation of a field or constant, prefer moving
   it into code the reader sees: a `Field(description=...)`, a docstring, or a
   better name.
5. Lock in the ratchet: `uv run python scripts/comments.py baseline`.
6. `uv run pytest -q` — must pass, warning-free.
7. Report: counts per category, ADRs touched, issues filed, lines removed
   (`git diff --stat`).

## Where things go

- **ADRs** and **excuse issue notes**: the locations are in
  `.claude/PRIVATE_NOTES.md` (local, gitignored). If it is missing, ask where
  they should go. For ADRs, append to the matching existing ADR (see the index
  `README.md`) before creating a new one; new ones are `NNNN-kebab-title.md`
  with Status, Code, Context (optional), Decision, Consequences, plus an index
  row. Issue notes: one `NN-slug.md` per hack (quoted comment, what the code
  does, proposed fix) plus a `README.md` index. Do not file GitHub issues
  unless asked.

## Rules

- Never name household languages or people in ADRs or issues.
- Comment removal is not user-visible: no CHANGELOG line.
- Run the `gosling-pre-pr` skill before offering a commit/PR.
