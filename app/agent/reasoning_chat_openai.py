"""ChatOpenAI subclass that surfaces reasoning_content from the streaming delta.

ChatOpenAI explicitly does not extract this field. ChoiceDelta has
extra="allow" so the value survives model_dump(); we lift it into
additional_kwargs where the rest of the pipeline expects it.
Works with llama.cpp, DeepSeek API, and any OpenAI-compatible provider.

It also logs which model answered whenever that changes: behind an alias or a
router the requested model name is not the one that replied.
"""

from __future__ import annotations

import logging

from langchain_openai import ChatOpenAI

log = logging.getLogger("agent.llm")

_last_response_model: str | None = None


def _note_response_model(name: object) -> None:
    global _last_response_model
    if not isinstance(name, str) or not name or name == _last_response_model:
        return
    _last_response_model = name
    log.info("llm: answered by %s", name)


class ReasoningChatOpenAI(ChatOpenAI):
    def _convert_chunk_to_generation_chunk(self, chunk, default_chunk_class, base_generation_info):
        gen_chunk = super()._convert_chunk_to_generation_chunk(
            chunk, default_chunk_class, base_generation_info
        )
        _note_response_model(chunk.get("model"))
        if gen_chunk is None:
            return gen_chunk
        choices = chunk.get("choices") or chunk.get("chunk", {}).get("choices", [])
        if choices:
            delta = choices[0].get("delta") or {}
            reasoning = delta.get("reasoning_content", "")
            if reasoning:
                gen_chunk.message.additional_kwargs["reasoning_content"] = reasoning
        return gen_chunk
