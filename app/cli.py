"""Capability-testing REPL. Streams tokens; tool calls appear via the
agent.tools audit log lines (INFO). Requires HA_BASE_URL, HA_TOKEN and an
LLM server (see .env)."""

import argparse
import asyncio
import json
import logging
import time
from contextlib import AsyncExitStack
from datetime import datetime
from pathlib import Path
from typing import IO

from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage
from langgraph.errors import GraphRecursionError

from app import startup
from app.agent.checkpointer import open_checkpointer
from app.agent.history import close_stopped_turn
from app.agent.llm_probe import resolve_llm_settings, warn_if_num_ctx_unknown
from app.config import load_settings, warn_if_llm_unset
from app.telemetry import conventions as C
from app.telemetry.setup import get_tracer


def _ts() -> str:
    return datetime.now().strftime("[%Y-%m-%d %H:%M:%S]")


def _content_str(content, max_len: int = 300) -> str:
    if isinstance(content, list):
        parts = []
        for b in content:
            if isinstance(b, dict):
                parts.append(b.get("text", ""))
            else:
                parts.append(str(b))
        content = " ".join(parts)
    content = str(content)
    return content[:max_len] + "…" if len(content) > max_len else content


def _print_history(messages: list) -> None:
    if not messages:
        print("  (no history)")
        return
    for msg in messages:
        role = getattr(msg, "type", "?")
        if isinstance(msg, AIMessage) and msg.tool_calls:
            call_parts = []
            for tc in msg.tool_calls:
                call_parts.append(f"{tc['name']}({tc['args']})")
            calls = ", ".join(call_parts)
            print(f"  [{role}] → tool calls: {calls}")
        elif isinstance(msg, ToolMessage):
            print(f"  [tool/{msg.name}] {_content_str(msg.content)}")
        else:
            print(f"  [{role}] {_content_str(msg.content)}")


def _open_conv_file(base_dir: Path) -> IO[str]:
    base_dir.mkdir(parents=True, exist_ok=True)
    name = datetime.now().strftime("%Y-%m-%dT%H-%M-%S.txt")
    return open(base_dir / name, "w", encoding="utf-8")


def _write(conv_file: IO[str] | None, line: str) -> None:
    if conv_file:
        conv_file.write(f"{_ts()} {line}\n")
        conv_file.flush()


def _chunk_text(raw) -> str:
    if isinstance(raw, str):
        return raw
    if isinstance(raw, list):
        parts = []
        for b in raw:
            if isinstance(b, dict):
                parts.append(b.get("text", ""))
            else:
                parts.append(str(b))
        return "".join(parts)
    return ""


class _TurnPrinter:
    """Streams one agent turn to the terminal (and the transcript): text is
    buffered per model step and printed only for a step without tool calls."""

    def __init__(self, conv_file: IO[str] | None, show_thinking: bool):
        self.conv_file = conv_file
        self.show_thinking = show_thinking
        self.content_buf: list[str] = []
        self.think_buf: list[str] = []
        self.pending_tool_calls: dict[int, dict] = {}
        self.has_tool_calls = False
        self.last_response_meta: dict = {}

    def _visible(self) -> list[str]:
        if self.content_buf:
            return self.content_buf
        if not self.has_tool_calls:
            return self.think_buf
        return []

    def end_step(self, token) -> None:
        visible = self._visible()
        if visible and not self.has_tool_calls:
            print("".join(visible), end="", flush=True)
        if self.think_buf:
            _write(self.conv_file, f"<think> {''.join(self.think_buf)} </think>")
        self.content_buf = []
        self.think_buf = []
        self.has_tool_calls = False
        if self.conv_file and isinstance(token, ToolMessage):
            self._write_tool_result(token)

    def _write_tool_result(self, token: ToolMessage) -> None:
        raw = token.content
        result = raw if isinstance(raw, str) else json.dumps(raw)
        for call in self.pending_tool_calls.values():
            if call.get("id") == token.tool_call_id:
                _write(self.conv_file, f"Tool: {call['name']}({call['args']}) → {result}")
                break

    def _collect_tool_calls(self, token: AIMessageChunk) -> None:
        self.has_tool_calls = True
        if not self.conv_file:
            return
        for chunk in token.tool_call_chunks:
            idx = chunk.get("index") or 0
            if idx not in self.pending_tool_calls:
                self.pending_tool_calls[idx] = {"name": "", "args": "", "id": ""}
            if chunk.get("name"):
                self.pending_tool_calls[idx]["name"] = chunk["name"]
            if chunk.get("id"):
                self.pending_tool_calls[idx]["id"] = chunk["id"]
            self.pending_tool_calls[idx]["args"] += chunk.get("args") or ""

    def add(self, token: AIMessageChunk) -> None:
        if token.response_metadata:
            self.last_response_meta = token.response_metadata
        thinking = token.additional_kwargs.get("reasoning_content", "")
        if thinking:
            self.think_buf.append(thinking)
            if self.show_thinking:
                print(f"\033[2m{thinking}\033[0m", end="", flush=True)
        if token.tool_call_chunks:
            self._collect_tool_calls(token)
        text = _chunk_text(token.content)
        if text:
            self.content_buf.append(text)

    def finish(self) -> str | None:
        """Prints the final answer; returns it (None when nothing showed)."""
        visible = self._visible()
        if not visible or self.has_tool_calls:
            return None
        answer = "".join(visible)
        print(answer, end="", flush=True)
        if self.think_buf and self.content_buf:
            _write(self.conv_file, f"<think> {''.join(self.think_buf)} </think>")
        _write(self.conv_file, f"Agent: {answer}")
        return answer


def _set_span(span, key, value) -> None:
    try:
        span.set_attribute(key, value)
    except Exception:
        pass


async def _stream_turn(agent, config, user_input, printer: _TurnPrinter) -> str | None:
    async for token, _meta in agent.astream(
        {"messages": [{"role": "user", "content": user_input}]},
        config=config,
        stream_mode="messages",
    ):
        if isinstance(token, AIMessageChunk):
            printer.add(token)
        else:
            printer.end_step(token)
    return printer.finish()


async def _run_turn(agent, config, settings, user_input, conv_file) -> None:
    _write(conv_file, f"You: {user_input}")
    print("Agent: ", end="", flush=True)
    t0 = time.monotonic()
    span = get_tracer().start_span(C.SPAN_INVOKE_AGENT)
    _set_span(span, C.GOSLING_CHANNEL, "cli")
    _set_span(span, C.GOSLING_ENDPOINT, "cli")
    _set_span(span, C.GOSLING_INPUT_TEXT, user_input)
    outcome = "ok"
    printer = _TurnPrinter(conv_file, settings.show_thinking)
    try:
        answer = await _stream_turn(agent, config, user_input, printer)
        if answer is not None:
            _set_span(span, C.GOSLING_OUTPUT_TEXT, answer)
    except GraphRecursionError:
        await close_stopped_turn(agent, config["configurable"]["thread_id"])
        outcome = "recursion_limit"
        msg = f"[stopped: hit the {settings.recursion_limit}-step limit without finishing]"
        print(f"\n{msg}", end="")
        _write(conv_file, msg)
    except Exception as exc:
        outcome = "error"
        print(f"\n[error: {exc}]", end="")
        _write(conv_file, f"[error: {exc}]")
    finally:
        _set_span(span, C.GOSLING_OUTCOME, outcome)
        _set_span(span, C.GOSLING_PATH, "agent")
        span.end()
    elapsed = time.monotonic() - t0
    meta = printer.last_response_meta
    prompt_tok = meta.get("prompt_eval_count")
    gen_tok = meta.get("eval_count")
    tok_str = f" | {prompt_tok} prompt + {gen_tok} gen tokens" if prompt_tok is not None else ""
    print(f"\n[{elapsed:.1f}s{tok_str}]\n")


async def _run_command(agent, config, user_input: str) -> None:
    cmd = user_input.lower()
    if cmd == "/history":
        state = await agent.aget_state(config)
        msgs = state.values.get("messages", [])
        print(f"  --- {len(msgs)} message(s) in history ---")
        _print_history(msgs)
        print()
    elif cmd == "/clear":
        await agent.aupdate_state(config, {"messages": []})
        print("  (history cleared)\n")
    else:
        print(f"  Unknown command: {user_input}  (available: /history, /clear)\n")


async def repl(agent, config, settings, conv_file: IO[str] | None) -> None:
    """Read-eval loop until `bye`, Ctrl+C or EOF."""
    while True:
        try:
            user_input = input("You: ").strip()
            if user_input == "bye":
                print("Shutting down")
                break
        except (KeyboardInterrupt, EOFError):
            print("\nBye.")
            break
        if not user_input:
            continue
        if user_input.startswith("/"):
            await _run_command(agent, config, user_input)
            continue
        await _run_turn(agent, config, settings, user_input, conv_file)


async def main(save_conversations: bool = False) -> None:
    logging.basicConfig(level=logging.INFO, format="%(name)s %(message)s")
    settings = load_settings()
    warn_if_llm_unset(settings)
    async with AsyncExitStack() as stack:
        telemetry = startup.start_telemetry(settings, stack, snapshots=False)
        clients = await startup.start_ha_clients(settings, stack, ws_optional=True)
        settings = await resolve_llm_settings(settings)
        warn_if_num_ctx_unknown(settings)
        tools = await startup.build_tools(settings, clients, stack)
        checkpointer = await stack.enter_async_context(open_checkpointer(settings))
        agent = startup.make_agent(settings, tools, checkpointer, telemetry)
        config = {
            "configurable": {"thread_id": "cli"},
            "recursion_limit": settings.recursion_limit,
        }
        conv_file = None
        if save_conversations:
            conv_file = _open_conv_file(Path(".conversations"))
            stack.callback(conv_file.close)
        fast_path_note = "  [fast path ON]" if tools.fast_path is not None else ""
        print(f"\nAgent ready ({settings.llm_model} via {settings.llm_provider}).{fast_path_note} Ctrl+C to quit.\n")
        await repl(agent, config, settings, conv_file)


if __name__ == "__main__":
    _parser = argparse.ArgumentParser(description="HA agent CLI")
    _parser.add_argument(
        "--save-conversations",
        action="store_true",
        help="Write a transcript of this session to .conversations/",
    )
    _args = _parser.parse_args()
    asyncio.run(main(save_conversations=_args.save_conversations))
