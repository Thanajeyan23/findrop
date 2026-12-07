"""Comprehensive compliance tests for Excel Automation project requirements.

Validates:
1. Retrieve only Gmail attachments whose filenames end in .xlsx (case-insensitive).
2. Configurable archive root folder for Windows server.
3. Folder hierarchy: FY YYYY-YY\\Month\\DD-MMM-YYYY\\filename.xlsx.
4. Email received timestamp converted to Asia/Kolkata.
5. Financial year filtering with April 1 to March 31 boundaries and Python-side validation.
6. Duplicate protection, collision-safe filenames, SQLite processing history.
7. automation.enabled: false in config.
8. Read-only safety of preview and dry-run (no downloads, no writes, no DB updates).
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch
import pytest
import yaml

from app.config_manager import ConfigManager
from app.date_utils import parse_gmail_received_datetime
from app.db import DatabaseManager
from app.email_processor import (
    EmailProcessor,
    build_gmail_fy_search_query,
    resolve_collision_filename,
    sanitize_filename,
)
from app.financial_year import (
    calculate_fy_boundary_years,
    format_fy_label,
    get_financial_year,
    get_financial_year_by_years,
)
from app.folder_manager import FolderManager, format_date_folder_name, format_month_folder_name
from app.gmail_client import GmailClient
from app.models import EmailAttachment


@pytest.fixture
def compliance_env(tmp_path: Path):
    """Isolated environment with mock components."""
    archive_dir = tmp_path / "server_archive"
    archive_dir.mkdir()
    db_file = tmp_path / "archiver.db"

    cfg_file = tmp_path / "config.yaml"
    cfg_data = {
        "archive_root": str(archive_dir),
        "timezone": "Asia/Kolkata",
        "financial_year": {"start_month": 4, "start_day": 1, "end_month": 3, "end_day": 31},
        "automation": {
            "enabled": False,
            "polling_interval_seconds": 60,
        },
        "web": {"host": "127.0.0.1", "port": 8000},
        "archive": {
            "allowed_extensions": [".xlsx"],
        },
        "gmail": {
            "enabled": True,
            "credentials_file": str(tmp_path / "credentials.json"),
            "token_file": str(tmp_path / "token.json"),
            "query": "has:attachment filename:xlsx",
            "max_results": 50,
        },
        "database": {"db_path": str(db_file)},
    }
    cfg_file.write_text(yaml.safe_dump(cfg_data), encoding="utf-8")

    cfg_mgr = ConfigManager(config_path=cfg_file)
    fld_mgr = FolderManager(archive_root=archive_dir)
    db_mgr = DatabaseManager(db_path=db_file)

    mock_client = MagicMock(spec=GmailClient)
    mock_client.download_attachment_bytes.return_value = b"VALID_XLSX_BYTES"

    return {
        "tmp_path": tmp_path,
        "archive_dir": archive_dir,
        "cfg_file": cfg_file,
        "cfg_mgr": cfg_mgr,
        "fld_mgr": fld_mgr,
        "db_mgr": db_mgr,
        "gmail_client": mock_client,
    }


def make_raw_message(
    message_id: str,
    internal_date_ms: int,
    parts_info: list[tuple[str, str]],  # [(filename, att_id)]
) -> dict:
    """Create raw message structure matching Gmail API."""
    parts = []
    for filename, att_id in parts_info:
        parts.append({
            "filename": filename,
            "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "body": {
                "attachmentId": att_id,
                "size": 1024,
            },
        })
    return {
        "id": message_id,
        "internalDate": str(internal_date_ms),
        "payload": {
            "headers": [
                {"name": "Subject", "value": "Test Subject"},
                {"name": "From", "value": "sender@example.com"},
            ],
            "parts": parts,
        },
    }


# ==============================================================================
# Requirement 1: Retrieve only attachments ending in .xlsx (case-insensitive)
# ==============================================================================

def test_extract_xlsx_various_casings():
    """Verify .xlsx, .XLSX, .Xlsx, and .xLsX are all accepted."""
    msg = make_raw_message("m1", 1791331200000, [
        ("Monthly_Report.xlsx", "a1"),
        ("TAX_DATA.XLSX", "a2"),
        ("Summary_2026.Xlsx", "a3"),
        ("mixed_Case.xLsX", "a4"),
    ])
    atts = GmailClient.extract_xlsx_attachments(msg)
    assert len(atts) == 4
    filenames = [a.filename for a in atts]
    assert "Monthly_Report.xlsx" in filenames
    assert "TAX_DATA.XLSX" in filenames
    assert "Summary_2026.Xlsx" in filenames
    assert "mixed_Case.xLsX" in filenames


def test_extract_xlsx_rejects_non_xlsx_and_compound_extensions():
    """Verify all non-xlsx extensions and compound extensions ending in other types are rejected."""
    msg = make_raw_message("m2", 1791331200000, [
        ("report.xls", "a1"),
        ("macro.xlsm", "a2"),
        ("binary.xlsb", "a3"),
        ("data.csv", "a4"),
        ("invoice.pdf", "a5"),
        ("document.docx", "a6"),
        ("archive.zip", "a7"),
        ("photo.png", "a8"),
        ("report.xlsx.pdf", "a9"),
        ("spreadsheet.xlsx.bak", "a10"),
        ("executable.xlsx.exe", "a11"),
    ])
    atts = GmailClient.extract_xlsx_attachments(msg)
    assert len(atts) == 0


def test_extract_xlsx_trims_whitespace_in_filenames():
    """Verify filenames with leading/trailing spaces are cleanly stripped and accepted."""
    msg = make_raw_message("m3", 1791331200000, [
        ("  Whitespace_File.xlsx  ", "a1"),
        (" Upper_Spaced.XLSX ", "a2"),
    ])
    atts = GmailClient.extract_xlsx_attachments(msg)
    assert len(atts) == 2
    assert atts[0].filename == "Whitespace_File.xlsx"
    assert atts[1].filename == "Upper_Spaced.XLSX"


def test_extract_single_part_payload():
    """Verify single-part MIME payloads correctly filter by .xlsx extension."""
    single_valid = {
        "id": "single1",
        "internalDate": "1791331200000",
        "payload": {
            "filename": "SinglePart.xlsx",
            "body": {"attachmentId": "single_att1", "size": 2048},
        },
    }
    atts1 = GmailClient.extract_xlsx_attachments(single_valid)
    assert len(atts1) == 1
    assert atts1[0].filename == "SinglePart.xlsx"

    single_invalid = {
        "id": "single2",
        "internalDate": "1791331200000",
        "payload": {
            "filename": "SinglePart.pdf",
            "body": {"attachmentId": "single_att2", "size": 2048},
        },
    }
    atts2 = GmailClient.extract_xlsx_attachments(single_invalid)
    assert len(atts2) == 0


# ==============================================================================
# Requirement 2 & 10: Configurable archive root folder
# ==============================================================================

def test_config_archive_root_custom_windows_path(tmp_path: Path):
    """Verify archive_root handles custom Windows-style absolute paths."""
    cfg_file = tmp_path / "custom_config.yaml"
    cfg_content = """
archive_root: D:\\Server_Archive\\Excel_Storage
automation:
  enabled: false
timezone: Asia/Kolkata
archive:
  allowed_extensions:
    - .xlsx
"""
    cfg_file.write_text(cfg_content, encoding="utf-8")
    cfg_mgr = ConfigManager(config_path=cfg_file)
    assert str(cfg_mgr.config.archive_root) == str(Path("D:/Server_Archive/Excel_Storage").resolve())


def test_real_config_yaml_has_automation_disabled():
    """Verify the project's actual config/config.yaml has automation.enabled: false."""
    project_config = Path("config/config.yaml").resolve()
    assert project_config.exists()
    cfg_mgr = ConfigManager(config_path=project_config)
    assert cfg_mgr.is_automation_enabled() is False
    assert cfg_mgr.config.timezone == "Asia/Kolkata"
    assert ".xlsx" in cfg_mgr.config.allowed_extensions


# ==============================================================================
# Requirement 3: Folder structure FY YYYY-YY\Month\DD-MMM-YYYY\filename.xlsx
# ==============================================================================

def test_folder_structure_generation(tmp_path: Path):
    """Verify FolderManager produces the exact required folder structure."""
    archive_root = tmp_path / "win_server_root"
    fld_mgr = FolderManager(archive_root=archive_root)

    test_date = date(2026, 10, 8)
    dest_folder = fld_mgr.get_date_folder(test_date, auto_create=True)

    expected = archive_root / "FY 2026-27" / "October" / "08-Oct-2026"
    assert dest_folder == expected
    assert dest_folder.exists()
    assert dest_folder.is_dir()

    # Save filename under destination
    collision_safe = resolve_collision_filename(dest_folder, "Report.xlsx")
    assert collision_safe == dest_folder / "Report.xlsx"


def test_folder_structure_leap_year_february_29(tmp_path: Path):
    """Verify leap year February 29 date folder is accurately produced."""
    archive_root = tmp_path / "win_server_root"
    fld_mgr = FolderManager(archive_root=archive_root)

    leap_date = date(2028, 2, 29)
    dest_folder = fld_mgr.get_date_folder(leap_date, auto_create=True)

    expected = archive_root / "FY 2027-28" / "February" / "29-Feb-2028"
    assert dest_folder == expected
    assert dest_folder.exists()


# ==============================================================================
# Requirement 4: Received timestamp converted to Asia/Kolkata
# ==============================================================================

def test_asia_kolkata_timezone_conversion():
    """Verify UTC epoch timestamp is converted to Asia/Kolkata (+05:30)."""
    # 2026-03-31 18:30:00 UTC = 2026-04-01 00:00:00 Asia/Kolkata
    dt_utc = datetime(2026, 3, 31, 18, 30, 0, tzinfo=timezone.utc)
    internal_ms = int(dt_utc.timestamp() * 1000)

    kolkata_dt = parse_gmail_received_datetime(internal_ms, target_timezone="Asia/Kolkata")
    assert kolkata_dt.year == 2026
    assert kolkata_dt.month == 4
    assert kolkata_dt.day == 1
    assert kolkata_dt.hour == 0
    assert kolkata_dt.minute == 0


# ==============================================================================
# Requirement 5: Financial Year filtering with April 1 to March 31 boundaries
# ==============================================================================

def test_financial_year_boundaries():
    """Verify FY boundaries for April 1 and March 31."""
    # 01-Apr-2026 -> FY 2026-27
    fy_apr = get_financial_year(date(2026, 4, 1))
    assert fy_apr.label == "FY 2026-27"
    assert fy_apr.start_date == date(2026, 4, 1)
    assert fy_apr.end_date == date(2027, 3, 31)

    # 31-Mar-2027 -> FY 2026-27
    fy_mar = get_financial_year(date(2027, 3, 31))
    assert fy_mar.label == "FY 2026-27"

    # 31-Mar-2026 -> FY 2025-26
    fy_prev = get_financial_year(date(2026, 3, 31))
    assert fy_prev.label == "FY 2025-26"

    # 01-Apr-2027 -> FY 2027-28
    fy_next = get_financial_year(date(2027, 4, 1))
    assert fy_next.label == "FY 2027-28"


def test_python_side_date_validation_in_run_cycle(compliance_env: dict):
    """Verify run_cycle excludes out-of-boundary messages and processes in-bounds messages."""
    cfg_mgr = compliance_env["cfg_mgr"]
    cfg_mgr.start_automation()
    fld_mgr = compliance_env["fld_mgr"]
    db_mgr = compliance_env["db_mgr"]
    mock_gmail = compliance_env["gmail_client"]

    # Msg 1: Inside target FY 2026-27 (2026-10-08 10:00:00 IST)
    dt_in = datetime(2026, 10, 8, 4, 30, 0, tzinfo=timezone.utc)
    ms_in = int(dt_in.timestamp() * 1000)
    msg_in = make_raw_message("msg_in", ms_in, [("InBounds.xlsx", "att_in")])

    # Msg 2: Outside target FY 2026-27 (2026-03-31 10:00:00 IST -> FY 2025-26)
    dt_out = datetime(2026, 3, 31, 4, 30, 0, tzinfo=timezone.utc)
    ms_out = int(dt_out.timestamp() * 1000)
    msg_out = make_raw_message("msg_out", ms_out, [("OutOfBounds.xlsx", "att_out")])

    mock_gmail.search_messages.return_value = ["msg_in", "msg_out"]
    mock_gmail.get_message_metadata.side_effect = lambda m_id: msg_in if m_id == "msg_in" else msg_out

    proc = EmailProcessor(cfg_mgr, fld_mgr, db_mgr, mock_gmail)
    summary = proc.run_cycle(target_date=date(2026, 10, 8))

    # Msg in-bounds was saved
    assert summary.attachments_saved == 1
    # Msg out-of-bounds was skipped via Python-side validation
    assert summary.attachments_skipped_out_of_bounds == 1

    archive_dir = compliance_env["archive_dir"]
    in_file = archive_dir / "FY 2026-27" / "October" / "08-Oct-2026" / "InBounds.xlsx"
    assert in_file.exists()

    # Out of bounds file was NOT saved anywhere
    out_file = archive_dir / "FY 2025-26" / "March" / "31-Mar-2026" / "OutOfBounds.xlsx"
    assert not out_file.exists()


# ==============================================================================
# Requirement 6: Duplicate protection and collision safety
# ==============================================================================

def test_duplicate_protection_and_collision_safety(compliance_env: dict):
    """Verify duplicate attachment is skipped and same filename uses collision-safe numbering."""
    cfg_mgr = compliance_env["cfg_mgr"]
    cfg_mgr.start_automation()
    fld_mgr = compliance_env["fld_mgr"]
    db_mgr = compliance_env["db_mgr"]
    mock_gmail = compliance_env["gmail_client"]

    dt = datetime(2026, 10, 8, 4, 30, 0, tzinfo=timezone.utc)
    ms = int(dt.timestamp() * 1000)

    # First message with Report.xlsx
    msg1 = make_raw_message("msg1", ms, [("Report.xlsx", "att1")])
    # Second message with different attachment ID but same filename Report.xlsx
    msg2 = make_raw_message("msg2", ms, [("Report.xlsx", "att2")])

    mock_gmail.search_messages.return_value = ["msg1"]
    mock_gmail.get_message_metadata.return_value = msg1

    proc = EmailProcessor(cfg_mgr, fld_mgr, db_mgr, mock_gmail)

    # Cycle 1: First download
    s1 = proc.run_cycle(target_date=date(2026, 10, 8))
    assert s1.attachments_saved == 1

    # Cycle 2: Same message re-encountered -> skipped as duplicate
    s2 = proc.run_cycle(target_date=date(2026, 10, 8))
    assert s2.attachments_saved == 0
    assert s2.attachments_skipped_duplicate == 1

    # Cycle 3: Different attachment with same filename -> collision safe
    mock_gmail.search_messages.return_value = ["msg2"]
    mock_gmail.get_message_metadata.return_value = msg2

    s3 = proc.run_cycle(target_date=date(2026, 10, 8))
    assert s3.attachments_saved == 1

    archive_dir = compliance_env["archive_dir"]
    date_dir = archive_dir / "FY 2026-27" / "October" / "08-Oct-2026"
    assert (date_dir / "Report.xlsx").exists()
    assert (date_dir / "Report (1).xlsx").exists()


# ==============================================================================
# Requirement 8: Read-only preview / dry-run safety
# ==============================================================================

def test_preview_safety_no_writes_no_downloads(compliance_env: dict):
    """Verify run_preview is strictly read-only and does not touch disk or DB."""
    cfg_mgr = compliance_env["cfg_mgr"]
    fld_mgr = compliance_env["fld_mgr"]
    db_mgr = compliance_env["db_mgr"]
    mock_gmail = compliance_env["gmail_client"]
    archive_dir = compliance_env["archive_dir"]

    dt = datetime(2026, 10, 8, 4, 30, 0, tzinfo=timezone.utc)
    ms = int(dt.timestamp() * 1000)
    msg = make_raw_message("msg_preview", ms, [("Data.xlsx", "att_prev")])

    mock_gmail.search_messages_with_metadata.return_value = (["msg_preview"], False, 1)
    mock_gmail.get_message_metadata.return_value = msg

    proc = EmailProcessor(cfg_mgr, fld_mgr, db_mgr, mock_gmail)
    summary = proc.run_preview(target_date=date(2026, 10, 8))

    assert summary.messages_matched == 1
    assert summary.qualifying_emails == 1
    assert summary.attachments_found == 1
    assert summary.new_attachments == 1

    # Ensure no bytes downloaded
    mock_gmail.download_attachment_bytes.assert_not_called()

    # Ensure no files or folders created
    assert list(archive_dir.iterdir()) == []

    # Ensure no SQLite records written
    assert db_mgr.get_history() == []
