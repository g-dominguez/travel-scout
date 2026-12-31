"""What both kinds of Brief chat share: the asks for missing values, the
Brief card's rows, and reading the Planner's own words into values."""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Ask:
    """One required value code found missing. `about` names the Booking Group,
    cabin or words it is for; `vague_words` quotes what the Planner said
    instead."""

    field: str
    about: str = ""
    vague_words: str = ""


@dataclass(frozen=True)
class CardRow:
    label: str
    value: str


NUMBER_WORDS = re.compile(
    r"\b(one|two|three|four|five|six|seven|eight|nine|ten|twenty|thirty|forty|"
    r"fifty|sixty|seventy|eighty|ninety|hundred|thousand)\b"
)


def normal(text: str) -> str:
    text = text.replace("\u2019", "'").replace("\u201c", '"').replace("\u201d", '"')
    return " ".join(text.lower().split())


def stated(entry: dict, message: str, numeric: set[str] | frozenset[str]) -> bool:
    """Whether the Planner's message holds the entry's quote, and, for a field
    in `numeric`, whether the quote has a number or date in it. Guards
    against guesses."""
    quote = normal(str(entry.get("quote") or ""))
    if not quote or quote not in normal(message):
        return False
    if entry.get("field") in numeric:
        return bool(re.search(r"\d", quote) or NUMBER_WORDS.search(quote))
    return True


def airport(value) -> str:
    """An IATA airport code, upper case. Raises ValueError if it isn't one."""
    code = str(value).strip().upper()
    if not re.fullmatch(r"[A-Z]{3}", code):
        raise ValueError(code)
    return code


def whole(value) -> int:
    """A whole number. Raises ValueError for a fraction."""
    number = int(value)
    if number != float(value):
        raise ValueError(value)
    return number
