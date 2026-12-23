"""Times are stored in UTC and always shown in Riyadh time (UTC+3, no daylight saving)."""

from datetime import datetime, timedelta, timezone

RIYADH_OFFSET = timedelta(hours=3)


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def to_riyadh(value: datetime | None) -> datetime | None:
    return value + RIYADH_OFFSET if value else None


def fmt_riyadh(value: datetime | None, fmt: str = "%Y-%m-%d %H:%M") -> str:
    return to_riyadh(value).strftime(fmt) if value else "-"


def fmt_in_arabic(value: datetime | None) -> str:
    """For WhatsApp text: a left-to-right mark keeps "2026-12-23 16:38" in order inside Arabic."""
    return f"\u200e{fmt_riyadh(value)}\u200e"
