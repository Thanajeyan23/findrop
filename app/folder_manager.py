"""Folder Manager for Financial Year Email Archiver.

Manages dynamic creation and maintenance of the financial-year-based folder hierarchy:
    archive / FY YYYY-YY / Month / DD-MMM-YYYY

Guarantees:
    - Idempotent and non-destructive ("create if missing") behavior.
    - Preserves existing archived files.
    - Automatically handles leap years (e.g. creates 29-Feb only when valid).
    - Automatically creates new FY hierarchy on year transitions.
"""

from __future__ import annotations

from datetime import date
import logging
from pathlib import Path
from typing import Sequence

from app.financial_year import (
    MONTH_NUM_TO_NAME,
    get_financial_year,
    group_dates_by_month,
)
from app.models import FinancialYearInfo, FolderCreationResult

# Standard 3-letter English month abbreviations for date folder naming (locale-independent)
ENGLISH_MONTH_ABBR: dict[int, str] = {
    1: "Jan",
    2: "Feb",
    3: "Mar",
    4: "Apr",
    5: "May",
    6: "Jun",
    7: "Jul",
    8: "Aug",
    9: "Sep",
    10: "Oct",
    11: "Nov",
    12: "Dec",
}


def format_date_folder_name(target_date: date) -> str:
    """Format a date into standard folder name (DD-MMM-YYYY).

    Examples:
        2026-04-01 -> '01-Apr-2026'
        2028-02-29 -> '29-Feb-2028'

    Args:
        target_date: The calendar date.

    Returns:
        Formatted folder name string.
    """
    abbr = ENGLISH_MONTH_ABBR[target_date.month]
    return f"{target_date.day:02d}-{abbr}-{target_date.year}"


def format_month_folder_name(month_number: int) -> str:
    """Format a month number into full English month folder name.

    Examples:
        4 -> 'April'
        1 -> 'January'

    Args:
        month_number: Integer 1-12.

    Returns:
        Month folder name string.
    """
    return MONTH_NUM_TO_NAME[month_number]


class FolderManager:
    """Manages creation, verification, and navigation of archive directory structures."""

    def __init__(
        self,
        archive_root: Path | str,
        logger: logging.Logger | None = None,
    ) -> None:
        """Initialize folder manager.

        Args:
            archive_root: Root directory where FY archive folders reside.
            logger: Optional logger instance.
        """
        self.archive_root = Path(archive_root).resolve()
        self.logger = logger or logging.getLogger("FYEmailArchiver")

    def ensure_archive_root_exists(self) -> Path:
        """Ensure the master archive directory exists on disk."""
        self.archive_root.mkdir(parents=True, exist_ok=True)
        return self.archive_root

    def ensure_fy_structure(self, fy_info: FinancialYearInfo) -> FolderCreationResult:
        """Ensure the complete financial year folder hierarchy exists on disk.

        Creates:
            archive_root / <fy_label> / <Month> / <DD-MMM-YYYY>

        This method is strictly idempotent:
            - If a folder already exists, it is left untouched.
            - Existing files in any folder are NEVER deleted or modified.
            - If February 29 is a valid date in this FY, a February 29 folder is created.
            - If February 29 is not a valid date, it is never created.

        Args:
            fy_info: FinancialYearInfo containing FY details and valid dates.

        Returns:
            FolderCreationResult summary.
        """
        self.ensure_archive_root_exists()

        fy_dir = self.archive_root / fy_info.label
        if not fy_dir.exists():
            fy_dir.mkdir(parents=True, exist_ok=True)
            self.logger.info(f"Financial-year folder created: '{fy_dir.name}' at {fy_dir}")

        dates_by_month = group_dates_by_month(fy_info.dates)
        months_processed: list[str] = []
        new_date_folders_count = 0
        existing_date_folders_count = 0

        for month_name, dates in dates_by_month.items():
            month_dir = fy_dir / month_name
            if not month_dir.exists():
                month_dir.mkdir(parents=True, exist_ok=True)
                self.logger.info(f"Month folder created: '{month_name}' in {fy_info.label}")

            months_processed.append(month_name)

            for d in dates:
                date_folder_name = format_date_folder_name(d)
                date_dir = month_dir / date_folder_name

                if not date_dir.exists():
                    date_dir.mkdir(parents=True, exist_ok=True)
                    new_date_folders_count += 1
                    self.logger.debug(f"Date folder created: '{date_folder_name}' in {month_name}")
                else:
                    existing_date_folders_count += 1

        self.logger.info(
            f"Financial year structure ensured for {fy_info.label}: "
            f"{new_date_folders_count} date folder(s) created, "
            f"{existing_date_folders_count} already existed. Total dates: {len(fy_info.dates)}."
        )

        return FolderCreationResult(
            fy_label=fy_info.label,
            fy_path=fy_dir,
            months_processed=months_processed,
            date_folders_created=new_date_folders_count,
            date_folders_already_existed=existing_date_folders_count,
            total_dates=len(fy_info.dates),
        )

    def get_date_folder(self, target_date: date, auto_create: bool = True) -> Path:
        """Resolve and optionally create the destination folder path for a specific date.

        Hierarchy:
            archive_root / <FY YYYY-YY> / <Month> / <DD-MMM-YYYY>

        Args:
            target_date: The date to resolve (e.g. email receipt date).
            auto_create: If True, creates the folder path if it does not yet exist.

        Returns:
            Resolved Path to the date folder.
        """
        fy_info = get_financial_year(target_date)
        month_name = format_month_folder_name(target_date.month)
        date_folder_name = format_date_folder_name(target_date)

        target_path = self.archive_root / fy_info.label / month_name / date_folder_name
        if auto_create and not target_path.exists():
            target_path.mkdir(parents=True, exist_ok=True)
            self.logger.info(f"Date folder created on demand: '{target_path}'")

        return target_path

    def ensure_current_and_transition(self, current_date: date) -> FolderCreationResult:
        """Ensure structure for the current date's FY, automatically handling FY transition.

        Called during runtime to guarantee that as soon as the date crosses
        from March 31 into April 1, the new financial year hierarchy is created.

        Args:
            current_date: Today's date or simulated transaction date.

        Returns:
            FolderCreationResult for the active FY.
        """
        fy_info = get_financial_year(current_date)
        self.logger.info(f"Financial year detected for date {current_date}: '{fy_info.label}'")
        return self.ensure_fy_structure(fy_info)
