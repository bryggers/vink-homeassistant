"""Understand durations the way people say them, in German and English."""

from datetime import timedelta
import re

from .texts import is_german

_UNITS: dict[str, timedelta] = {
    **dict.fromkeys(("m", "min", "minute", "minuten", "minutes", "mins"), timedelta(minutes=1)),
    **dict.fromkeys(("h", "std", "stunde", "stunden", "hour", "hours"), timedelta(hours=1)),
    **dict.fromkeys(("d", "tag", "tage", "tagen", "day", "days"), timedelta(days=1)),
    "viertelstunde": timedelta(minutes=15),
    "dreiviertelstunde": timedelta(minutes=45),
}

_GERMAN_ONES = ("ein", "zwei", "drei", "vier", "fünf", "sechs", "sieben", "acht", "neun")
_GERMAN_TEENS = (
    *("zehn", "elf", "zwölf", "dreizehn", "vierzehn"),
    *("fünfzehn", "sechzehn", "siebzehn", "achtzehn", "neunzehn"),
)
_GERMAN_TENS = (
    *("zwanzig", "dreißig", "vierzig", "fünfzig"),
    *("sechzig", "siebzig", "achtzig", "neunzig"),
)
_ENGLISH_ONES = ("one", "two", "three", "four", "five", "six", "seven", "eight", "nine")
_ENGLISH_TEENS = (
    *("ten", "eleven", "twelve", "thirteen", "fourteen"),
    *("fifteen", "sixteen", "seventeen", "eighteen", "nineteen"),
)
_ENGLISH_TENS = (
    *("twenty", "thirty", "forty", "fifty"),
    *("sixty", "seventy", "eighty", "ninety"),
)


def _number_words() -> dict[str, float]:
    """Return all numbers up to 99 as words, and what else people say for one."""
    words: dict[str, float] = {
        **dict.fromkeys(("eins", "eine", "einen", "einer", "einem"), 1.0),
        **dict.fromkeys(("a", "an"), 1.0),
        **dict.fromkeys(("halbe", "halben", "halber", "half"), 0.5),
        **dict.fromkeys(("anderthalb", "eineinhalb"), 1.5),
    }
    for ones, teens, tens in (
        (_GERMAN_ONES, _GERMAN_TEENS, _GERMAN_TENS),
        (_ENGLISH_ONES, _ENGLISH_TEENS, _ENGLISH_TENS),
    ):
        words |= {word: float(number) for number, word in enumerate(ones, 1)}
        words |= {word: float(number) for number, word in enumerate(teens, 10)}
        words |= {
            word: float(number) for number, word in zip(range(20, 100, 10), tens, strict=True)
        }
    for number, one in enumerate(_GERMAN_ONES, 1):
        words[f"{one}einhalb"] = number + 0.5
        for ten, word in zip(range(20, 100, 10), _GERMAN_TENS, strict=True):
            words[f"{one}und{word}"] = float(ten + number)
    for number, one in enumerate(_ENGLISH_ONES, 1):
        for ten, word in zip(range(20, 100, 10), _ENGLISH_TENS, strict=True):
            words[f"{word}{one}"] = float(ten + number)
    return words


_NUMBERS = _number_words()

# "forty-five", "one and a half hours", "half an hour", "eine halbe Stunde"
_JOINED_TENS = re.compile(rf"\b({'|'.join(_ENGLISH_TENS)})[ -]({'|'.join(_ENGLISH_ONES)})\b")
_AND_A_HALF = re.compile(r"\b(\S+) and a half (\w+)|\b(\S+) (\w+) and a half\b")
_ONE_BEFORE_HALF = re.compile(r"\b(?:eine[rn]?|an?) (?=hal[bf])|(?<=\bhalf) an?\b")
_PART = re.compile(r"(\d+(?:\.\d+)?|[^\W\d]+)\s*([^\W\d]+)")


def parse_duration(spoken: str) -> timedelta | None:
    """Return a duration like 'two hours' or '1 Stunde und 30 Minuten', or None.

    Everything has to be understood. Half a duration would be a wrong one.
    """
    text = re.sub(r"(?<=\d),(?=\d)", ".", spoken.casefold().strip(" .!?"))
    text = text.replace("ß", "ss").replace("dreissig", "dreißig")
    text = _JOINED_TENS.sub(r"\1\2", text)
    text = _AND_A_HALF.sub(
        lambda match: f"{match[1] or match[3]} {match[2] or match[4]} 0.5 {match[2] or match[4]}",
        text,
    )
    text = _ONE_BEFORE_HALF.sub("", text)
    text = re.sub(r"\b(?:und|and)\b|,", " ", text)

    total = timedelta()
    rest = text.strip()
    while rest:
        if (match := _PART.match(rest)) is None:
            return None
        amount, unit = match.groups()
        number = _NUMBERS.get(amount)
        if number is None:
            try:
                number = float(amount)
            except ValueError:
                return None
        if unit not in _UNITS:
            return None
        try:
            total += number * _UNITS[unit]
        except OverflowError:
            return timedelta.max
        rest = rest[match.end() :].strip()
    return total or None


def say_duration(duration: timedelta, language: str) -> str:
    """Return a duration as people say it, like '1 hour and 30 minutes'."""
    german = is_german(language)
    names = (
        (("Tag", "Tage"), ("Stunde", "Stunden"), ("Minute", "Minuten"))
        if german
        else (("day", "days"), ("hour", "hours"), ("minute", "minutes"))
    )
    minutes = round(duration.total_seconds() / 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    parts = [
        f"{number} {singular if number == 1 else plural}"
        for number, (singular, plural) in zip((days, hours, minutes), names, strict=True)
        if number
    ]
    return (" und " if german else " and ").join(parts)
