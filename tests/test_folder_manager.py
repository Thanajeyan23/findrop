"""Tests for Folder Manager hierarchy creation and non-destructive behavior."""

from __future__ import annotations

from datetime import date
from pathlib import Path
import pytest

from app.financial_year import get_financial_year_by_years
from app.folder_manager import FolderManager


def test_february_29_folder_creation_in_leap_year(tmp_path: Path) -> None:
    """Test 7: February 29 folder is created in a leap-year FY."""
    fld_mgr = FolderManager(archive_root=tmp_path)
    fy_leap = get_financial_year_by_years(2027, 2028)  # Feb 2028 is leap year

    result = fld_mgr.ensure_fy_structure(fy_leap)

    feb_29_path = tmp_path / "FY 2027-28" / "February" / "29-Feb-2028"
    assert feb_29_path.exists()
    assert feb_29_path.is_dir()
    assert result.total_dates == 366


def test_february_29_folder_absence_in_non_leap_year(tmp_path: Path) -> None:
    """Test 8: February 29 folder is NOT created in a non-leap-year FY."""
    fld_mgr = FolderManager(archive_root=tmp_path)
    fy_non_leap = get_financial_year_by_years(2026, 2027)  # Feb 2027 is non-leap

    result = fld_mgr.ensure_fy_structure(fy_non_leap)

    feb_dir = tmp_path / "FY 2026-27" / "February"
    assert feb_dir.exists()

    feb_29_path = feb_dir / "29-Feb-2027"
    assert not feb_29_path.exists()

    # February should contain exactly 28 folders
    feb_folders = [p for p in feb_dir.iterdir() if p.is_dir()]
    assert len(feb_folders) == 28
    assert result.total_dates == 365


def test_date_folder_generation_structure(tmp_path: Path) -> None:
    """Test 10: Date folder generation creates proper hierarchy and format."""
    fld_mgr = FolderManager(archive_root=tmp_path)
    fy = get_financial_year_by_years(2026, 2027)

    fld_mgr.ensure_fy_structure(fy)

    # Spot-check specific date folders across months
    apr_01 = tmp_path / "FY 2026-27" / "April" / "01-Apr-2026"
    assert apr_01.exists()
    assert apr_01.is_dir()

    dec_25 = tmp_path / "FY 2026-27" / "December" / "25-Dec-2026"
    assert dec_25.exists()

    mar_31 = tmp_path / "FY 2026-27" / "March" / "31-Mar-2027"
    assert mar_31.exists()


def test_re_running_does_not_destroy_existing_files(tmp_path: Path) -> None:
    """Test 11: Re-running folder creation never deletes or overwrites existing files."""
    fld_mgr = FolderManager(archive_root=tmp_path)
    fy = get_financial_year_by_years(2026, 2027)

    # First run
    fld_mgr.ensure_fy_structure(fy)

    # Simulate an archived email attachment in a date folder
    target_date_dir = tmp_path / "FY 2026-27" / "April" / "01-Apr-2026"
    dummy_file = target_date_dir / "invoice_12345.pdf"
    dummy_file.write_text("Confidential Invoice Content", encoding="utf-8")

    assert dummy_file.exists()

    # Re-run folder creation
    result2 = fld_mgr.ensure_fy_structure(fy)

    # File must still exist with exact same content!
    assert dummy_file.exists()
    assert dummy_file.read_text(encoding="utf-8") == "Confidential Invoice Content"
    # No new date folders were created on 2nd run
    assert result2.date_folders_created == 0
    assert result2.date_folders_already_existed == 365


def test_folder_creation_is_idempotent(tmp_path: Path) -> None:
    """Test 12: Re-running folder creation is strictly idempotent."""
    fld_mgr = FolderManager(archive_root=tmp_path)
    fy = get_financial_year_by_years(2026, 2027)

    # Run 1
    res1 = fld_mgr.ensure_fy_structure(fy)
    assert res1.date_folders_created == 365
    assert res1.date_folders_already_existed == 0

    # Run 2
    res2 = fld_mgr.ensure_fy_structure(fy)
    assert res2.date_folders_created == 0
    assert res2.date_folders_already_existed == 365

    # Run 3
    res3 = fld_mgr.ensure_fy_structure(fy)
    assert res3.date_folders_created == 0
    assert res3.date_folders_already_existed == 365


def test_year_transition_automatic_hierarchy_creation(tmp_path: Path) -> None:
    """Test automatic folder structure creation during FY transition."""
    fld_mgr = FolderManager(archive_root=tmp_path)

    # Day 1: March 31, 2027 (FY 2026-27)
    fld_mgr.ensure_current_and_transition(date(2027, 3, 31))
    assert (tmp_path / "FY 2026-27").exists()
    assert not (tmp_path / "FY 2027-28").exists()

    # Day 2: April 1, 2027 (Transition to FY 2027-28)
    fld_mgr.ensure_current_and_transition(date(2027, 4, 1))
    assert (tmp_path / "FY 2026-27").exists()  # Old FY preserved
    assert (tmp_path / "FY 2027-28").exists()  # New FY created automatically
    assert (tmp_path / "FY 2027-28" / "April" / "01-Apr-2027").exists()
