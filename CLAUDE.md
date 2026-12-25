# Agent Gosling — project guide

Home Assistant add-on: a LangChain agent over HA state, powered by a local
llama.cpp server (any OpenAI-compatible cloud endpoint optional).
Read tools, menu-only actions + audit, streaming chat, event notes, the
language layer and degraded (command) mode are all implemented; their specs
and plans live in `docs/superpowers/`.

## Commands

- **Python: ALWAYS `uv run python` / `uv pip`** (`uv sync` creates `.venv` at
  repo root with Python 3.14, pinned in `.python-version` — the add-on image
  ships the same version; never system python).
- Tests: `uv run pytest -q` — fast, no HA/LLM needed; CI runs it on
  every PR (`.github/workflows/tests.yml`).
  The run is warning-free; any new warning is a finding.
- Capability REPL: `uv run python -m app.cli` (needs `.env` + live HA + LLM server).
- Tool-selection evals: `uv run python -m tests.evals.run` (needs a live
  LLM server; deliberately NOT collected by pytest).
- No-LLM tier E2E: `uv run python -m tests.e2e.run` (live HA, Needle and
  lang-mt; never builds an LLM; NOT collected by pytest). Evals opt the
  no-LLM tiers out, so they grade the model only.
- Eval results viewer: `uv run python -m tests.evals.view` (read-only page
  over `.evals/`; compare up to 3 runs).
- Server (dev): `uv run uvicorn app.main:create_app --factory --port 8099`.

## Dev environment

`.env` keys: `HA_BASE_URL`, `HA_TOKEN` (or `SUPERVISOR_TOKEN` — alias),
`LLM_URL`, `LLM_MODEL`. Config is one pydantic-settings
class in `app/config.py`; in the addon container it reads
`/data/options.json` instead (keys must match Settings field names exactly).

## Architecture (app/)

Each bullet: what it is, the invariant a change must not break, where the
detail lives. Read the linked ADR before changing the area.

- `tools/` — `base.py` (`ToolDefinition`, `ToolResult`), `registry.py`
  (**adding a tool = one module exporting `TOOL` + one line in
  `_DEFAULT_MODULES`**, plus an `available=` probe if something must back
  it; `ToolRegistry` is built once at startup and passed explicitly, never
  on `ToolContext`), `adapter.py` (THE seam:
  error envelopes, audit log, loop guard, ACTION gate — handlers never raise
  or log), `context.py` (handlers get clients via `ToolContext`, never import
  them; must tolerate `ctx.ws is None`), `helpers/` (shared utilities,
  register nothing). ADRs 0002, 0005, 0011, 0014.
- `ha/` — `rest.py` (GETs + one `call_service`, write-domain allowlist) and
  `websocket.py` (persistent, id-correlated, cached registries). ADR 0010.
- `agent/` — `llm.py` (`build_llm`; llama.cpp-only sampling via
  `extra_body`, OpenAI-spec params elsewhere, none at all with
  `llm_sampling: server` — ADR 0015), `llm_health.py` (outage vs bad
  output, busy-server hold), `factory.py` (`create_agent` + middleware stack; the system prompt
  stays byte-identical, per-call text goes at the END), `run_scope.py`
  (per-run facts the agent never sees). Middleware order and each no-LLM tier
  (ActionMatch, FastPath, PreFetch, Hassil): ADRs 0001, 0003; pinned by
  `tests/evals/deterministic.yaml` and `tests/test_fast_path_wiring.py`.
- `health.py` — `ServiceHealth` per HTTP dependency (LLM, fast path,
  lang-mt), independent of each other. ADR 0004.
- `i18n/` — language layer at the HTTP edge (off by default). The agent core
  never sees non-English text; every lang-mt failure fails open to English.
  ADR 0007, spec `2026-09-29-multilingual-language-layer-design.md`.
- `intents/` — HassIL tier (off by default), matches the untranslated
  message against templates declared by `INTENT:` clauses. ADR 0008,
  `docs/template-commands.md`, spec `2026-12-02-hassil-tier-design.md`.
- `skills/` — user-supplied markdown playbooks, off by default; nothing ships
  in `app/skills/`. Format: `docs/examples/skills/`.
- `events/` + `memory/store.py` — proactive notes: one `subscribe_trigger`,
  SQL matching, saved actions run without an LLM; `NoteStore` never raises.
  ADR 0006, specs `2026-10-04-event-memory-notes-design.md`,
  `2026-10-05-direct-scheduled-actions-design.md`.
- `degraded/` — `CommandRouter`: slash commands always, free text only while
  the LLM is down. Runs tools through the adapter; never checkpointed.
  ADRs 0003, 0004.
- `startup.py` — named startup steps shared by `main.py`, `cli.py` and the
  eval/e2e harnesses (not collected by pytest: run them after a change); each
  registers its cleanup on one `AsyncExitStack` (teardown = reverse setup).
- `api/` + `main.py` — FastAPI app factory (`create_app --factory`), no
  import-time singletons; routers read `request.app.state`. `ChatTurn` owns
  routing/translation/outage; `assist` replies are de-markdowned in code
  (`api/spoken.py`). `/api/health` always returns 200.
- `cache.py` — `TtlCache`, the one TTL cache (coalesced misses, failures
  never cached, stamp after load). No hand-rolled caches. ADR 0013.
- `db.py` — the app's only `sqlite3.connect` (the checkpointer opens its
  own): autocommit, 5 s busy timeout, WAL; group writes with
  `transaction()`. Stores fail open. ADR 0009.
- `retention.py` — daily pruning of telemetry and idle threads. ADR 0009.

## Hard rules

- No `#` comments in `app/` or `tests/` (pragmas excepted). The *why* goes in
  ADRs (`docs/adr/`), docstrings or names. `tests/test_comment_ratchet.py`
  enforces it against `.comment-baseline.json`, whose counts only go down;
  `/delete-comment` works the backlog. Before changing an area, read the
  ADRs whose `Code:` line lists the files you touch; a change that
  contradicts one updates it (or adds a new ADR) in the same PR.
  Local-only notes: @.claude/PRIVATE_NOTES.md (gitignored; may not exist).
- Read-only guarantee is structural, not a runtime flag: tier gating + the
  REST client's write-domain allowlist (empty unless `allow_actions`) + the
  WS command allowlists.
- Tool output is always `ToolResult...to_json()` compact JSON — never
  `str(dict)`, never raw exceptions.
- Prompt rules are hints, code is the guarantee: anything code can check or
  enforce (format, markdown, ids in replies, ranges) gets a deterministic
  guard in the same PR as the prompt line (`docs/adr/0012`).
- langchain v1 API only (`create_agent`, `langchain.agents.middleware`);
  verify API details against the installed venv (`inspect`), don't trust
  training data — this has bitten before.
- No direct commits or pushes to `main` — they are rejected by branch protection. All changes go through a feature branch and a PR.
- Prefer plain, readable Python: regular `for` loops over comprehensions,
  explicit steps over clever one-liners. Optimize for readability, not
  brevity.
- Writes are menu-only: the agent's action tools are `trigger_action` (only
  `automation.ai_*` / `script.ai_*`) and `notify_user` (only
  `settings.notify_action`, itself a `script.ai_*`; it translates, and may
  silently suppress when event confirmations are off). Every ACTION-tier call
  is gated in `tools/adapter.py` by a fail-closed point-read of
  `settings.ai_actions_switch` (default `input_boolean.ai_triggered_actions`).
  Off/unreadable ⇒ refused (`ai_disabled` / `ai_gate_unavailable`). The memory
  note tools are READ tier on purpose: they write agent-local state, never HA.
- Every user-visible change adds a line to `CHANGELOG.md` in the same PR,
  under the version the merge will produce (every merge is a release): the
  next patch by default; for a minor/major release set it by hand in
  `pyproject.toml` + `config.yaml` and the bump workflow skips the bump.
- The `ai_*` scripts/automations live in the user's Home Assistant config,
  not here; this repo only defines their contract.

## Where things live

- Specs: `docs/superpowers/specs/` · Plans: `docs/superpowers/plans/` ·
  Decisions: `docs/adr/` (index in its `README.md`).
- Deployment: `docs/DEPLOYMENT.md` (addon install, standalone docker build;
  `--build-arg BUILD_ARCH=aarch64` for ARM).
- Addon packaging: `config.yaml` (options schema mirrors Settings),
  `run.sh` (bashio, uvicorn --factory), `Dockerfile` (Debian base, Python
  installed by uv from `.python-version`). Version: `pyproject.toml` is the
  source; the post-merge bump workflow writes it to `config.yaml` too.
