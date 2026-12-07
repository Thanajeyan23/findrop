"""Tests for Financial Year logic and date generation."""

from __future__ import annotations

from datetime import date
from zoneinfo import ZoneInfo
import pytest

from app.date_utils import get_current_date
from app.financial_year import (
    FY_MONTH_ORDER,
    get_financial_year,
    get_financial_year_by_years,
    group_dates_by_month,
)


def test_fy_calculation_before_april_1() -> None:
    """Test 1: FY calculation for dates before April 1."""
    # 15-Jan-2027 belongs to FY 2026-27
    jan_date = date(2027, 1, 15)
    fy_jan = get_financial_year(jan_date)
    assert fy_jan.label == "FY 2026-27"
    assert fy_jan.start_date == date(2026, 4, 1)
    assert fy_jan.end_date == date(2027, 3, 31)

    # 28-Feb-2027 belongs to FY 2026-27
    feb_date = date(2027, 2, 28)
    fy_feb = get_financial_year(feb_date)
    assert fy_feb.label == "FY 2026-27"


def test_fy_calculation_on_april_1() -> None:
    """Test 2: FY calculation for April 1."""
    # 01-Apr-2026 -> FY 2026-27
    apr_2026 = date(2026, 4, 1)
    fy_2026 = get_financial_year(apr_2026)
    assert fy_2026.label == "FY 2026-27"
    assert fy_2026.start_date == date(2026, 4, 1)
    assert fy_2026.end_date == date(2027, 3, 31)

    # 01-Apr-2027 -> FY 2027-28
    apr_2027 = date(2027, 4, 1)
    fy_2027 = get_financial_year(apr_2027)
    assert fy_2027.label == "FY 2027-28"
    assert fy_2027.start_date == date(2027, 4, 1)
    assert fy_2027.end_date == date(2028, 3, 31)


def test_fy_calculation_on_march_31() -> None:
    """Test 3: FY calculation for March 31."""
    # 31-Mar-2027 belongs to FY 2026-27
    mar_2027 = date(2027, 3, 31)
    fy_2026 = get_financial_year(mar_2027)
    assert fy_2026.label == "FY 2026-27"
    assert fy_2026.start_date == date(2026, 4, 1)
    assert fy_2026.end_date == date(2027, 3, 31)

    # 31-Mar-2028 belongs to FY 2027-28
    mar_2028 = date(2028, 3, 31)
    fy_2027 = get_financial_year(mar_2028)
    assert fy_2027.label == "FY 2027-28"


def test_fy_transition() -> None:
    """Test 4: FY transition across the year boundary (31-Mar to 01-Apr)."""
    last_day_old_fy = date(2027, 3, 31)
    first_day_new_fy = date(2027, 4, 1)

    fy_old = get_financial_year(last_day_old_fy)
    fy_new = get_financial_year(first_day_new_fy)

    assert fy_old.label == "FY 2026-27"
    assert fy_new.label == "FY 2027-28"
    assert fy_old.label != fy_new.label


def test_number_of_days_in_fy_2026_27() -> None:
    """Test 5: Number of days in FY 2026-27 (standard non-leap year = 365)."""
    fy = get_financial_year_by_years(2026, 2027)
    assert fy.days_count == 365
    assert len(fy.dates) == 365
    assert fy.has_leap_day is False


def test_number_of_days_in_leap_year_fy() -> None:
    """Test 6: Number of days in a financial year containing February 29 (366 days)."""
    # FY 2027-28 contains February 2028 (2028 is a leap year)
    fy_2027_28 = get_financial_year_by_years(2027, 2028)
    assert fy_2027_28.days_count == 366
    assert len(fy_2027_28.dates) == 366
    assert fy_2027_28.has_leap_day is True

    # FY 2023-24 contains February 2024 (2024 was a leap year)
    fy_2023_24 = get_financial_year_by_years(2023, 2024)
    assert fy_2023_24.days_count == 366
    assert fy_2023_24.has_leap_day is True


def test_february_29_presence_in_leap_year_dates() -> None:
    """Test 7: February 29 exists in date generation for a leap year FY."""
    fy = get_financial_year_by_years(2027, 2028)
    leap_date = date(2028, 2, 29)
    assert leap_date in fy.dates


def test_february_29_absence_in_non_leap_year_dates() -> None:
    """Test 8: February 29 does NOT exist in date generation for non-leap year FY."""
    fy = get_financial_year_by_years(2026, 2027)
    feb_dates = [d for d in fy.dates if d.month == 2]
    assert len(feb_dates) == 28
    assert all(d.day != 29 for d in feb_dates)


def test_month_generation_order_and_count() -> None:
    """Test 9: Month generation follows 12 months in April -> March order."""
    fy = get_financial_year_by_years(2026, 2027)
    grouped = group_dates_by_month(fy.dates)

    assert len(grouped) == 12
    assert list(grouped.keys()) == list(FY_MONTH_ORDER)

    # Verify standard day counts per month
    assert len(grouped["April"]) == 30
    assert len(grouped["May"]) == 31
    assert len(grouped["June"]) == 30
    assert len(grouped["July"]) == 31
    assert len(grouped["August"]) == 31
    assert len(grouped["September"]) == 30
    assert len(grouped["October"]) == 31
    assert len(grouped["November"]) == 30
    assert len(grouped["December"]) == 31
    assert len(grouped["January"]) == 31
    assert len(grouped["February"]) == 28
    assert len(grouped["March"]) == 31


def test_get_current_date() -> None:
    """Test 10: get_current_date returns a valid date in the requested timezone."""
    d_kolkata = get_current_date("Asia/Kolkata")
    assert isinstance(d_kolkata, date)
    assert d_kolkata.year >= 2026

    d_utc = get_current_date("UTC")
    assert isinstance(d_utc, date)

