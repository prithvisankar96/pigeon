"""UTC in storage, IST wherever a person reads it."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

UTC = timezone.utc
IST = ZoneInfo("Asia/Kolkata")


def utcnow() -> datetime:
    return datetime.now(UTC)


def to_ist(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        raise ValueError("naive datetime: every timestamp must carry a timezone")
    return dt.astimezone(IST)


def fmt_ist(dt: datetime | None, with_date: bool = True, suffix: bool = True) -> str:
    if dt is None:
        return "–"
    text = to_ist(dt).strftime("%d %b %Y %H:%M" if with_date else "%H:%M")
    return f"{text} IST" if suffix else text


def fmt_window(start: datetime, end: datetime) -> str:
    """'23 Dec 2026 10:00 to 10:10', with the second date only when it differs."""
    same_day = to_ist(start).date() == to_ist(end).date()
    return f"{fmt_ist(start, suffix=False)} to {fmt_ist(end, with_date=not same_day, suffix=False)}"


def fmt_duration(minutes: float | None) -> str:
    """90 -> '1 h 30 min'."""
    if minutes is None:
        return "–"
    minutes = int(minutes)
    days, rest = divmod(minutes, 1440)
    hours, mins = divmod(rest, 60)
    parts = [f"{days} d"] if days else []
    if hours:
        parts.append(f"{hours} h")
    if mins or not parts:
        parts.append(f"{mins} min")
    return " ".join(parts)


def fmt_inr(value) -> str:
    """Indian digit grouping: 123456 -> '₹1,23,456'. Paise only when there are any."""
    if value is None:
        return "–"
    value = round(float(value), 2)
    whole, paise = divmod(round(abs(value) * 100), 100)
    digits = str(whole)
    if len(digits) > 3:
        head, tail = digits[:-3], digits[-3:]
        groups = []
        while head:
            groups.insert(0, head[-2:])
            head = head[:-2]
        digits = ",".join(groups + [tail])
    sign = "-" if value < 0 else ""
    return f"{sign}₹{digits}" + (f".{paise:02d}" if paise else "")


def ist_day_start(dt: datetime) -> datetime:
    return to_ist(dt).replace(hour=0, minute=0, second=0, microsecond=0)


def previous_week(now: datetime) -> tuple[datetime, datetime]:
    """[start, end) of the previous Monday to Sunday in IST."""
    today = ist_day_start(now)
    this_monday = today - timedelta(days=today.weekday())
    return this_monday - timedelta(days=7), this_monday
