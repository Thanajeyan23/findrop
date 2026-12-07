"""Date and timezone utility functions for Gmail email received timestamps.

Converts UTC timestamps from Gmail's internalDate into timezone-aware
local datetimes (e.g. Asia/Kolkata) without relying on host OS timezone settings.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo


def parse_gmail_received_datetime(
    internal_date_ms: int | str,
    target_timezone: str = "Asia/Kolkata",
) -> datetime:
    """Parse Gmail message's internalDate into a timezone-aware local datetime.

    Gmail's `internalDate` represents milliseconds elapsed since the Unix epoch in UTC.
    This function converts that UTC instant into the configured local timezone
    (default: 'Asia/Kolkata' for Indian Standard Time, UTC+05:30).

    Example:
        UTC Timestamp: 2026-10-07 18:30:00 UTC
        Timezone: 'Asia/Kolkata' (+05:30)
        Result: 2026-10-08 00:00:00+05:30 (Date is 08-Oct-2026)

    Args:
        internal_date_ms: Milliseconds since Unix epoch (int or str).
        target_timezone: IANA timezone string (e.g. 'Asia/Kolkata').

    Returns:
        timezone-aware datetime object in the target timezone.
    """
    ms_int = int(internal_date_ms)
    seconds = ms_int / 1000.0
    utc_dt = datetime.fromtimestamp(seconds, tz=timezone.utc)

    local_tz = ZoneInfo(target_timezone)
    local_dt = utc_dt.astimezone(local_tz)
    return local_dt


def get_received_date(
    internal_date_ms: int | str,
    target_timezone: str = "Asia/Kolkata",
) -> date:
    """Convert Gmail message internalDate to the local calendar date.

    Args:
        internal_date_ms: Milliseconds since Unix epoch (int or str).
        target_timezone: IANA timezone string (e.g. 'Asia/Kolkata').

    Returns:
        datetime.date instance in the configured timezone.
    """
    local_dt = parse_gmail_received_datetime(internal_date_ms, target_timezone)
    return local_dt.date()


def get_current_date(target_timezone: str = "Asia/Kolkata") -> date:
    """Get the current calendar date in the target timezone without relying on host OS timezone.

    Args:
        target_timezone: IANA timezone string (default: 'Asia/Kolkata').

    Returns:
        datetime.date instance in the target timezone.
    """
    local_tz = ZoneInfo(target_timezone)
    return datetime.now(local_tz).date()

