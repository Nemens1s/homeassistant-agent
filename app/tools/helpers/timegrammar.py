"""English "when" phrases in a deferred request, parsed without a model.

`parse_deferred_time("remind me at 18:00 to call mum", now)` finds the time
phrase, turns it into the `at` / `in_minutes` that schedule_at_time takes,
and returns the rest of the sentence as `remainder`. Pure: `now` (the HA
clock's wall time) is passed in, nothing is read here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.events.clock import normalise_clock_time

# Every surface form normalise_clock_time accepts, as a searchable phrase.
_TIME = (
    r"(?:noon|midday|midnight"
    r"|(?:half|quarter)\s+(?:past|to)\s+\w+"
    r"|\w+\s*o'?clock"
    r"|\d{1,2}(?:[:.]\d{2})?\s*(?:am|pm)"
    r"|\d{1,2}[:.\s]\d{2}h?"
    r"|\d{4}h?)"
)

_REMIND_ME_RE = re.compile(r"^remind\s+me\b\s*", re.IGNORECASE)
_TO_THAT_RE = re.compile(r"^(?:to|that)\b\s*", re.IGNORECASE)
_TOMORROW_RE = re.compile(
    rf"\b(?:tomorrow\s+at\s+(?P<a>{_TIME})|at\s+(?P<b>{_TIME})\s+tomorrow)(?!\w)",
    re.IGNORECASE,
)
_IN_RE = re.compile(
    r"\bin\s+(?P<amount>an|a|half\s+an|\d+)\s+(?P<unit>minutes?|mins?|hours?|h)\b",
    re.IGNORECASE,
)
_AT_RE = re.compile(rf"\bat\s+(?P<a>{_TIME})(?!\w)", re.IGNORECASE)
_LEADING_RE = re.compile(rf"^(?P<a>{_TIME})(?!\w)", re.IGNORECASE)
_TRAILING_RE = re.compile(rf"(?<!\w)(?P<a>{_TIME})$", re.IGNORECASE)


@dataclass(frozen=True)
class ParsedTime:
    at: str | None
    in_minutes: int | None
    remainder: str


def _clean(text: str) -> str:
    text = " ".join(text.split())
    return text.strip(" ,.;:-")


def _cut(text: str, match: re.Match) -> str:
    return text[: match.start()] + " " + text[match.end():]


def _in_minutes(match: re.Match) -> int | None:
    amount = match.group("amount").lower()
    unit = match.group("unit").lower()
    is_hours = unit.startswith("h")
    if amount in ("an", "a"):
        if not is_hours:
            return None  # "in a minute" is a figure of speech, not a schedule
        return 60
    if " " in amount:  # "half an"
        if not is_hours:
            return None
        return 30
    number = int(amount)
    if is_hours:
        number = number * 60
    if number < 1:
        return None
    return number


def _find_time(text: str, now: datetime) -> tuple[str | None, int | None, str] | None:
    match = _TOMORROW_RE.search(text)
    if match:
        clock_time = normalise_clock_time(match.group("a") or match.group("b"))
        if clock_time is not None:
            day = (now + timedelta(days=1)).strftime("%d-%m-%Y")
            return f"{clock_time} {day}", None, _cut(text, match)

    match = _IN_RE.search(text)
    if match:
        minutes = _in_minutes(match)
        if minutes is not None:
            return None, minutes, _cut(text, match)

    patterns = (_AT_RE, _LEADING_RE, _TRAILING_RE)
    for pattern in patterns:
        match = pattern.search(text)
        if match is None:
            continue
        clock_time = normalise_clock_time(match.group("a"))
        if clock_time is not None:
            return clock_time, None, _cut(text, match)
    return None


def parse_deferred_time(text: str, now: datetime) -> ParsedTime | None:
    """The time phrase in `text` as schedule_at_time arguments, or None when
    the text names no time this grammar understands."""
    sentence = _clean(text)
    reminding = _REMIND_ME_RE.match(sentence)
    if reminding:
        sentence = sentence[reminding.end():]

    found = _find_time(sentence, now)
    if found is None:
        return None
    at, in_minutes, rest = found

    rest = _clean(rest)
    if reminding:
        rest = _clean(_TO_THAT_RE.sub("", rest, count=1))
    return ParsedTime(at=at, in_minutes=in_minutes, remainder=rest)
