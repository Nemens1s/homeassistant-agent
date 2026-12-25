# ADR 0015 — The server can own sampling

- Status: accepted · Recorded: 2026-12-25
- Code: `app/agent/llm.py`, `app/config.py`, `app/agent/llm_probe.py`, `app/agent/reasoning_chat_openai.py`, `app/agent/llm_health.py`, `app/health.py`

## Context
The agent can sit behind a model router: one OpenAI-compatible address that loads models on demand and answers an alias with whichever model is loaded. The agent cannot know which model will answer a request, and each model has its own recommended sampling. Routers typically fill per-model defaults only for keys the request leaves out, so an agent that always sends `temperature` and `top_p` overrides them. Servers also spell the same knob differently: llama.cpp reads `repeat_penalty`, other llama.cpp-style servers read `repetition_penalty`, and each ignores the other's name.

Separately, thinking was off by default because the first hardware was too slow for a reasoning block. That limit is gone.

## Decision
- Per-model sampling belongs to the server or a router in front of it. The agent owns only `seed`, `max_tokens` and the thinking switch.
- `llm_sampling` (`agent` | `server`, default `agent`). `agent` sends today's parameters. `server` sends none of `temperature`, `top_p`, `min_p`, `top_k`, `repeat_penalty`/`repetition_penalty`, on any provider. The thinking switch is still sent on the llamacpp path when thinking is off.
- On the lenient llamacpp path (a server that answers `/props`), a sampling field spelled differently across servers goes out under every known name with the same value. The OpenAI-compatible path stays strict: it never sends a non-OpenAI field.
- `llm_thinking` defaults to on and `num_predict` to 4096, room for a reasoning block plus the answer or a tool call.
- When the server did not report a context size and `num_ctx` is unset, startup logs one warning instead of trimming history to the 8k default in silence.
- The model that answered is logged whenever it changes, from the streamed `model` field. Telemetry already records it as `gen_ai.response.model`.
- A busy server (`503`) holds the LLM down for its `Retry-After`; see ADR 0004.

## Rejected
- Per-model profiles in the agent: they duplicate the router's model list, and the agent cannot pick one before it knows which model answers.
- Sending every field and relying on servers to ignore unknown ones: a strict server rejects them, and the agent's values override each model's own defaults.
- Detecting a specific router product: the behaviour is generic, and the agent should not depend on one setup.

## Consequences
A new knob is first checked against "who owns it": if it is per model, it stays out of the request with `llm_sampling: server`. A knob added to the llamacpp path whose name differs between llama.cpp-style servers is sent under each name.
