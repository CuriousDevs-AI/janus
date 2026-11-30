"""Open times for a booking page: working hours, minus what is already busy, with buffers, the
minimum notice and how far ahead people may book. Pure functions, so they are easy to test.

Working hours are per weekday in the page's timezone: {"mon": [["09:30", "18:30"]], ...}; a day
missing or empty is closed. A slot of `duration` minutes may start every `step` minutes from the
start of a working window, must end inside that window, and with `buffer_before` minutes before it
and `buffer_after` after it must not touch anything busy.
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DEFAULT_HOURS: dict[str, list[list[str]]] = {
    "mon": [["10:00", "18:00"]],
    "tue": [["10:00", "18:00"]],
    "wed": [["10:00", "18:00"]],
    "thu": [["10:00", "18:00"]],
    "fri": [["10:00", "18:00"]],
    "sat": [["10:00", "14:00"]],
    "sun": [],
}


@dataclass(frozen=True)
class Rules:
    timezone: str
    working_hours: dict[str, list[list[str]]]
    duration: int
    buffer_before: int = 0
    buffer_after: int = 0
    min_notice_minutes: int = 0
    max_days_ahead: int = 30


Interval = tuple[datetime, datetime]


def parse_hhmm(value: str) -> time:
    hours, _, minutes = value.partition(":")
    h, m = int(hours), int(minutes)
    if h == 24 and m == 0:
        return time(23, 59, 59)
    return time(h, m)


def valid_hours(hours: object) -> dict[str, list[list[str]]]:
    """Checks and tidies working hours; raises ValueError with a plain reason."""
    if not isinstance(hours, dict):
        raise ValueError("Working hours must list each day.")
    out: dict[str, list[list[str]]] = {}
    for day in DAYS:
        windows = hours.get(day) or []
        if not isinstance(windows, list) or len(windows) > 4:
            raise ValueError(f"{day.title()}: at most four time ranges.")
        cleaned: list[list[str]] = []
        for window in windows:
            if not isinstance(window, list | tuple) or len(window) != 2:
                raise ValueError(f"{day.title()}: each range needs a start and an end.")
            try:
                start, end = parse_hhmm(str(window[0])), parse_hhmm(str(window[1]))
            except ValueError as error:
                raise ValueError(f"{day.title()}: times look like 09:30.") from error
            if end <= start:
                raise ValueError(f"{day.title()}: a range must end after it starts.")
            cleaned.append([str(window[0]), str(window[1])])
        cleaned.sort()
        for first, second in zip(cleaned, cleaned[1:], strict=False):
            if parse_hhmm(second[0]) < parse_hhmm(first[1]):
                raise ValueError(f"{day.title()}: ranges overlap.")
        out[day] = cleaned
    return out


def step_for(duration: int) -> int:
    return 15 if duration <= 30 else 30


def _overlaps(start: datetime, end: datetime, busy: list[Interval]) -> bool:
    return any(b_start < end and start < b_end for b_start, b_end in busy)


def last_day(rules: Rules, now: datetime) -> date:
    return now.astimezone(ZoneInfo(rules.timezone)).date() + timedelta(days=rules.max_days_ahead)


def open_slots(
    rules: Rules, now: datetime, first: date, days: int, busy: list[Interval]
) -> list[datetime]:
    """Start times (timezone-aware, in the page's zone) from `first` for `days` days."""
    zone = ZoneInfo(rules.timezone)
    earliest = now + timedelta(minutes=rules.min_notice_minutes)
    final = last_day(rules, now)
    length = timedelta(minutes=rules.duration)
    before, after = timedelta(minutes=rules.buffer_before), timedelta(minutes=rules.buffer_after)
    step = timedelta(minutes=step_for(rules.duration))
    ordered = sorted(busy)
    found: list[datetime] = []
    for offset in range(max(0, days)):
        day = first + timedelta(days=offset)
        if day > final:
            break
        for window in rules.working_hours.get(DAYS[day.weekday()], []):
            start = datetime.combine(day, parse_hhmm(window[0]), tzinfo=zone)
            end = datetime.combine(day, parse_hhmm(window[1]), tzinfo=zone)
            slot = start
            while slot + length <= end:
                if slot >= earliest and not _overlaps(
                    slot - before, slot + length + after, ordered
                ):
                    found.append(slot)
                slot += step
    return found


def is_open(rules: Rules, now: datetime, start: datetime, busy: list[Interval]) -> bool:
    """Whether one chosen start time is still free (checked again when someone books)."""
    local = start.astimezone(ZoneInfo(rules.timezone))
    return local in open_slots(rules, now, local.date(), 1, busy)
