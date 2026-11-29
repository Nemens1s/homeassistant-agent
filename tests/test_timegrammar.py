from datetime import datetime

import pytest

from app.tools.helpers.timegrammar import ParsedTime, parse_deferred_time

NOW = datetime(2026, 10, 5, 9, 32)


@pytest.mark.parametrize(
    "text, at, in_minutes, remainder",
    [
        ("remind me at 18:00 to call mum", "18:00", None, "call mum"),
        ("in 20 minutes turn off the lights", None, 20, "turn off the lights"),
        ("remind me to call mum at 6pm", "18:00", None, "call mum"),
        ("remind me that the oven is on in 15 min", None, 15, "the oven is on"),
        ("turn off the heating in 2 hours", None, 120, "turn off the heating"),
        ("in an hour close the blinds", None, 60, "close the blinds"),
        ("in half an hour check the laundry", None, 30, "check the laundry"),
        ("in 1 h feed the cat", None, 60, "feed the cat"),
        ("remind me tomorrow at 7:30 to take out the bins", "07:30 06-10-2026", None, "take out the bins"),
        ("remind me at 8am tomorrow to water plants", "08:00 06-10-2026", None, "water plants"),
        ("18.00 start the dishwasher", "18:00", None, "start the dishwasher"),
        ("lock the front door at half past ten", "10:30", None, "lock the front door"),
        ("remind me to stretch at noon", "12:00", None, "stretch"),
        ("start the robot vacuum 6 o'clock", "06:00", None, "start the robot vacuum"),
        ("Remind me at quarter to seven, to leave.", "06:45", None, "leave"),
    ],
)
def test_parses_time_phrase(text, at, in_minutes, remainder):
    assert parse_deferred_time(text, NOW) == ParsedTime(at=at, in_minutes=in_minutes, remainder=remainder)


@pytest.mark.parametrize(
    "text",
    ["turn off the kitchen lights", "remind me to call mum tonight", "wait a minute", "set 6 lights"],
)
def test_no_time_is_none(text):
    assert parse_deferred_time(text, NOW) is None
