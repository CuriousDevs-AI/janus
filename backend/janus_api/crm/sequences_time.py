"""When a sequence step may go out: working days and a send window in the company's time zone
(India by default: Monday to Saturday, 09:30 to 18:30, the same week the workflow engine uses)."""

from datetime import datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_START, DEFAULT_END = "09:30", "18:30"
DEFAULT_DAYS = [0, 1, 2, 3, 4, 5]  # Monday is 0, as in datetime.weekday(); Sunday (6) is off.
STOP_DEFAULTS: dict[str, Any] = {
    "reply": True,
    "meeting": True,
    "dealWon": True,
    "dealLost": True,
    "stageChange": False,
    "stages": [],
}


def defaults(timezone: str | None, hours: dict[str, Any] | None) -> dict[str, Any]:
    """A new sequence starts from the company's own time zone and working hours."""
    hours = hours or {}
    start, end = str(hours.get("start") or DEFAULT_START), str(hours.get("end") or DEFAULT_END)
    if not end > start:
        start, end = DEFAULT_START, DEFAULT_END
    return {
        "timezone": timezone or "Asia/Kolkata",
        "windowStart": start,
        "windowEnd": end,
        "days": list(DEFAULT_DAYS),
        "businessDaysOnly": True,
        "stopOn": dict(STOP_DEFAULTS),
        "whatsappNumberId": None,
        "mailboxId": None,
    }


def merged(saved: dict[str, Any] | None, base: dict[str, Any]) -> dict[str, Any]:
    out = {**base, **(saved or {})}
    out["stopOn"] = {**STOP_DEFAULTS, **((saved or {}).get("stopOn") or {})}
    return out


def zone(settings: dict[str, Any]) -> ZoneInfo:
    try:
        return ZoneInfo(str(settings.get("timezone") or "Asia/Kolkata"))
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("Asia/Kolkata")


def _clock(value: str) -> time:
    hour, minute = (int(part) for part in value.split(":"))
    return time(hour % 24, minute % 60)


def _days(settings: dict[str, Any]) -> set[int]:
    days = {int(d) for d in settings.get("days") or [] if 0 <= int(d) <= 6}
    return days or set(DEFAULT_DAYS)


def in_window(moment: datetime, settings: dict[str, Any]) -> bool:
    local = moment.astimezone(zone(settings))
    start = _clock(str(settings.get("windowStart") or DEFAULT_START))
    end = _clock(str(settings.get("windowEnd") or DEFAULT_END))
    return local.weekday() in _days(settings) and start <= local.time() < end


def next_window(moment: datetime, settings: dict[str, Any]) -> datetime:
    """The moment itself when it is inside the window, otherwise the next window's start."""
    if in_window(moment, settings):
        return moment
    tz = zone(settings)
    local = moment.astimezone(tz)
    start = _clock(str(settings.get("windowStart") or DEFAULT_START))
    days = _days(settings)
    day = local.date()
    if local.time() >= start:
        day += timedelta(days=1)
    for _ in range(8):
        if day.weekday() in days:
            return datetime.combine(day, start, tz)
        day += timedelta(days=1)
    return datetime.combine(day, start, tz)  # pragma: no cover - days always has a member


def after_delay(base: datetime, minutes: int, settings: dict[str, Any]) -> datetime:
    """`base` plus the step's wait. Whole days count working days only when the sequence says
    so (Saturday 17:00 + 1 day is Monday 17:00 when Sunday is off); the result is then moved
    into the send window."""
    minutes = max(int(minutes), 0)
    if not settings.get("businessDaysOnly", True):
        return next_window(base + timedelta(minutes=minutes), settings)
    tz = zone(settings)
    local = base.astimezone(tz)
    days, rest = divmod(minutes, 1440)
    working = _days(settings)
    while days > 0:
        local += timedelta(days=1)
        if local.weekday() in working:
            days -= 1
    return next_window(local + timedelta(minutes=rest), settings)


def describe(minutes: int) -> str:
    """'Right away', '2 days', '1 day 4 hours', '30 minutes' for the builder and the report."""
    days, rest = divmod(max(minutes, 0), 1440)
    hours, mins = divmod(rest, 60)
    parts = []
    if days:
        parts.append(f"{days} day{'s' if days != 1 else ''}")
    if hours:
        parts.append(f"{hours} hour{'s' if hours != 1 else ''}")
    if mins:
        parts.append(f"{mins} minute{'s' if mins != 1 else ''}")
    return " ".join(parts) or "Right away"
