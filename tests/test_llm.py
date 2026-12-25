from langchain_openai import ChatOpenAI

from app.agent.llm import build_llm
from app.config import Settings


def test_cloud_provider_builds_chat_openai():
    s = Settings(
        _env_file=None,
        llm_provider="anthropic", llm_model="claude-haiku-4-5-20251001",
        api_key="sk-test", seed=7,
    )
    llm = build_llm(s)
    assert isinstance(llm, ChatOpenAI)
    assert llm.model_name == "claude-haiku-4-5-20251001"
    assert llm.seed == 7


def test_openai_compat_provider_uses_base_url():
    s = Settings(
        _env_file=None,
        llm_provider="llamacpp", llm_url="http://192.168.1.4:8080",
        llm_model="qwen3-8b-q6_k", temperature=0.2, seed=42, num_predict=2048,
    )
    llm = build_llm(s)
    assert isinstance(llm, ChatOpenAI)
    assert llm.model_name == "qwen3-8b-q6_k"
    assert str(llm.openai_api_base) == "http://192.168.1.4:8080"
    assert llm.max_tokens == 2048
    assert llm.seed == 42


def test_openai_compat_forwards_sampling_params_via_extra_body():
    s = Settings(
        _env_file=None,
        llm_provider="llamacpp", llm_url="http://192.168.1.4:8080",
        llm_model="qwen3-8b-q6_k", top_p=0.9, min_p=0.03, top_k=20, repeat_penalty=1.15,
        llm_thinking=False,
    )
    llm = build_llm(s)
    assert isinstance(llm, ChatOpenAI)
    assert llm.top_p == 0.9
    assert llm.extra_body == {
        "min_p": 0.03, "top_k": 20, "repeat_penalty": 1.15, "repetition_penalty": 1.15,
        "chat_template_kwargs": {"enable_thinking": False},
    }


def test_llamacpp_thinking_on_by_default():
    s = Settings(_env_file=None, llm_provider="llamacpp", llm_url="http://x:8080")
    llm = build_llm(s)
    assert "chat_template_kwargs" not in llm.extra_body
    assert llm.max_tokens == 4096


def test_llamacpp_thinking_off_sends_enable_thinking_false():
    s = Settings(_env_file=None, llm_provider="llamacpp", llm_url="http://x:8080", llm_thinking=False)
    llm = build_llm(s)
    assert llm.extra_body["chat_template_kwargs"] == {"enable_thinking": False}


def test_llamacpp_thinking_on_sends_nothing_extra():
    s = Settings(_env_file=None, llm_provider="llamacpp", llm_url="http://x:8080", llm_thinking=True)
    llm = build_llm(s)
    assert "chat_template_kwargs" not in llm.extra_body


def test_cloud_provider_never_sends_thinking_kwargs():
    for thinking in (False, True):
        s = Settings(
            _env_file=None, llm_provider="anthropic", llm_model="m", api_key="k",
            llm_thinking=thinking,
        )
        assert build_llm(s).extra_body is None


def test_cloud_provider_omits_llamacpp_only_sampling_params():
    s = Settings(
        _env_file=None,
        llm_provider="anthropic", llm_model="claude-haiku-4-5-20251001", api_key="sk-test",
        top_p=0.9, min_p=0.03, top_k=20, repeat_penalty=1.15,
    )
    llm = build_llm(s)
    assert isinstance(llm, ChatOpenAI)
    assert llm.top_p == 0.9
    assert llm.extra_body is None


def test_openai_compat_provider_defaults_model_name_when_unset():
    s = Settings(
        _env_file=None,
        llm_provider="llamacpp", llm_url="http://192.168.1.4:8080",
        llm_model="",
    )
    llm = build_llm(s)
    assert isinstance(llm, ChatOpenAI)
    assert llm.model_name


def test_openai_compatible_clients_fail_fast_and_retry_once():
    from app.agent.llm import build_llm
    from app.config import Settings

    for provider in ("llamacpp", "openai"):
        llm = build_llm(Settings(_env_file=None, llm_provider=provider, llm_url="http://x/v1"))
        assert llm.request_timeout.connect == 3.0
        assert llm.request_timeout.read == 300.0
        assert llm.max_retries == 1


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
    payload = build_llm(s)._get_request_payload([("user", "hi")])
    for key in ("temperature", "top_p", "min_p", "top_k", "repeat_penalty", "repetition_penalty"):
        assert key not in payload
    assert payload["seed"] == 42


async def test_busy_server_503_is_not_retried_by_the_sdk():
    import httpx
    import openai
    import pytest

    calls = []

    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(503, headers={"retry-after": "1"}, json={"error": {"message": "busy"}})

    s = Settings(_env_file=None, llm_provider="openai", llm_url="http://x/v1", llm_model="m")
    llm = build_llm(s)
    transport = httpx.MockTransport(handler)
    llm.async_client._client._client._transport = transport
    with pytest.raises(openai.InternalServerError):
        await llm.ainvoke("hi")
    assert len(calls) == 1


async def test_other_server_errors_keep_one_retry():
    import httpx
    import openai
    import pytest

    calls = []

    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(500, headers={"retry-after": "0"}, json={"error": {"message": "boom"}})

    s = Settings(_env_file=None, llm_provider="openai", llm_url="http://x/v1", llm_model="m")
    llm = build_llm(s)
    llm.async_client._client._client._transport = httpx.MockTransport(handler)
    with pytest.raises(openai.InternalServerError):
        await llm.ainvoke("hi")
    assert len(calls) == 2
