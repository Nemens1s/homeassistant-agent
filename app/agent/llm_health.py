"""LLM-, fast-path- and lang-mt-specific health pieces: the probes ServiceHealth runs,
the rule for which exceptions mean "the service is down" (as opposed to "the
model answered badly"), and re-resolving an `auto` provider that could not be
identified at boot."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

import httpx
import openai

from app.agent.llm_probe import PROBE_TIMEOUT_S, resolve_llm_settings
from app.config import Settings

Probe = Callable[[], Awaitable[bool]]


def _is_outage(exc: BaseException) -> bool:
    if isinstance(exc, (httpx.TransportError, ConnectionError)):
        return True
    if isinstance(exc, (openai.APIConnectionError, openai.InternalServerError)):
        return True
    return False


def is_llm_outage(exc: BaseException) -> bool:
    """True when *exc* (or anything in its cause/context chain) means the LLM
    server could not be reached or failed server-side. Bad model output,
    validation errors and recursion limits are not outages."""
    seen = set()
    current = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if _is_outage(current):
            return True
        current = current.__cause__ or current.__context__
    return False


LLM_BUSY_HOLD_S = 60.0
LLM_BUSY_HOLD_MAX_S = 300.0


def _retry_after_s(error: openai.APIStatusError) -> float | None:
    value = error.response.headers.get("retry-after")
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        return None
    if seconds <= 0:
        return None
    return seconds


def outage_hold_s(exc: BaseException) -> float | None:
    """How long a busy LLM server (503, e.g. a router whose GPU is taken)
    stays marked down before a passing probe may bring it back: its
    Retry-After, capped, else LLM_BUSY_HOLD_S. None for any other failure,
    which keeps the plain passive mark-down. Walks the cause/context chain
    like is_llm_outage."""
    seen = set()
    current = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, openai.APIStatusError) and current.status_code == 503:
            seconds = _retry_after_s(current)
            if seconds is None:
                return LLM_BUSY_HOLD_S
            return min(seconds, LLM_BUSY_HOLD_MAX_S)
        current = current.__cause__ or current.__context__
    return None


def is_fast_path_outage(exc: BaseException) -> bool:
    return isinstance(exc, httpx.TransportError)


def _strip_v1(url: str) -> str:
    url = url.rstrip("/")
    if url.endswith("/v1"):
        return url[: -len("/v1")]
    return url


def _probe_urls(settings: Settings, unresolved: bool) -> list[str]:
    base = settings.llm_url.rstrip("/")
    root = _strip_v1(base)
    if unresolved:
        return [root + "/props", base + "/models"]
    if settings.llm_provider == "llamacpp":
        return [root + "/health"]
    return [base + "/models"]


async def _any_ok(
    client: httpx.AsyncClient,
    urls: list[str],
    headers: dict | None = None,
    any_answer: bool = False,
) -> bool:
    """True when one of *urls* answers. With *any_answer*, any status below
    500 counts (401/403/404 still prove the server is reachable); otherwise
    only 200 does. Connection errors, timeouts and 5xx are always down."""
    for url in urls:
        try:
            response = await client.get(url, timeout=PROBE_TIMEOUT_S, headers=headers)
        except httpx.HTTPError:
            continue
        if response.status_code == 200:
            return True
        if any_answer and response.status_code < 500:
            return True
    return False


def build_llm_probe(settings: Settings, client: httpx.AsyncClient, unresolved: bool = False) -> Probe:
    urls = _probe_urls(settings, unresolved)
    headers = None
    if settings.api_key:
        headers = {"Authorization": f"Bearer {settings.api_key}"}

    async def probe() -> bool:
        return await _any_ok(client, urls, headers=headers, any_answer=True)

    return probe


def build_fast_path_probe(url: str, client: httpx.AsyncClient) -> Probe:
    urls = [url.rstrip("/") + "/health"]

    async def probe() -> bool:
        return await _any_ok(client, urls)

    return probe


def build_lang_mt_probe(url: str, client: httpx.AsyncClient) -> Probe:
    urls = [url.rstrip("/") + "/healthz"]

    async def probe() -> bool:
        return await _any_ok(client, urls)

    return probe


def needs_reresolve(cfg: Settings, run_cfg: Settings) -> bool:
    """True when the boot-time `auto` probe fell back to the OpenAI-compatible
    client: either the server was down, or it really is a plain OpenAI-style
    server. Re-resolving on recovery is harmless in the second case."""
    return cfg.llm_provider == "auto" and not cfg.api_key and run_cfg.llm_provider == "openai"


async def reresolve(cfg: Settings, current: Settings) -> Settings | None:
    """Probe the backend again. Returns the new settings when the provider or
    the context size changed (the agent must be rebuilt), else None."""
    fresh = await resolve_llm_settings(cfg)
    if fresh.llm_provider == current.llm_provider and fresh.num_ctx == current.num_ctx:
        return None
    return fresh
