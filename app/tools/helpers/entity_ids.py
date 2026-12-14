"""Patterns for spotting entity ids, one per use. Shared helper, registers
nothing.

The three differ on purpose: an exact match for a whole query, a cautious
in-text match for parsing a message, and a generous one for keeping ids out
of spoken replies.
"""

from __future__ import annotations

import re

_ID_CHARS = "[a-z0-9_]"

ENTITY_ID_EXACT = re.compile(rf"^{_ID_CHARS}+\.{_ID_CHARS}+$")
"""A whole string that is an entity_id in HA's own format."""

ENTITY_ID_IN_TEXT = re.compile(rf"\b[a-z_]{{2,}}\.{_ID_CHARS}{{2,}}\b")
"""An entity_id inside lower-cased free text. Conservative on purpose: a
digit-free domain and two characters each side, so "21.5" and "e.g" are
left alone."""

ID_LIKE_IN_TEXT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z0-9_]+")
"""Anything shaped like an id, in any case. Generous on purpose: it guards
spoken replies, where a missed id is worse than a dropped value."""
