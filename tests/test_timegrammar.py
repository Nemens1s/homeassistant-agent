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
        ("18:00 start the dishwasher", "18:00", None, "start the dishwasher"),
        ("remind me at 18 30 to call mum", "18:30", None, "call mum"),
        ("remind me to look at 1234 at 6pm", "18:00", None, "look at 1234"),
        ("lock the front door at half past ten tonight", "22:30", None, "lock the front door"),
        ("remind me at 6 in the evening to call mum", "18:00", None, "call mum"),
        ("remind me this evening at 6 to call mum", "18:00", None, "call mum"),
        ("remind me in 1 hour 30 minutes to check the oven", None, 90, "check the oven"),
        ("in an hour and a half check the oven", None, 90, "check the oven"),
        ("remind me at 6pm today to call mum", "18:00", None, "call mum"),
        ("remind me about the dentist at 7 p.m.", "19:00", None, "the dentist"),
        ("remind me to stretch at noon", "12:00", None, "stretch"),
        ("start the robot vacuum 18 o'clock", "18:00", None, "start the robot vacuum"),
        ("Remind me at quarter to seven in the evening, to leave.", "18:45", None, "leave"),
    ],
)
def test_parses_time_phrase(text, at, in_minutes, remainder):
    assert parse_deferred_time(text, NOW) == ParsedTime(at=at, in_minutes=in_minutes, remainder=remainder)


@pytest.mark.parametrize(
    "text",
    [
        "turn off the kitchen lights",
        "remind me to call mum tonight",
        "wait a minute",
        "set 6 lights",
        "remind me at half past six to call mum",  # morning or evening?
        "remind me at 6pm",  # nothing to remind about
        "remind me to renew the passport in 2027",
        "remind me to pay rent on 06-10-2026",
        "set the thermostat to 21.50",
        "remind me tomorrow evening at 6pm to call mum",
        "remind me on friday at 6pm to pay",
        "remind me in 2 days at 6pm to pay",
        "in 99999999 hours do x",
        "remind me at 18:00 to call mum at 19:00",
        # review findings on PR #50
        "remind me tomorrow at 6pm or 7pm to pay",
        "remind me tomorrow at 7:30 and at 8:00 to call mum",
        "remind me at 6:30 to cook dinner this evening",
        "remind me in the evening at 6:30 to cook",
        "remind me at 18:00 when the washer is done to empty it",
        "remind me at 18:00 if the door is still open",
        "remind me every morning at 7am to take pills",
        "remind me daily at 7am to take pills",
        "remind me to set the oven timer to 18:00",
        "remind me at 2026 new year party to buy champagne",
        "remind me tomorrow at 18:00 to call mum",  # no clock (now=None below)
    ],
)
def test_no_time_is_none(text):
    now = NOW
    if "tomorrow at 18:00 to call mum" in text:
        now = None
    assert parse_deferred_time(text, now) is None
