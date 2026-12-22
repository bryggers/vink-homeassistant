"""Tests for durations the way people say them."""

from datetime import timedelta

import pytest

from custom_components.vink.durations import parse_duration, say_duration


@pytest.mark.parametrize(
    ("spoken", "minutes"),
    [
        # German
        ("zwei Stunden", 120),
        ("2 Stunden", 120),
        ("eine Stunde", 60),
        ("einer halben Stunde", 30),
        ("eine halbe Stunde", 30),
        ("eine Viertelstunde", 15),
        ("anderthalb Stunden", 90),
        ("eineinhalb Stunden", 90),
        ("zweieinhalb Stunden", 150),
        ("1,5 Stunden", 90),
        ("fünfundvierzig Minuten", 45),
        ("einundzwanzig Minuten", 21),
        ("dreißig Minuten", 30),
        ("1 Stunde und 30 Minuten", 90),
        ("einen Tag", 1440),
        ("drei Tage und eine halbe Stunde.", 3 * 1440 + 30),
        ("2h", 120),
        ("1h 30min", 90),
        # English
        ("two hours", 120),
        ("an hour", 60),
        ("half an hour", 30),
        ("a half hour", 30),
        ("one and a half hours", 90),
        ("an hour and a half", 90),
        ("two and a half days", 3600),
        ("forty-five minutes", 45),
        ("forty five minutes", 45),
        ("ninety minutes", 90),
        ("1.5 hours", 90),
        ("2 days, 3 hours", 51 * 60),
        ("1 hour and 15 minutes", 75),
    ],
)
def test_parse(spoken: str, minutes: int) -> None:
    """Test what people say for a duration."""
    assert parse_duration(spoken) == timedelta(minutes=minutes)


@pytest.mark.parametrize(
    "spoken",
    [
        "",
        "bis morgen",
        "zwei",
        "5",
        "Stunden",
        "fünf Äpfel",
        "zwei Stunden lang",
        "one and a half",
        "0 Minuten",
        "!",
    ],
)
def test_nothing_is_guessed(spoken: str) -> None:
    """Test anything that is not understood completely is no duration at all."""
    assert parse_duration(spoken) is None


def test_absurd_duration() -> None:
    """Test a number that is far too big is still a duration, and a very long one."""
    assert parse_duration("99999999999999 Tage") == timedelta.max


@pytest.mark.parametrize(
    ("minutes", "german", "english"),
    [
        (1, "1 Minute", "1 minute"),
        (60, "1 Stunde", "1 hour"),
        (90, "1 Stunde und 30 Minuten", "1 hour and 30 minutes"),
        (1440, "1 Tag", "1 day"),
        (2 * 1440 + 120, "2 Tage und 2 Stunden", "2 days and 2 hours"),
    ],
)
def test_say(minutes: int, german: str, english: str) -> None:
    """Test durations are said the way people do."""
    assert say_duration(timedelta(minutes=minutes), "de") == german
    assert say_duration(timedelta(minutes=minutes), "en") == english
