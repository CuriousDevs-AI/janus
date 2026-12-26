"""Phone numbers and emails in a model's answer, checked against what it was given.

A model copies a figure token by token and can lose a digit ("+91 98777 7384" for +919877777384).
One that is in nothing the model read is a slip or an invention: it is put right when it is a slip
of exactly one figure the model did read, and otherwise left out. Amounts, dates and ids are not
looked at.
"""

import re
from collections.abc import Callable

# Digits as people write a phone; a slip may have lost or gained some, so any length near ten.
_NUMBER = re.compile(r"(?<![\w/#₹.,-])\+?\d(?:[ \u00a0-]?\d){7,13}(?![\w/%]|[.,-]\d|:\d)")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# Hyphens a model writes that no phone or address holds.
_HYPHENS = str.maketrans({"\u2010": "-", "\u2011": "-"})
# At most this many characters lost, added or changed is a slip.
SLIP = 2


def _local(number: str) -> str:
    """The ten digits of an Indian mobile, or what is there of it."""
    digits = re.sub(r"\D", "", number)
    if number.startswith("+91"):
        return digits[2:]
    if len(digits) > 10 and digits.startswith("91"):
        return digits[2:]
    return digits[1:] if len(digits) == 11 and digits.startswith("0") else digits


def _apart(a: str, b: str) -> int:
    """How many characters are lost, added or changed between two texts."""
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, start=1):
        last, row[0] = row[0], i
        for j, y in enumerate(b, start=1):
            last, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, last + (x != y))
    return row[-1]


def _checker(known: dict[str, str], key: Callable[[str], str], left_out: str) -> Callable[..., str]:
    def check(found: re.Match[str]) -> str:
        written = found.group()
        said = key(written)
        if said in known:
            return written
        near = [k for k in known if abs(len(k) - len(said)) <= SLIP and _apart(k, said) <= SLIP]
        return known[near[0]] if len(near) == 1 else left_out

    return check


def checked(answer: str, given: str) -> str:
    """The answer with every phone number and email as the model was given it (`given`: all it
    read, the question included), and without one it was not."""
    answer = answer.translate(_HYPHENS)
    # A line break in JSON is "\\n", which would run into the number after it.
    given = re.sub(r"\\[nrt]", " ", given.translate(_HYPHENS))
    emails = {e.casefold(): e for e in _EMAIL.findall(given)}
    answer = _EMAIL.sub(
        _checker(emails, str.casefold, "(email left out: it is not in the record)"), answer
    )
    # Every number read is known, an order's or an id's too, but only a mobile is put for another.
    # Two side by side may be read as one: a whole number is also looked for by its digits alone.
    read = {_local(n) for n in _NUMBER.findall(given)}
    digits = re.sub(r"[ \u00a0()-]", "", given)
    mobiles = {
        _local(n): n for n in _NUMBER.findall(given) if re.fullmatch(r"[6-9]\d{9}", _local(n))
    }
    fix = _checker(mobiles, _local, "(number left out: it is not in the record)")

    def number(found: re.Match[str]) -> str:
        said = _local(found.group())
        # Shorter or longer than a mobile and near none: some other figure, not to be judged here.
        near = len(said) == 10 or any(_apart(m, said) <= SLIP for m in mobiles)
        if (
            said in read
            or (len(said) >= 10 and said in digits)
            or said[:1] not in "6789"
            or not near
        ):
            return found.group()
        return fix(found)

    return _NUMBER.sub(number, answer)
