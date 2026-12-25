# Server-Owned Sampling and Thinking by Default Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add an `llm_sampling: server` mode that sends no sampling fields, so a server or router sets them per model. Turn thinking on by default. Hold the agent in command mode for a while after a `503`. Warn when the context size could not be read. Log which model answered.

**Architecture:** All request shaping stays in `app/agent/llm.py`. The busy hold extends the existing `ServiceHealth` passive hold (ADR 0004) with a per-call length worked out in `app/agent/llm_health.py`. The context warning sits next to the provider probe. No new provider, and no knowledge of any router product.

**Tech Stack:** Python 3.14, pydantic-settings, langchain v1 / langchain_openai `ChatOpenAI`, openai SDK, pytest.

**Spec:** `/Users/ilniko/Desktop/Obsidian/Big Beautiful Brain/Claude Specs/homeassistant-agent/2026-12-25-server-owned-sampling-design.md`

## Global Constraints

- Never name a specific router product (code, tests, docs, ADR, changelog, commits, PR). Say "a server or router that sets its own sampling defaults".
- `llm_sampling: "agent" | "server"`, default `"agent"`. `"agent"` is byte-for-byte today's request on every provider.
- `"server"` sends none of `temperature`, `top_p`, `min_p`, `top_k`, `repeat_penalty`, `repetition_penalty`. `seed` and `max_tokens` are always sent.
- `llm_thinking` defaults to `True`; `num_predict` defaults to `4096`.
- Never send a non-OpenAI field on the OpenAI-compatible path (`extra_body` stays `None` there).
- Release `0.6.0`, set by hand in `pyproject.toml` and `config.yaml`, with a `## 0.6.0` CHANGELOG section.
- No `#` comments in `app/` or `tests/`. Use plain `for` loops, not comprehensions. Tests: `uv run pytest -q`, and the run must be warning-free.
- Work on branch `feat/server-owned-sampling` (already created). No worktrees.

## Review Focus

1. A `503` with `Retry-After: 3600` must not hold the agent off for an hour. Cap it at `LLM_BUSY_HOLD_MAX_S` (Task 3).
2. A `Retry-After` that is not a number (an HTTP date or junk) falls back to the default hold, and nothing raises (Task 3).
3. On the streaming path, the outage reaches `after_outage` as a rebuilt `ConnectionError`, which loses the status. The hold length must travel in the `llm_unavailable` event (Task 3).
4. With `llm_sampling: server` and `llm_thinking: false` on llamacpp, `extra_body` is exactly `{"chat_template_kwargs": {"enable_thinking": False}}`. The thinking switch is the agent's, so it is not a sampling field (Task 1).
5. A llamacpp probe that read `n_ctx` sets `num_ctx` through `model_copy(update=...)`, so no warning fires. An explicit `num_ctx` option suppresses it too (Task 2).

---

### Task 1: `llm_sampling` option and new defaults

**Files:**
- Modify: `app/config.py:39-66` (LLM fields)
- Modify: `app/agent/llm.py` (`_build_llamacpp`, `_openai_compat_kwargs`)
- Modify: `config.yaml` (schema: add `llm_sampling: "list(agent|server)?"` after `llm_thinking`)
- Test: `tests/test_llm.py`, `tests/test_config.py`

**Interfaces:**
- Produces: `Settings.llm_sampling: Literal["agent", "server"] = "agent"`, `Settings.llm_thinking = True`, `Settings.num_predict = 4096`.

- [ ] **Step 1: Write the failing tests in `tests/test_llm.py`.** Replace `test_llamacpp_thinking_off_by_default` with `test_llamacpp_thinking_on_by_default` (no `chat_template_kwargs` in `extra_body`, `max_tokens == 4096`). Change `test_openai_compat_forwards_sampling_params_via_extra_body` to pass `llm_thinking=False` explicitly and expect `"repetition_penalty": 1.15` next to `"repeat_penalty": 1.15` in `extra_body`. Add:

```python
def test_server_sampling_llamacpp_sends_no_sampling_fields():
    s = Settings(_env_file=None, llm_provider="llamacpp", llm_url="http://x:8080",
                 llm_sampling="server", temperature=0.3, top_p=0.9, seed=7)
    llm = build_llm(s)
    assert llm.temperature is None
    assert llm.top_p is None
    assert llm.extra_body is None
    assert llm.seed == 7
    assert llm.max_tokens == 4096


def test_server_sampling_keeps_thinking_switch():
    s = Settings(_env_file=None, llm_provider="llamacpp", llm_url="http://x:8080",
                 llm_sampling="server", llm_thinking=False)
    assert build_llm(s).extra_body == {"chat_template_kwargs": {"enable_thinking": False}}


def test_server_sampling_openai_path_sends_no_sampling_fields():
    s = Settings(_env_file=None, llm_provider="openai", llm_url="http://x/v1",
                 llm_sampling="server", llm_model="home-assistant")
    llm = build_llm(s)
    assert llm.temperature is None
    assert llm.top_p is None
    assert llm.extra_body is None
    assert llm.model_name == "home-assistant"


def test_server_sampling_request_body_has_no_sampling_keys():
    s = Settings(_env_file=None, llm_provider="llamacpp", llm_url="http://x:8080",
                 llm_sampling="server")
    params = build_llm(s)._get_request_payload([("user", "hi")])
    for key in ("temperature", "top_p", "min_p", "top_k", "repeat_penalty", "repetition_penalty"):
        assert key not in params
    assert params["seed"] == 42
```

In `tests/test_config.py`, add `test_llm_sampling_defaults_to_agent_and_rejects_other_values`: the default is `"agent"`, `"server"` is accepted, and `"router"` raises `pydantic.ValidationError`. Flip `test_llm_thinking_round_trips_from_options_json`: the default is now `True`, and options `{"llm_thinking": False}` load as `False`.

- [ ] **Step 2: Run** `uv run pytest -q tests/test_llm.py tests/test_config.py`. Expected: FAIL (`llm_sampling` is unknown, and the old defaults are still in place).

- [ ] **Step 3: Implement.** In `app/config.py`, add `llm_sampling: Literal["agent", "server"]` with a `Field` description: "agent = send the sampling options below; server = send none, the server or a router in front of it picks per model." Change the `llm_thinking` default and description: on by default, and off sends `enable_thinking=false` on the llamacpp path only. Set `num_predict` to `4096` and update the comment above it to cover room for a reasoning block. In `app/agent/llm.py`:
  - `_openai_compat_kwargs` sets `temperature` and `top_p` to `None` when `llm_sampling == "server"`. Add `sampling=%s` to the `ChatOpenAI params:` log line.
  - `_build_llamacpp` adds `min_p`, `top_k`, `repeat_penalty` and `repetition_penalty` (same value: llama.cpp reads the first, other llama.cpp-style servers the second; this lenient path ignores unknown keys) only for `"agent"`. It adds `chat_template_kwargs` when thinking is off, whatever the sampling mode. An empty dict becomes `extra_body=None`.
  - Update both docstrings.
  - Before writing the payload test, confirm with `inspect.getsource(ChatOpenAI._get_request_payload)` in the venv that `None` params are dropped from the payload. If they are not, drop them in `_openai_compat_kwargs` by not passing the keys.

- [ ] **Step 4: Run** `uv run pytest -q`. Expected: all pass, no warnings. Fix any other test that pinned the old defaults (`git grep -n "num_predict\|llm_thinking" tests`).

- [ ] **Step 5: Commit**

```bash
git add app/config.py app/agent/llm.py config.yaml tests/test_llm.py tests/test_config.py
git commit -m "feat: llm_sampling server mode; thinking on and num_predict 4096 by default"
```

---

### Task 2: Warn when the context size was not read

**Files:**
- Modify: `app/agent/llm_probe.py` (add a function)
- Modify: `app/main.py:84` and `app/cli.py:266` (call it right after `resolve_llm_settings`)
- Test: `tests/test_llm_probe.py`

**Interfaces:**
- Consumes: `Settings.model_fields_set` (pydantic). `resolve_llm_settings` already puts `num_ctx` into it through `model_copy(update=...)` when `/props` gives `n_ctx`.
- Produces: `warn_if_num_ctx_unknown(settings: Settings) -> None`.

- [ ] **Step 1: Write the failing tests:**

```python
def test_warns_when_num_ctx_was_not_read_or_set(caplog):
    s = Settings(_env_file=None, llm_provider="openai", llm_url="http://x/v1")
    with caplog.at_level(logging.WARNING, logger="agent.llm"):
        warn_if_num_ctx_unknown(s)
    assert "num_ctx" in caplog.text
    assert "8192" in caplog.text


def test_no_warning_when_num_ctx_set_explicitly(caplog):
    s = Settings(_env_file=None, llm_provider="openai", llm_url="http://x/v1", num_ctx=65536)
    with caplog.at_level(logging.WARNING, logger="agent.llm"):
        warn_if_num_ctx_unknown(s)
    assert caplog.text == ""


def test_no_warning_when_probe_read_num_ctx(caplog):
    s = Settings(_env_file=None, llm_provider="auto", llm_url="http://x")
    s = s.model_copy(update={"llm_provider": "llamacpp", "num_ctx": 32768})
    with caplog.at_level(logging.WARNING, logger="agent.llm"):
        warn_if_num_ctx_unknown(s)
    assert caplog.text == ""
```

- [ ] **Step 2: Run** `uv run pytest -q tests/test_llm_probe.py`. Expected: FAIL (ImportError).

- [ ] **Step 3: Implement** `warn_if_num_ctx_unknown`. If `"num_ctx" in settings.model_fields_set`, return. Otherwise log one warning: `"num_ctx: the server did not report its context size; budgeting history for %d tokens. Set num_ctx to the model's context size."`. Call it once in `main.py` and once in `cli.py`, right after the `resolve_llm_settings` call. It is not called on re-resolve.

- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS.

- [ ] **Step 5: Commit** `feat: warn at startup when the LLM context size is unknown`.

---

### Task 3: Busy server (`503`) holds the LLM down

**Files:**
- Modify: `app/health.py` (`mark_down`)
- Modify: `app/agent/llm_health.py` (new function and constants)
- Modify: `app/agent/streaming.py:129-133` (the `llm_unavailable` event carries `hold_s`)
- Modify: `app/api/chat.py:324-331` (`after_outage`), `:396`, `:470` (callers)
- Test: `tests/test_health.py`, `tests/test_llm_health.py`, plus the existing streaming/chat outage tests (`git grep -ln "llm_unavailable" tests`)

**Interfaces:**
- Produces:
  - `ServiceHealth.mark_down(self, error: object = None, hold_s: float | None = None) -> None`. When `hold_s` is given, it is used for this call instead of `passive_hold_s`.
  - `LLM_BUSY_HOLD_S = 60.0` and `LLM_BUSY_HOLD_MAX_S = 300.0` in `llm_health.py`.
  - `outage_hold_s(exc: BaseException) -> float | None`. It walks the cause/context chain as `is_llm_outage` does. For an `openai.APIStatusError` with `status_code == 503`, it returns `min(Retry-After seconds, LLM_BUSY_HOLD_MAX_S)` when the header is a positive number, and `LLM_BUSY_HOLD_S` otherwise. It returns `None` for anything else.
  - `ChatTurn.after_outage(self, exc: Exception, hold_s: float | None = None) -> Reply`, which passes `hold_s` to `mark_down`.
  - The streaming event becomes `{"type": "llm_unavailable", "error": ..., "hold_s": outage_hold_s(exc)}`.

- [ ] **Step 1: Write the failing tests.** In `tests/test_health.py`, add `test_mark_down_hold_overrides_passive_hold`: `ServiceHealth("llm", probe_ok)` with no `passive_hold_s`, then `mark_down("busy", hold_s=60.0)`, then `await check()`. It stays `DOWN`. After `mark_down("x")` with no hold, a passing `check()` brings it `UP`. In `tests/test_llm_health.py`, build `openai.InternalServerError(message="busy", response=httpx.Response(503, headers=..., request=httpx.Request("POST", "http://x/v1/chat/completions")), body=None)` and assert:
  - no header → `60.0`
  - `Retry-After: 20` → `20.0`
  - `Retry-After: 3600` → `300.0`
  - `Retry-After: Wed, 21 Oct 2026 07:28:00 GMT` → `60.0`
  - `Retry-After: 0` → `60.0`
  - a `500` → `None`
  - `httpx.ConnectError("x")` → `None`
  - the 503 error wrapped as the `__cause__` of a `RuntimeError` → `60.0`

  In the streaming outage test, assert the event has `hold_s == 60.0` for a 503 and `hold_s is None` for a connection error. In the chat outage tests, assert that a 503 leaves `llm_health` down through one passing probe.

- [ ] **Step 2: Run** `uv run pytest -q tests/test_health.py tests/test_llm_health.py`, plus the streaming and chat test files. Expected: FAIL.

- [ ] **Step 3: Implement.**
  - `mark_down` uses `hold_s` if it is not `None`, else `passive_hold_s`. It sets `_hold_until` only when the chosen value is above 0.
  - `outage_hold_s`: as specified in Interfaces above.
  - `streaming.py` adds `hold_s` to the event.
  - `chat.py`: the non-streaming caller passes `outage_hold_s(exc)`; the streaming caller passes `event.get("hold_s")`.

- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS, no warnings.

- [ ] **Step 5: Commit** `feat: a busy LLM server (503) keeps command mode for its Retry-After`.

---

### Task 4: Log which model answered

**Files:**
- Modify: `app/agent/reasoning_chat_openai.py`
- Test: `tests/test_reasoning_chat_openai.py` (create)

**Interfaces:**
- Consumes: the `model` field of each streamed chunk. `gen_ai.response.model` telemetry already reads `response_metadata["model_name"]` (`telemetry_middleware.py:90`), so telemetry needs no change. Step 1 checks that the streamed message really carries the field.
- Produces: one INFO line on logger `agent.llm`, `"llm: answered by %s"`. It is emitted only when the model name differs from the last one this process logged. It is never logged per chunk.

- [ ] **Step 1: Write the failing tests.** Call `ReasoningChatOpenAI(model="home-assistant", api_key="none")._convert_chunk_to_generation_chunk(chunk, AIMessageChunk, {})` with dict chunks shaped like OpenAI stream chunks (`{"id": "c1", "model": "nemotron", "choices": [{"index": 0, "delta": {"content": "hi"}}]}`). Assert:
  - Two chunks from `nemotron` give exactly one `answered by nemotron` record.
  - A later `qwen4` chunk adds `answered by qwen4`.
  - `gen_chunk.message.response_metadata.get("model_name") == "nemotron"` on the chunk that carries `model`. If langchain_openai already guarantees this, the assertion pins it; if it doesn't, set the value in the override.
  - Reset the module-level last-model state between tests with a fixture.

- [ ] **Step 2: Run** `uv run pytest -q tests/test_reasoning_chat_openai.py`. Expected: FAIL (no log line).

- [ ] **Step 3: Implement.** Use a module-level `_last_response_model: str | None`, compared and set in `_convert_chunk_to_generation_chunk` from `chunk.get("model")`. The run is async, so no lock is needed. Make it a plain function `_note_response_model(name: str | None) -> None` so the hot path does one comparison per chunk.

- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS.

- [ ] **Step 5: Commit** `feat: log the model that answered when it changes`.

---

### Task 5: Docs, ADRs, changelog, version 0.6.0

**Files:**
- Create: `docs/adr/0015-server-can-own-sampling.md` (format as in ADR 0004: Status, Recorded 2026-12-25, `Code:` line listing `app/agent/llm.py`, `app/config.py`, `app/agent/llm_health.py`, `app/agent/llm_probe.py`, `app/health.py`)
- Modify: `docs/adr/README.md` (index row), the ADR 0004 file (one decision line for the 503 hold)
- Modify: `CLAUDE.md` (the `agent/` bullet: "llama.cpp-only sampling via `extra_body` unless `llm_sampling: server`"), `README.md:74-78`, `docs/DEPLOYMENT.md:58-62`
- Modify: `CHANGELOG.md` (new `## 0.6.0` at the top), `pyproject.toml` and `config.yaml` (`version: "0.6.0"`)

- [ ] **Step 1: Write ADR 0015.**
  - Decision: per-model sampling belongs to the server or a router in front of it. The agent owns only `seed`, `max_tokens` and the thinking switch, and `llm_sampling: server` lets it step aside.
  - Why: the agent can't know which model will answer an alias. Routers fill only missing keys. Backends spell fields differently (one server reads `repetition_penalty`, llama.cpp reads `repeat_penalty`). Rule: on the lenient llamacpp path a field spelled differently across servers goes out under every known name; the OpenAI-compatible path never sends either.
  - Rejected: per-model profiles in the agent, and sending every field.
  - Also record that thinking is on by default now that hardware allows it, and `num_predict` is 4096.

- [ ] **Step 2: Update ADR 0004.** "A 503 holds the LLM down for its `Retry-After` (default 60 s, capped at 300 s): a busy server answers instantly, and its probe route stays up, so without the hold every message would hit the refusal first."

- [ ] **Step 3: Update README and DEPLOYMENT.**
  - Rewrite the thinking paragraphs: on by default, off sends `enable_thinking: false` on llamacpp, and the OpenAI-compatible path sends nothing.
  - Add a "Behind a model router" paragraph: set `llm_sampling: server`, `llm_model` to the router's alias, and `num_ctx` to the smallest context among the models behind it. The router's per-model defaults then pick sampling and thinking.
  - Mention `llm_sampling` in the hidden-options list.

- [ ] **Step 4: CHANGELOG `## 0.6.0`.**
  - `### Changed`: thinking is on by default, and `num_predict` defaults to 4096. To get the old behaviour back, set `llm_thinking: false` and `num_predict: 512`.
  - `### Added`: `llm_sampling: server`; the context-size warning; the busy-server hold; the answered-by log line.
  - Bump both version files to `0.6.0`.

- [ ] **Step 5: Verify.** Run `uv run pytest -q` (all pass, no warnings), then `git grep -n -i` for the router's and the servers' product names over `app tests docs README.md CHANGELOG.md CLAUDE.md config.yaml`. Expected: no matches except existing ones, if any (check them with `git diff main`).

- [ ] **Step 6: Commit** `docs: ADR 0015, server-owned sampling docs, 0.6.0 changelog and version`.

---

### Task 6: Live checks and pre-PR review (manual, not committed)

- [ ] **Step 1:** Run the `gosling-pre-pr` skill and fix what it finds.
- [ ] **Step 2:** With `.env` pointing at the router (`LLM_URL=<router>/v1`, `LLM_MODEL=home-assistant`, `LLM_SAMPLING=server`, `NUM_CTX=65536`), run `uv run python -m app.cli`. Check:
  - the startup log line shows `sampling=server thinking=on`
  - one question gives an `answered by <model>` line
  - the reasoning streams to `show_thinking`
- [ ] **Step 3:** Run `uv run python -m tests.evals.run` once per model behind the alias. Note the run files for the PR description. Do not commit `.evals/`.
- [ ] **Step 4:** Run `uv run python -m tests.e2e.run`. It exercises the startup steps touched in Task 2.
