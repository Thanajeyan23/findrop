"""Financial Year calculation and date generation engine.

Handles dynamic calculation of financial years (April 1 to March 31),
programmatic generation of all valid calendar dates, leap-year handling,
and chronological month grouping.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Sequence

from app.models import FinancialYearInfo

# Chronological order of months in an April 1 -> March 31 Financial Year
FY_MONTH_ORDER: tuple[str, ...] = (
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
    "January",
    "February",
    "March",
)

MONTH_NUM_TO_NAME: dict[int, str] = {
    1: "January",
    2: "February",
    3: "March",
    4: "April",
    5: "May",
    6: "June",
    7: "July",
    8: "August",
    9: "September",
    10: "October",
    11: "November",
    12: "December",
}


def format_fy_label(start_year: int, end_year: int) -> str:
    """Format the financial year label string.

    Examples:
        2026, 2027 -> 'FY 2026-27'
        1999, 2000 -> 'FY 1999-00'

    Args:
        start_year: The calendar year in which the FY starts (April).
        end_year: The calendar year in which the FY ends (March).

    Returns:
        Formatted FY string.
    """
    end_two_digits = f"{end_year % 100:02d}"
    return f"FY {start_year}-{end_two_digits}"


def calculate_fy_boundary_years(target_date: date) -> tuple[int, int]:
    """Calculate the starting and ending calendar years for a given date's FY.

    Financial Year begins on April 1 (month 4) and ends on March 31 (month 3).

    Args:
        target_date: Any calendar date.

    Returns:
        Tuple of (start_year, end_year).
    """
    if target_date.month < 4:
        # January 1 through March 31 belong to the FY that started the previous April
        start_year = target_date.year - 1
        end_year = target_date.year
    else:
        # April 1 through December 31 belong to the FY starting this year
        start_year = target_date.year
        end_year = target_date.year + 1

    return start_year, end_year


def generate_date_range(start_date: date, end_date: date) -> tuple[date, ...]:
    """Programmatically generate every valid calendar date between start and end inclusive.

    Relies on Python's native datetime calendar arithmetic, ensuring that
    valid leap days (Feb 29) are correctly produced while invalid dates
    can never occur.

    Args:
        start_date: Starting date.
        end_date: Ending date (inclusive).

    Returns:
        Tuple of chronological date instances.
    """
    if start_date > end_date:
        raise ValueError(f"start_date ({start_date}) cannot be after end_date ({end_date}).")

    dates: list[date] = []
    current = start_date
    one_day = timedelta(days=1)

    while current <= end_date:
        dates.append(current)
        current += one_day

    return tuple(dates)


def get_financial_year(target_date: date) -> FinancialYearInfo:
    """Determine the FinancialYearInfo for any given date.

    Examples:
        01-Apr-2026 -> FY 2026-27
        31-Mar-2027 -> FY 2026-27
        01-Apr-2027 -> FY 2027-28
        29-Feb-2028 -> FY 2027-28

    Args:
        target_date: Date to evaluate.

    Returns:
        FinancialYearInfo populated with start, end, label, days count, and dates.
    """
    start_year, end_year = calculate_fy_boundary_years(target_date)
    return get_financial_year_by_years(start_year, end_year)


def get_financial_year_by_years(start_year: int, end_year: int) -> FinancialYearInfo:
    """Construct FinancialYearInfo from start and end years.

    Args:
        start_year: Calendar year starting on April 1.
        end_year: Calendar year ending on March 31.

    Returns:
        FinancialYearInfo instance.
    """
    start_date = date(start_year, 4, 1)
    end_date = date(end_year, 3, 31)

    dates = generate_date_range(start_date, end_date)
    days_count = len(dates)
    has_leap_day = any(d.month == 2 and d.day == 29 for d in dates)
    label = format_fy_label(start_year, end_year)

    return FinancialYearInfo(
        start_year=start_year,
        end_year=end_year,
        start_date=start_date,
        end_date=end_date,
        label=label,
        days_count=days_count,
        has_leap_day=has_leap_day,
        dates=dates,
    )


def group_dates_by_month(dates: Sequence[date]) -> dict[str, list[date]]:
    """Group dates into an ordered dictionary following standard FY month order.

    The returned dictionary keys follow the order:
    April, May, June, July, August, September, October, November, December, January, February, March.

    Args:
        dates: Sequence of date objects.

    Returns:
        Dictionary mapping month name (str) to list of dates in that month.
    """
    # Initialize dictionary with empty lists preserving chronological FY month order
    grouped: dict[str, list[date]] = {month: [] for month in FY_MONTH_ORDER}

    for d in dates:
        month_name = MONTH_NUM_TO_NAME[d.month]
        if month_name in grouped:
            grouped[month_name].append(d)
        else:
            grouped.setdefault(month_name, []).append(d)

    return grouped
