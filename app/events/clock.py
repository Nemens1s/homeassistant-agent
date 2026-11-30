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

# Clock times as people and small models write them. 24-hour is the house
# style; a 12-hour time is accepted only when it says which half of the day
# it means (6pm, 6 in the evening, half past six tonight).
_HOUR_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
}
_HOUR = r"(?:\d{1,2}|" + "|".join(_HOUR_WORDS) + r")"
DAY_PART_PATTERN = _DAY_PART = r"(?:in\s+the\s+(?:morning|afternoon|evening)|at\s+night|tonight)"
_AM_PM = r"(?:[ap]\.?\s?m\b\.?)"

# One clock time inside a sentence: every form normalise_clock_time accepts
# except the bare-digit ones ("1800", "18 00"), which also read as years and
# room numbers — timegrammar allows "18 00" only right after "at".
CLOCK_TIME_PATTERN = (
    r"(?:noon|midday|midnight"
    rf"|(?:(?:half|quarter)\s+(?:past|to)\s+{_HOUR}"
    rf"|{_HOUR}\s*o['’]?clock"
    rf"|\d{{1,2}}(?:[:.]\d{{2}})?\s*{_AM_PM}"
    r"|\d{1,2}[:.]\d{2}(?:\s*h\b)?"
    rf"|{_HOUR})(?:\s+{_DAY_PART})?)"
)

_DIGITS_RE = re.compile(r"(\d{1,2})[:.\s](\d{2})(?:\s*h)?", re.ASCII)  # 18:00, 18.00, 18 00, 18:00h
_FOUR_DIGITS_RE = re.compile(r"(\d{2})(\d{2})(?:\s*h)?", re.ASCII)  # 1800
_AM_PM_RE = re.compile(r"(\d{1,2})(?:[:.](\d{2}))?\s*([ap])m", re.ASCII)  # 6pm, 6:30 pm
_OCLOCK_RE = re.compile(rf"({_HOUR})\s*o'?clock", re.ASCII)  # 6 o'clock, six oclock
_PAST_TO_RE = re.compile(rf"(half|quarter)\s+(past|to)\s+({_HOUR})", re.ASCII)
_BARE_HOUR_RE = re.compile(_HOUR, re.ASCII)  # only with a day part: "6 in the evening"
_DAY_PART_RE = re.compile(rf"^(.*?)\s+({_DAY_PART})$", re.ASCII)
_AM_PM_DOTS_RE = re.compile(r"\b([ap])\.?\s?m\b\.?", re.ASCII)
_DATE_SUFFIX_RE = re.compile(r"^(.*?)\s+(\d{2}-\d{2}-\d{4})$", re.ASCII)

# Far enough for any reminder; stops a huge in_minutes overflowing datetime.
MAX_IN_MINUTES = 366 * 24 * 60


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
    """When a time note fires. `at` is "HH:MM" or any form
    normalise_clock_time accepts (the next time that clock time
    comes round — tomorrow if it is now or already past) or "HH:MM DD-MM-YYYY";
    `in_minutes` counts from now. Exactly one must be given."""
    if (at is None) == (in_minutes is None):
        raise FireTimeError("invalid_params", "Give exactly one of 'at' or 'in_minutes'.")

    if in_minutes is not None:
        if in_minutes < 1:
            raise FireTimeError("invalid_params", "'in_minutes' must be at least 1.")
        if in_minutes > MAX_IN_MINUTES:
            raise FireTimeError("invalid_params", "'in_minutes' must be at most a year.")
        return now + timedelta(minutes=in_minutes)

    text = normalise_at(at).strip()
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


def _hour_value(word: str) -> int:
    if word in _HOUR_WORDS:
        return _HOUR_WORDS[word]
    return int(word)  # _HOUR only matches ASCII digits otherwise


def _hh_mm(hour: int, minute: int) -> str | None:
    if hour < 0 or hour > 23 or minute < 0 or minute > 59:
        return None
    return f"{hour:02d}:{minute:02d}"


def _with_day_part(hour: int, day_part: str) -> int | None:
    """A 12-hour clock hour moved into the half of the day `day_part` names,
    or None when the pair is ambiguous ("12 in the evening")."""
    if hour < 1 or hour > 12:
        return None
    if "morning" in day_part:
        if hour == 12:
            return None
        return hour
    if "afternoon" in day_part:
        if hour == 12:
            return 12
        return hour + 12
    if "evening" in day_part or day_part == "tonight":
        if hour == 12:
            return None
        return hour + 12
    # at night: 11 at night is 23:00, 2 at night is 02:00
    if hour == 12:
        return 0
    if hour <= 4:
        return hour
    return hour + 12


def _spoken_time(phrase: str) -> tuple[int, int, bool] | None:
    """(hour, minutes, is_24_hour) for one clock phrase without a day part.
    `minutes` may be -15 ("quarter to seven" is 7, -15)."""
    match = _DIGITS_RE.fullmatch(phrase) or _FOUR_DIGITS_RE.fullmatch(phrase)
    if match:
        return int(match.group(1)), int(match.group(2)), True
    match = _OCLOCK_RE.fullmatch(phrase)
    if match:
        return _hour_value(match.group(1)), 0, False
    match = _PAST_TO_RE.fullmatch(phrase)
    if match:
        hour = _hour_value(match.group(3))
        if match.group(1) == "half":
            if match.group(2) == "to":
                return None  # "half to" is not English clock speech
            return hour, 30, False
        if match.group(2) == "past":
            return hour, 15, False
        return hour, -15, False
    match = _BARE_HOUR_RE.fullmatch(phrase)
    if match:
        return _hour_value(phrase), 0, False
    return None


def normalise_clock_time(text: str | None) -> str | None:
    """A loosely written clock time as 24-hour "HH:MM", or None when it is not
    one. Accepts 18:00, 18.00, 18 00, 1800, 18:00h, 6pm, 6 p.m., 6:30pm,
    noon, midnight, and spoken forms with a day part: 6 in the evening,
    half past six tonight, quarter to seven in the morning, 11 at night.
    A 12-hour time that does not say which half of the day ("6",
    "half past six", "6 o'clock") is rejected, never guessed."""
    if not text:
        return None
    phrase = text.strip().lower().replace("’", "'")
    phrase = " ".join(phrase.split()).rstrip(",!?;")
    phrase = _AM_PM_DOTS_RE.sub(r"\1m", phrase).rstrip(".")
    if phrase in ("noon", "midday"):
        return "12:00"
    if phrase == "midnight":
        return "00:00"

    match = _AM_PM_RE.fullmatch(phrase)
    if match:
        hour = int(match.group(1))
        minute = int(match.group(2) or 0)
        if hour < 1 or hour > 12:
            return None
        hour = hour % 12
        if match.group(3) == "p":
            hour = hour + 12
        return _hh_mm(hour, minute)

    day_part = None
    match = _DAY_PART_RE.match(phrase)
    if match:
        phrase = match.group(1)
        day_part = match.group(2)
    spoken = _spoken_time(phrase)
    if spoken is None:
        return None
    hour, minute, is_24_hour = spoken

    if day_part is not None:
        if is_24_hour and (hour > 12 or hour == 0):
            # "18:00 in the evening" already says it; it must agree.
            twelve_hour = hour - 12
            if hour == 0:
                twelve_hour = 12
            if _with_day_part(twelve_hour, day_part) != hour:
                return None
        else:
            hour = _with_day_part(hour, day_part)
            if hour is None:
                return None
    elif not is_24_hour and 1 <= hour <= 12:
        return None  # morning or evening? the model must say
    if minute < 0 or minute > 59:
        if hour > 23:
            return None
        total = (hour * 60 + minute) % (24 * 60)
        return _hh_mm(total // 60, total % 60)
    return _hh_mm(hour, minute)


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
