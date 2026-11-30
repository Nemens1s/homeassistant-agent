"""English "when" phrases in a deferred request, parsed without a model.

`parse_deferred_time("remind me at 18:00 to call mum", now)` finds the time
phrase, turns it into the `at` / `in_minutes` that schedule_at_time takes,
and returns the rest of the sentence as `remainder`. Pure: `now` (the HA
clock's wall time) is passed in, nothing is read here.

A wrong parse becomes a wrong reminder, so the grammar refuses rather than
guesses: two time phrases, a day it does not understand (friday, next week,
in 2 days), or nothing left to remind about all return None.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.events.clock import (
    CLOCK_TIME_PATTERN,
    DAY_PART_PATTERN,
    MAX_IN_MINUTES,
    normalise_clock_time,
)

# Right after "at", "18 30" (spoken digits) is a time; anywhere else it is as
# likely two numbers. Tried first, or the bare hour "18" would win. A bare
# "1800" is never read: "at 2026" is as likely a year.
_AT_TIME = (
    rf"(?:\d{{1,2}}\s\d{{2}}(?!\d)(?:\s+{DAY_PART_PATTERN})?|{CLOCK_TIME_PATTERN})"
)
_END = r"(?![\w:.])"
# "tonight at 6", "this evening at 6" lend their half of the day to the time.
_PART_BEFORE = r"(?:(?P<part>tonight|this\s+(?:morning|afternoon|evening))\s+)?"

_FLAGS = re.IGNORECASE | re.ASCII
_REMIND_ME_RE = re.compile(r"^(?:please\s+)?remind\s+me\b\s*", _FLAGS)
_CONNECTOR_RE = re.compile(r"^(?:to|that|about)\b\s*", _FLAGS)
_TOMORROW_RE = re.compile(
    rf"\btomorrow\s+(?:at\s+)?(?P<a>{_AT_TIME}){_END}"
    rf"|\bat\s+(?P<b>{_AT_TIME})\s+tomorrow\b",
    _FLAGS,
)
_AT_RE = re.compile(
    rf"(?:\btoday\s+)?{_PART_BEFORE}\bat\s+(?P<a>{_AT_TIME}){_END}(?:\s+today\b)?", _FLAGS)
_IN_RE = re.compile(
    r"\bin\s+(?:"
    r"(?P<hours>\d+|an|a|one)\s+(?:hours?|hrs?|h)"
    r"(?:\s+(?:and\s+)?(?:(?P<extra>\d+)\s+(?:minutes?|mins?)|(?P<half>a\s+half)))?"
    r"|(?P<half_hour>half\s+an\s+hour)"
    r"|(?P<minutes>\d+)\s+(?:minutes?|mins?)"
    r")\b",
    _FLAGS,
)
# Without "at", "21.50" is as likely a setpoint as a time.
_DECIMAL_RE = re.compile(r"\d\.\d")
_LEADING_RE = re.compile(rf"^{_PART_BEFORE}(?P<a>{CLOCK_TIME_PATTERN}){_END}", _FLAGS)
_TRAILING_RE = re.compile(rf"(?<![\w:.]){_PART_BEFORE}(?P<a>{CLOCK_TIME_PATTERN})$", _FLAGS)

# Left in the remainder these mean something the grammar did not schedule
# for: another day, a part of the day not next to the time, a repeat, or a
# condition (that is schedule_on_state_change, or the model's call).
_UNHANDLED_RE = re.compile(
    r"\b(tomorrow|tonight|today|monday|tuesday|wednesday|thursday|friday|saturday|"
    r"sunday|weekend|week|month|year|days?|next|later|"
    r"morning|afternoon|evening|night|"
    r"every|each|daily|weekly|hourly|always|"
    r"if|when|whenever|unless|once|until|while|as soon as)\b"
    r"|\bon the\b|\b\d{1,2}[-./]\d{1,2}\b|\bin \d",
    _FLAGS,
)
_ANY_TIME_RE = re.compile(rf"(?<![\w:.])(?P<a>{CLOCK_TIME_PATTERN}){_END}", _FLAGS)
# A time right after these is what is being set, not when: "set the oven to 18:00".
_OBJECT_WORD_RE = re.compile(r"\b(to|until|till|from|by|for)\s*$", _FLAGS)


def _names_a_time(text: str) -> bool:
    for match in _ANY_TIME_RE.finditer(text):
        if normalise_clock_time(match.group("a")) is not None:
            return True
    return False


@dataclass(frozen=True)
class ParsedTime:
    at: str | None
    in_minutes: int | None
    remainder: str


def _clean(text: str) -> str:
    text = " ".join(text.split())
    return text.strip(" ,.;:-!")


def _cut(text: str, match: re.Match) -> str:
    return text[: match.start()] + " " + text[match.end():]


def _clock_time(match: re.Match, group: str) -> str | None:
    phrase = match.group(group)
    part = match.groupdict().get("part")
    if part:
        part = " ".join(part.lower().split()).replace("this ", "in the ")
        clock_time = normalise_clock_time(f"{phrase} {part}")
        if clock_time is not None:
            return clock_time
    return normalise_clock_time(phrase)


def _in_minutes(match: re.Match) -> int | None:
    if match.group("half_hour"):
        return 30
    if match.group("minutes"):
        total = int(match.group("minutes"))
    else:
        hours = match.group("hours").lower()
        if hours in ("an", "a", "one"):
            total = 60
        else:
            total = int(hours) * 60
        if match.group("extra"):
            total = total + int(match.group("extra"))
        if match.group("half"):
            total = total + 30
    if total < 1 or total > MAX_IN_MINUTES:
        return None
    return total


def _relative_and_clock(text: str) -> list[tuple[str | None, int | None, re.Match]]:
    """Every "in N minutes" and "at <time>" phrase that parses."""
    found = []
    for match in _IN_RE.finditer(text):
        minutes = _in_minutes(match)
        if minutes is not None:
            found.append((None, minutes, match))
    for match in _AT_RE.finditer(text):
        clock_time = _clock_time(match, "a")
        if clock_time is not None:
            found.append((clock_time, None, match))
    return found


def _find_time(text: str, now: datetime | None,
               reminding: bool) -> tuple[str | None, int | None, str] | None:
    tomorrow = []
    for match in _TOMORROW_RE.finditer(text):
        clock_time = normalise_clock_time(match.group("a") or match.group("b"))
        if clock_time is not None:
            tomorrow.append((clock_time, match))
    if len(tomorrow) > 1:
        return None
    if len(tomorrow) == 1:
        if now is None:
            return None
        clock_time, match = tomorrow[0]
        rest = _cut(text, match)
        day = (now + timedelta(days=1)).strftime("%d-%m-%Y")
        return f"{clock_time} {day}", None, rest

    found = _relative_and_clock(text)
    if len(found) > 1:
        return None  # two times: which one did they mean?
    if len(found) == 1:
        at, in_minutes, match = found[0]
        return at, in_minutes, _cut(text, match)

    if reminding:
        # "remind me to set the timer to 18:00": a time without "at" in a
        # reminder is too often its subject. The model decides.
        return None
    for pattern in (_LEADING_RE, _TRAILING_RE):
        match = pattern.search(text)
        if match is None or _DECIMAL_RE.search(match.group("a")):
            continue
        if _OBJECT_WORD_RE.search(text[: match.start()]):
            continue
        clock_time = _clock_time(match, "a")
        if clock_time is not None:
            return clock_time, None, _cut(text, match)
    return None


def parse_deferred_time(text: str, now: datetime | None) -> ParsedTime | None:
    """The time phrase in `text` as schedule_at_time arguments, or None when
    the text names no time this grammar understands, or more than one.
    `now` is only needed for "tomorrow"; None refuses those."""
    sentence = _clean(text.replace("’", "'"))
    reminding = _REMIND_ME_RE.match(sentence)
    if reminding:
        sentence = sentence[reminding.end():]

    found = _find_time(sentence, now, bool(reminding))
    if found is None:
        return None
    at, in_minutes, rest = found

    rest = _clean(rest)
    if reminding:
        rest = _clean(_CONNECTOR_RE.sub("", rest, count=1))
    if not rest or _UNHANDLED_RE.search(rest):
        return None
    if _relative_and_clock(rest) or _names_a_time(rest):
        return None  # a second time: "tomorrow at 6pm or 7pm"
        return None
    return ParsedTime(at=at, in_minutes=in_minutes, remainder=rest)
