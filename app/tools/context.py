"""Dependencies handed to every tool handler. Handlers never import clients
directly — tests pass a fake context."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.config import Settings
from app.ha.websocket import ws_is_ready
from app.i18n.adapter import NoopLanguageAdapter
from app.tools.helpers.person_map import PersonMap


@dataclass
class ToolContext:
    settings: Settings
    rest: Any
    ws: Any = None
    skills_dir: Path | None = None
    audit: Any = None
    notes: Any = None
    lang: Any = field(default_factory=NoopLanguageAdapter)
    action_menu: Any = None
    people: PersonMap | None = None

    def __post_init__(self) -> None:
        if self.skills_dir is None:
            self.skills_dir = Path(self.settings.skills_path)
        if self.people is None:
            self.people = PersonMap(self.rest)


def ws_ready(ctx: "ToolContext") -> bool:
    """Whether the websocket tools can run now (see ws_is_ready)."""
    return ws_is_ready(ctx.ws)
