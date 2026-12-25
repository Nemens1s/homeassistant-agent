import logging

import httpx

from app.agent.llm_probe import resolve_llm_settings, warn_if_num_ctx_unknown
from app.config import Settings


def _client(routes):
    def handler(request):
        fn = routes.get(request.url.path)
        if fn is None:
            return httpx.Response(404)
        return fn(request)
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://llm")


async def test_detects_llamacpp_and_reads_n_ctx():
    c = _client({"/props": lambda r: httpx.Response(
        200, json={"default_generation_settings": {"n_ctx": 32768}})})
    s = await resolve_llm_settings(Settings(_env_file=None, llm_url="http://llm"), c)
    assert s.llm_provider == "llamacpp"
    assert s.num_ctx == 32768


async def test_api_key_means_cloud_without_probing():
    c = _client({})
    s = await resolve_llm_settings(Settings(_env_file=None, api_key="k"), c)
    assert s.llm_provider == "openai"


async def test_explicit_provider_is_kept():
    c = _client({"/props": lambda r: httpx.Response(200, json={})})
    s = await resolve_llm_settings(Settings(_env_file=None, llm_provider="llamacpp"), c)
    assert s.llm_provider == "llamacpp"


async def test_unreachable_falls_back_to_openai_compat():
    def boom(request):
        raise httpx.ConnectError("down")
    c = httpx.AsyncClient(transport=httpx.MockTransport(boom), base_url="http://llm")
    s = await resolve_llm_settings(Settings(_env_file=None), c)
    assert s.llm_provider == "openai"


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
