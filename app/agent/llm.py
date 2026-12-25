"""LLM factory: every backend (llama.cpp's llama-server or any OpenAI-compatible
cloud provider) goes through ChatOpenAI. Everything downstream sees a
BaseChatModel and stays provider-agnostic.

One builder per provider, dispatched by llm_provider. Unknown providers fall back
to the plain OpenAI-compatible builder (safe for cloud APIs).

With llm_sampling "server" no sampling field is sent on any path: the server,
or a router in front of it, picks them per model (ADR 0015)."""

from __future__ import annotations

import httpx
import logging

from langchain_core.language_models.chat_models import BaseChatModel

from app.agent.reasoning_chat_openai import ReasoningChatOpenAI
from app.config import Settings

log = logging.getLogger("agent.llm")

LLM_HTTP_TIMEOUT = httpx.Timeout(300.0, connect=3.0)
LLM_MAX_RETRIES = 1


async def _no_retry_when_busy(response: httpx.Response) -> None:
    """A 503 is a server that is busy or loading and refuses at once; the SDK
    would sleep its Retry-After (up to a minute) before retrying, in silence.
    x-should-retry is the SDK's own switch: no retry, the turn goes to
    command mode now and the health hold covers the rest (ADR 0004)."""
    if response.status_code == 503:
        response.headers["x-should-retry"] = "false"


def _http_async_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=LLM_HTTP_TIMEOUT, event_hooks={"response": [_no_retry_when_busy]})


def _agent_samples(settings: Settings) -> bool:
    return settings.llm_sampling == "agent"


def _build_llamacpp(settings: Settings) -> BaseChatModel:
    """llama.cpp's llama-server: OpenAI-compatible, but also reads min_p/top_k/
    repeat_penalty from the request body. These are not OpenAI-spec, so we forward
    them via extra_body — a strict cloud API would 400 on them, hence llamacpp-only.
    (top_p IS an OpenAI field and rides in the shared kwargs.) Servers that answer
    /props like llama-server but spell the penalty repetition_penalty get it under
    that name too; both ignore keys they do not know.

    With llm_thinking off, chat_template_kwargs tells the Jinja chat template
    to skip the reasoning block (Qwen3, Gemma 4 read enable_thinking; other
    templates ignore it — `--reasoning-budget 0` on the server is the fallback).
    The thinking switch is the agent's, so it is sent whatever llm_sampling says."""
    extra_body = {}
    if _agent_samples(settings):
        extra_body["min_p"] = settings.min_p
        extra_body["top_k"] = settings.top_k
        extra_body["repeat_penalty"] = settings.repeat_penalty
        extra_body["repetition_penalty"] = settings.repeat_penalty
    if not settings.llm_thinking:
        extra_body["chat_template_kwargs"] = {"enable_thinking": False}
    if not extra_body:
        extra_body = None
    return ReasoningChatOpenAI(**_openai_compat_kwargs(settings), extra_body=extra_body)


def _openai_compat_kwargs(settings: Settings) -> dict:
    """Kwargs shared by every OpenAI-compatible endpoint (cloud or local).
    Only OpenAI-spec params — provider-specific knobs are added by the caller.
    temperature and top_p are left unset (so never sent) with llm_sampling
    "server"; seed and max_tokens are always the agent's."""
    temperature = None
    top_p = None
    if _agent_samples(settings):
        temperature = settings.temperature
        top_p = settings.top_p
    log.info(
        "ChatOpenAI params: model=%s url=%s sampling=%s temperature=%s top_p=%s seed=%s max_tokens=%s thinking=%s",
        settings.llm_model, settings.llm_url, settings.llm_sampling, temperature, top_p,
        settings.seed, settings.num_predict, "on" if settings.llm_thinking else "off",
    )
    return {
        "model": settings.llm_model or "model",
        "temperature": temperature,
        "top_p": top_p,
        "api_key": settings.api_key or "none",
        "base_url": settings.llm_url or None,
        "max_tokens": settings.num_predict or None,
        "seed": settings.seed,
        "streaming": True,
        "timeout": LLM_HTTP_TIMEOUT,
        "max_retries": LLM_MAX_RETRIES,
        "http_async_client": _http_async_client(),
    }


def _build_openai_compat(settings: Settings) -> BaseChatModel:
    """Fallback builder for any OpenAI-compatible endpoint — cloud or local.
    Sends only OpenAI-spec params, so it is safe against strict cloud APIs."""
    return ReasoningChatOpenAI(**_openai_compat_kwargs(settings))


_BUILDERS = {
    "llamacpp": _build_llamacpp,
}


def build_llm(settings: Settings) -> BaseChatModel:
    builder = _BUILDERS.get(settings.llm_provider, _build_openai_compat)
    return builder(settings)
