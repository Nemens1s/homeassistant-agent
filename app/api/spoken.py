"""Plain spoken text for the Assist (voice) channel.

The reply-style line asks the model for plain text, but a small model still
slips in markdown, and TTS reads ``**`` or ``-`` out loud or stumbles on them.
``to_spoken_text`` removes it deterministically at the HTTP edge, before the
reply is translated. Words are kept; only the markup goes. List items and
table rows become sentences on one line."""

from __future__ import annotations

import re

_FENCE = re.compile(r"^\s*(```|~~~)")
_HORIZONTAL_RULE = re.compile(r"^\s*([-*_])(\s*\1){2,}\s*$")
_TABLE_SEPARATOR = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+")
_BLOCKQUOTE = re.compile(r"^\s*(>\s?)+")
_BULLET = re.compile(r"^\s*[-*+•]\s+")
_NUMBERED = re.compile(r"^\s*\d+[.)]\s+")
_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_INLINE_CODE = re.compile(r"`([^`]*)`")
_BOLD = re.compile(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1")
_STAR_ITALIC = re.compile(r"(?<![\w*])\*(?=\S)(.+?)(?<=\S)\*(?![\w*])")
_UNDERSCORE_ITALIC = re.compile(r"(?<![\w_])_(?=\S)(.+?)(?<=\S)_(?![\w_])")
_STRIKE = re.compile(r"~~(.+?)~~")
_SPACES = re.compile(r"[ \t]{2,}")
_SENTENCE_END = (".", "!", "?", ":", ";", ",")


def _strip_inline(line: str) -> str:
    line = _IMAGE.sub(r"\1", line)
    line = _LINK.sub(r"\1", line)
    line = _INLINE_CODE.sub(r"\1", line)
    line = _BOLD.sub(r"\2", line)
    line = _STAR_ITALIC.sub(r"\1", line)
    line = _UNDERSCORE_ITALIC.sub(r"\1", line)
    line = _STRIKE.sub(r"\1", line)
    return line


def _table_row(line: str) -> str:
    cells = []
    for cell in line.strip().strip("|").split("|"):
        cell = cell.strip()
        if cell:
            cells.append(cell)
    return ", ".join(cells)


def _plain_lines(text: str) -> list[str]:
    lines = []
    for raw in text.splitlines():
        if _FENCE.match(raw) or _HORIZONTAL_RULE.match(raw) or _TABLE_SEPARATOR.match(raw):
            continue
        line = _HEADING.sub("", raw)
        line = _BLOCKQUOTE.sub("", line)
        line = _BULLET.sub("", line)
        line = _NUMBERED.sub("", line)
        if line.count("|") >= 2:
            line = _table_row(line)
        line = _strip_inline(line).strip()
        if line:
            lines.append(line)
    return lines


def to_spoken_text(text: str) -> str:
    """``text`` without markdown, on one line: each former line ends as a
    sentence so TTS pauses between list items."""
    sentences = []
    lines = _plain_lines(text)
    for index, line in enumerate(lines):
        is_last = index == len(lines) - 1
        if not is_last and not line.endswith(_SENTENCE_END):
            line += "."
        sentences.append(line)
    return _SPACES.sub(" ", " ".join(sentences)).strip()
