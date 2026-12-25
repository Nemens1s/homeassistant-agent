import logging

import pytest
from langchain_core.messages import AIMessageChunk

from app.agent import reasoning_chat_openai
from app.agent.reasoning_chat_openai import ReasoningChatOpenAI


@pytest.fixture(autouse=True)
def _forget_last_model(monkeypatch):
    monkeypatch.setattr(reasoning_chat_openai, "_last_response_model", None)


def _chunk(model, finish_reason=None):
    choice = {"index": 0, "delta": {"content": "hi"}}
    if finish_reason is not None:
        choice = {"index": 0, "delta": {}, "finish_reason": finish_reason}
    return {"id": "c1", "model": model, "choices": [choice]}


def _feed(llm, chunk):
    return llm._convert_chunk_to_generation_chunk(chunk, AIMessageChunk, {})


def _answered_lines(caplog):
    lines = []
    for record in caplog.records:
        if record.getMessage().startswith("llm: answered by"):
            lines.append(record.getMessage())
    return lines


def test_logs_the_answering_model_once_per_change(caplog):
    llm = ReasoningChatOpenAI(model="home-assistant", api_key="none")
    with caplog.at_level(logging.INFO, logger="agent.llm"):
        _feed(llm, _chunk("nemotron"))
        _feed(llm, _chunk("nemotron"))
        _feed(llm, _chunk("nemotron", finish_reason="stop"))
        _feed(llm, _chunk("qwen4"))
    assert _answered_lines(caplog) == ["llm: answered by nemotron", "llm: answered by qwen4"]


def test_chunk_without_a_model_logs_nothing(caplog):
    llm = ReasoningChatOpenAI(model="home-assistant", api_key="none")
    with caplog.at_level(logging.INFO, logger="agent.llm"):
        _feed(llm, {"id": "c1", "choices": [{"index": 0, "delta": {"content": "hi"}}]})
    assert _answered_lines(caplog) == []


def test_final_chunk_keeps_the_model_name_for_telemetry():
    llm = ReasoningChatOpenAI(model="home-assistant", api_key="none")
    generation = _feed(llm, _chunk("nemotron", finish_reason="stop"))
    assert generation.generation_info["model_name"] == "nemotron"
