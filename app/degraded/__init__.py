"""Degraded mode: deterministic replies that need no LLM.

The CommandRouter (router.py) answers slash commands at any time and free
text while the LLM is down. It runs the ordinary tools through the adapter, so
the AI-actions gate, audit log and loop guard apply exactly as for the agent.
Replies are English (ChatTurn may translate free-text ones) and are never
written to the conversation thread.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Reply:
    text: str
    kind: str = "command"
    tool_calls: list[dict] = field(default_factory=list)
    text_en: str | None = None
