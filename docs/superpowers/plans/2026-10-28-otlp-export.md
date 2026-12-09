# Agent Gosling OTLP Export Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** When a new `otlp_endpoint` add-on option is set, Agent Gosling also sends its spans and logs to the central observability stack, and passes trace context to needle-service and Triglav `lang_mt` so that one request is one trace.

**Architecture:**
- The existing `TracerProvider`, with its SQLite exporter that the app reads from, gets a second `BatchSpanProcessor` with an OTLP/HTTP exporter.
- A separate `LoggerProvider` attaches an OTel `LoggingHandler` to the root logger.
- Outgoing HTTP calls to needle and lang-mt inject `traceparent`.
- Everything targets the central Alloy gateway: one base URL, with `/v1/traces` and `/v1/logs` appended.

**Tech Stack:** Python 3.14, uv, FastAPI, httpx, OpenTelemetry SDK, `opentelemetry-exporter-otlp-proto-http`.

**Spec:** `~/Desktop/Obsidian/Big Beautiful Brain/Claude Specs/general/2026-10-28-homelab-observability-design.md`. The central side is in `~/IdeaProjects/homelab-observability/docs/superpowers/plans/2026-10-28-observability-stack.md` (Task 2: the gateway at `http://obs.home:4318`).

## Global Constraints

- Branch `feat/otlp-export`, never `main`; Ilja pushes and merges. No Claude co-author trailer. Don't bump versions by hand: the post-merge workflow writes `pyproject.toml`'s version into `config.yaml`.
- `uv run pytest -q`; tests need no HA, LLM or network beyond `127.0.0.1`.
- **Default off.** With `otlp_endpoint` empty (the default), behaviour is byte-for-byte as today: no new processor, no handler, no header changes beyond what OTel's no-op propagation does.
- **The SQLite telemetry store stays.** OTLP is added *alongside* it. OTLP span export rides on the existing provider, so if local telemetry is disabled or the store fails to open, span export is off too. Log export is independent of that. *(Plan decision, to keep `init_telemetry`'s return contract unchanged for `main.py`.)*
- **Telemetry must never break or slow a request.** Batch processors only; exporter `timeout=5`; no exceptions escape setup.
- Endpoint paths: traces go to `<base>/v1/traces`, logs to `<base>/v1/logs`, with any trailing `/` on the base stripped. The explicit-endpoint exporters use the URL verbatim.
- Nothing leaves the LAN. The endpoint is LAN-only by convention; document that in the option's comment.
- Verify OTel import paths against the installed venv (house rule):
  - `opentelemetry.sdk._logs`
  - `opentelemetry.sdk._logs.export.BatchLogRecordProcessor`
  - `opentelemetry.exporter.otlp.proto.http._log_exporter.OTLPLogExporter`

## Review Focus

1. **Endpoint set but unreachable** (stack down, typo). Chat latency is unchanged and the add-on keeps serving. Test: `test_unreachable_endpoint_does_not_block_spans_or_logs`.
2. **Endpoint with a trailing slash or path** (`http://obs.home:4318/`). It must still hit `/v1/traces`, not `//v1/traces`. Test: `test_endpoint_trailing_slash_is_normalised`.
3. **Calls to needle or lang-mt outside any span** (startup probes, health checks). No `traceparent` header, no error. Test: `test_no_traceparent_without_active_span`.
4. **Log flood from a chatty library** at DEBUG. Only INFO and above is exported; `httpx` and `httpcore` are capped at WARNING for the OTLP handler. Test: `test_log_export_skips_debug_and_httpx_info`.
5. **Shutdown with spans or logs queued.** Both providers flush and shut down within the existing teardown and never hang the add-on stop. Test: `test_shutdown_flushes_both_providers`.

---

### Task 1: Setting and add-on option

**Files:**
- Modify: `app/config.py` (`Settings`), `config.yaml` (`schema`)
- Test: `tests/test_telemetry_config.py`

**Interfaces:**
- Produces: `Settings.otlp_endpoint: str = ""`. Add-on schema entry `otlp_endpoint: "str?"`, placed next to the `telemetry_*` keys, with the comment `# LAN observability gateway, e.g. http://obs.home:4318. Empty = off.`

- [ ] **Step 1:** Add `test_otlp_endpoint_defaults_to_empty` (`Settings(_env_file=None).otlp_endpoint == ""`). Run it; expected FAIL.
- [ ] **Step 2:** Add the field and the schema entry.
- [ ] **Step 3:** Run `uv run pytest -q`; expected pass. Commit: `feat(config): otlp_endpoint option`.

---

### Task 2: OTLP span export alongside SQLite

**Files:**
- Modify: `pyproject.toml` (add `opentelemetry-exporter-otlp-proto-http`), `uv.lock`, `app/telemetry/setup.py`
- Create: `tests/otlp_sink.py` (a fixture helper), imported from `tests/conftest.py`
- Test: `tests/test_telemetry_otlp.py`

**Interfaces:**
- Consumes: `Settings.otlp_endpoint`.
- Produces:
  - `app.telemetry.setup.otlp_url(base: str, signal: str) -> str`: `otlp_url("http://h:4318/", "traces") == "http://h:4318/v1/traces"`.
  - `init_telemetry(settings)` keeps its signature and return contract. When the SQLite provider is created and `settings.otlp_endpoint` is non-empty, it adds `BatchSpanProcessor(OTLPSpanExporter(endpoint=otlp_url(..., "traces"), timeout=5))`.
  - Fixture `otlp_sink`: a threaded `http.server` on `127.0.0.1:<free port>` that records `(path, body)` for each POST and answers 200. It exposes `.url` and `.requests`.

- [ ] **Step 1: Write the failing tests.**
  - `test_endpoint_trailing_slash_is_normalised`: covers `otlp_url` with and without the trailing slash.
  - `test_spans_go_to_sqlite_and_otlp(tmp_path, otlp_sink)`:
    1. `init_telemetry` with the db path and `otlp_endpoint=otlp_sink.url`.
    2. Use the provider's tracer, not the global one, to avoid set-once issues: `provider.get_tracer("t")`.
    3. Emit span `probe`, then `provider.force_flush()`.
    4. Assert the sink got a `/v1/traces` POST containing `b"probe"`, and the SQLite store has the span (reuse the read helper from `tests/test_telemetry_sqlite_exporter.py`).
  - `test_no_otlp_processor_when_endpoint_empty`: with the endpoint empty, the sink gets nothing after a flush.
  - `test_unreachable_endpoint_does_not_block_spans_or_logs`, spans part:
    1. Use the endpoint `http://127.0.0.1:9`.
    2. Time 50 span cycles; assert under 0.5 s.
    3. `shutdown_telemetry` returns within 10 s.
- [ ] **Step 2:** Run `uv run pytest tests/test_telemetry_otlp.py -q`. Expected: FAIL.
- [ ] **Step 3:** Run `uv add "opentelemetry-exporter-otlp-proto-http"`, then implement `otlp_url` and the extra processor.
- [ ] **Step 4:** Run `uv run pytest -q`. Expected: all pass, including the existing `test_telemetry_setup.py`.
- [ ] **Step 5:** Commit: `feat(telemetry): export spans over OTLP when configured`.

---

### Task 3: OTLP log export

**Files:**
- Modify: `app/telemetry/setup.py`, `app/main.py` (startup next to `init_telemetry`; `_teardown`)
- Test: `tests/test_telemetry_otlp.py` (extend)

**Interfaces:**
- Produces:
  - `init_log_export(settings) -> LoggerProvider | None`.
    - Returns None when `otlp_endpoint` is empty.
    - Otherwise:
      - Creates a `LoggerProvider` with resource `service.name=gosling`.
      - Adds `BatchLogRecordProcessor(OTLPLogExporter(endpoint=otlp_url(..., "logs"), timeout=5))`.
      - Attaches a `LoggingHandler(level=logging.INFO)` to the root logger. The handler has a filter that drops records below WARNING from loggers whose names start with `httpx`, `httpcore` or `opentelemetry`. The last one prevents export-failure feedback loops.
    - Never raises. On error it logs a warning once and returns None.
  - `shutdown_log_export(provider: LoggerProvider | None) -> None`: removes the handler from the root logger, then calls `provider.shutdown()`, ignoring errors.
  - `main.py` stores the provider on `app.state.log_export` and passes it to `_teardown`, which calls `shutdown_log_export` next to `shutdown_telemetry`.

- [ ] **Step 1: Write the failing tests.**
  - `test_logs_reach_otlp_with_trace_id(otlp_sink)`:
    1. `init_log_export`
    2. Inside a span from an SDK `TracerProvider`, `logging.getLogger("agent").info("hello-otlp")`.
    3. `provider.force_flush()`
    4. Assert a `/v1/logs` POST whose body contains `b"hello-otlp"` and the span's trace ID bytes.
  - `test_log_export_skips_debug_and_httpx_info`: `agent` DEBUG and `httpx` INFO produce no POST containing either message.
  - `test_init_log_export_off_when_endpoint_empty`: returns None, and no new handler is on the root logger.
  - `test_unreachable_endpoint_does_not_block_spans_or_logs`, logs part: 200 `info` calls take under 0.5 s with endpoint `http://127.0.0.1:9`.
  - `test_shutdown_flushes_both_providers`: after `shutdown_log_export` the handler is gone from the root logger, and the queued record was POSTed.
- [ ] **Step 2:** Run them; expected FAIL.
- [ ] **Step 3:** Implement per Interfaces and wire it into `main.py`.
- [ ] **Step 4:** Run `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5:** Commit: `feat(telemetry): export logs over OTLP when configured`.

---

### Task 4: Pass trace context to needle and lang-mt

**Files:**
- Modify: `app/needle/remote_backend.py` (`RemoteNeedleBackend.classify`), `app/i18n/client.py` (`LangMTClient.translate`, and `detect` if present)
- Test: `tests/test_needle_remote_backend.py` (new or extended), `tests/test_i18n_client.py`

**Interfaces:**
- Consumes: the needle plan (`/classify` honours `traceparent`) and the Triglav plan (`/v1/translate` and `/v1/detect` honour `traceparent`).
- Produces: each outgoing POST carries the headers from `opentelemetry.propagate.inject(headers)`, built fresh per call and passed as `headers=` to `self._client.post`. The payload is unchanged.

- [ ] **Step 1: Write the failing tests** with the `httpx.MockTransport` pattern from `tests/test_i18n_client.py`. Install a real SDK `TracerProvider` in the test via a fixture, the same way the existing span tests do.
  - `test_translate_sends_traceparent_inside_span`: inside a span, the captured request has `traceparent` matching `00-<span trace id 032x>-[0-9a-f]{16}-01`.
  - `test_needle_classify_sends_traceparent_inside_span`: same check for `RemoteNeedleBackend`.
  - `test_no_traceparent_without_active_span`: outside any span, the header is absent for both clients.
- [ ] **Step 2:** Run them; expected FAIL.
- [ ] **Step 3:** Implement per Interfaces.
- [ ] **Step 4:** Run `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5:** Commit: `feat: propagate trace context to needle and lang-mt`.

---

### Task 5: Deploy and verify (after merge, on Ilja's go)

- [ ] **Step 1:** Ilja updates the add-on in HA. Then set the add-on option `otlp_endpoint: http://obs.home:4318`. HAOS uses AdGuard on the router (nameserver `192.168.3.1`), so `obs.home` resolves. If it doesn't, use the LXC IP.
- [ ] **Step 2: Verify.**
  - Send one chat message through the ingress UI.
  - Grafana Tempo: search `{resource.service.name="gosling"}`. The trace shows the agent spans plus child spans from `lang_mt` (if the language layer is on) and `needle.classify` (once the needle plan is deployed).
  - Loki: `{service_name="gosling"}` shows the agent's INFO lines, and the log → trace link opens the same trace.
- [ ] **Step 3:** Confirm `/api/health` still answers and the ingress telemetry views, which read SQLite, still show the request.
