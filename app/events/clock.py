"""The HA clock entity is the only source of "now" for time notes.

sensor.europe_tallinn (World Clock integration) reports local wall time as
"HH:MM DD-MM-YYYY" and updates every minute. Time notes are stored and
compared in that same wall time, so the add-on container's timezone never
matters. During the DST fall-back hour a wall time occurs twice; a note fires
on the first one.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

CLOCK_FORMAT = "%H:%M %d-%m-%Y"
KEY_FORMAT = "%Y-%m-%d %H:%M"  # stored in the DB: string order == time order
_BARE_TIME_FORMAT = "%H:%M"

_HOUR_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
}
_DIGITS_RE = re.compile(r"(\d{1,2})[:.\s](\d{2})\s*h?")  # 18:00, 18.00, 18 00, 18:00h
_FOUR_DIGITS_RE = re.compile(r"(\d{2})(\d{2})\s*h?")  # 1800
_AM_PM_RE = re.compile(r"(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm)")  # 6pm, 6 pm, 6:30pm
_OCLOCK_RE = re.compile(r"(\w+)\s*o'?clock")  # 6 o'clock, six oclock
_PAST_TO_RE = re.compile(r"(half|quarter)\s+(past|to)\s+(\w+)")  # half past six
_DATE_SUFFIX_RE = re.compile(r"^(.*?)\s+(\d{2}-\d{2}-\d{4})$")


class FireTimeError(ValueError):
    """A time note's requested time cannot be scheduled. `code` is the
    ToolResult error code the tool returns."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def parse_clock(state: str | None) -> datetime | None:
    if not state:
        return None
    try:
        return datetime.strptime(state.strip(), CLOCK_FORMAT)
    except ValueError:
        return None


def to_key(moment: datetime) -> str:
    return moment.strftime(KEY_FORMAT)


def from_key(key: str) -> datetime:
    return datetime.strptime(key, KEY_FORMAT)


def format_clock(moment: datetime) -> str:
    return moment.strftime(CLOCK_FORMAT)


async def current_local_time(ctx) -> datetime | None:
    """Point-read the clock entity. None when time notes are off or the clock
    cannot be read; the caller turns that into a clock_unavailable envelope."""
    entity_id = ctx.settings.clock_entity
    if not entity_id:
        return None
    try:
        state = await ctx.rest.get_state(entity_id)
    except Exception:
        return None
    return parse_clock(state.get("state"))


def resolve_fire_at(now: datetime, at: str | None, in_minutes: int | None) -> datetime:
    """When a time note fires. `at` is "HH:MM" (the next time that clock time
    comes round — tomorrow if it is now or already past) or "HH:MM DD-MM-YYYY";
    `in_minutes` counts from now. Exactly one must be given."""
    if (at is None) == (in_minutes is None):
        raise FireTimeError("invalid_params", "Give exactly one of 'at' or 'in_minutes'.")

    if in_minutes is not None:
        if in_minutes < 1:
            raise FireTimeError("invalid_params", "'in_minutes' must be at least 1.")
        return now + timedelta(minutes=in_minutes)

    text = at.strip()
    full = parse_clock(text)
    if full is not None:
        if full <= now:
            raise FireTimeError(
                "in_past", f"{text} has already passed (it is now {format_clock(now)})."
            )
        return full

    try:
        clock_time = datetime.strptime(text, _BARE_TIME_FORMAT).time()
    except ValueError:
        raise FireTimeError(
            "invalid_params", "'at' must look like 'HH:MM' or 'HH:MM DD-MM-YYYY'."
        ) from None
    candidate = datetime.combine(now.date(), clock_time)
    if candidate <= now:
        candidate = candidate + timedelta(days=1)
    return candidate


def _hour_value(word: str) -> int | None:
    if word.isdigit():
        return int(word)
    return _HOUR_WORDS.get(word)


def _hh_mm(hour: int, minute: int) -> str | None:
    if hour < 0 or hour > 23 or minute < 0 or minute > 59:
        return None
    return f"{hour:02d}:{minute:02d}"


def normalise_clock_time(text: str | None) -> str | None:
    """A spoken or loosely typed clock time as "HH:MM", or None when it is not
    one. Accepts 18:00, 18.00, 18 00, 1800, 18:00h, 6pm, 6 pm, 6:30pm,
    6 o'clock, noon, midnight, half past six, quarter to seven. A bare "6" is
    rejected on purpose: it is ambiguous between morning and evening."""
    if not text:
        return None
    phrase = " ".join(text.strip().lower().split())
    if phrase == "noon" or phrase == "midday":
        return "12:00"
    if phrase == "midnight":
        return "00:00"

    match = _DIGITS_RE.fullmatch(phrase)
    if match:
        return _hh_mm(int(match.group(1)), int(match.group(2)))

    match = _FOUR_DIGITS_RE.fullmatch(phrase)
    if match:
        return _hh_mm(int(match.group(1)), int(match.group(2)))

    match = _AM_PM_RE.fullmatch(phrase)
    if match:
        hour = int(match.group(1))
        minute = int(match.group(2) or 0)
        if hour < 1 or hour > 12:
            return None
        if match.group(3) == "am":
            hour = hour % 12
        else:
            hour = hour % 12 + 12
        return _hh_mm(hour, minute)

    match = _OCLOCK_RE.fullmatch(phrase)
    if match:
        hour = _hour_value(match.group(1))
        if hour is None:
            return None
        return _hh_mm(hour, 0)

    match = _PAST_TO_RE.fullmatch(phrase)
    if match:
        hour = _hour_value(match.group(3))
        if hour is None:
            return None
        if match.group(1) == "half":
            if match.group(2) == "to":
                return None  # "half to" is not English clock speech
            return _hh_mm(hour, 30)
        if match.group(2) == "past":
            return _hh_mm(hour, 15)
        return _hh_mm((hour - 1) % 24, 45)

    return None


def normalise_at(text: str | None) -> str | None:
    """normalise_clock_time for a schedule `at` value, keeping an optional
    " DD-MM-YYYY" suffix. Anything that does not normalise is returned
    unchanged, so resolve_fire_at still reports it with its usual error."""
    if text is None:
        return None
    stripped = text.strip()
    time_part = stripped
    date_part = None
    match = _DATE_SUFFIX_RE.match(stripped)
    if match:
        time_part = match.group(1)
        date_part = match.group(2)
    clock_time = normalise_clock_time(time_part)
    if clock_time is None:
        return text
    if date_part is None:
        return clock_time
    return f"{clock_time} {date_part}"
