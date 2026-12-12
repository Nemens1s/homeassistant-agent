"""Plain spoken text for the Assist (voice) channel.

The reply-style line asks the model for plain text, but a small model still
slips in markdown, and TTS reads ``**`` or ``-`` out loud or stumbles on them.
``to_spoken_text`` removes it deterministically at the HTTP edge, before the
reply is translated. Words are kept (code spans verbatim); only the markup
goes, including stray markers a pair-based pass would miss. List items and
table rows become sentences on one line. A reply that is nothing but markup
comes back unchanged rather than empty."""

from __future__ import annotations

import re

_FENCE = re.compile(r"^\s*(```|~~~)")
_HORIZONTAL_RULE = re.compile(r"^\s*([-*_])(\s*\1){2,}\s*$")
_TABLE_SEPARATOR = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+")
_HEADING_CLOSE = re.compile(r"\s+#+\s*$")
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
_STRAY_PAIRS = re.compile(r"\*\*|__|~~|`")
_STRAY_STAR = re.compile(r"(?<!\S)\*+(?=\S)|(?<=\S)\*+(?!\S)")
_CODE_TOKEN = "\x00{}\x00"
_CODE_TOKEN_PATTERN = re.compile(r"\x00(\d+)\x00")
_SPACES = re.compile(r"[ \t]{2,}")
_SENTENCE_END = (".", "!", "?", ":", ";", ",")


def _strip_inline(line: str) -> str:
    """Emphasis and leftover markers go; code spans are set aside first so
    their text (``__init__``) is kept exactly."""
    code_spans = []

    def set_aside(match):
        code_spans.append(match.group(1))
        return _CODE_TOKEN.format(len(code_spans) - 1)

    def put_back(match):
        return code_spans[int(match.group(1))]

    line = _IMAGE.sub(r"\1", line)
    line = _LINK.sub(r"\1", line)
    line = _INLINE_CODE.sub(set_aside, line)
    line = _BOLD.sub(r"\2", line)
    line = _STAR_ITALIC.sub(r"\1", line)
    line = _UNDERSCORE_ITALIC.sub(r"\1", line)
    line = _STRIKE.sub(r"\1", line)
    line = _STRAY_PAIRS.sub("", line)
    line = _STRAY_STAR.sub("", line)
    return _CODE_TOKEN_PATTERN.sub(put_back, line)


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
        line = raw
        if _HEADING.match(line):
            line = _HEADING_CLOSE.sub("", _HEADING.sub("", line))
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
    spoken = _SPACES.sub(" ", " ".join(sentences)).strip()
    if not spoken:
        return text.strip()
    return spoken
