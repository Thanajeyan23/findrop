"""Tests for Phase 2: Gmail integration and attachment processing pipeline.

All tests use mocks and isolated temporary directories; no live Gmail account required.
"""

from __future__ import annotations

import base64
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock
import pytest
import yaml

from app.config_manager import ConfigManager
from app.date_utils import get_received_date, parse_gmail_received_datetime
from app.db import DatabaseManager
from app.email_processor import EmailProcessor, resolve_collision_filename, sanitize_filename
from app.financial_year import get_financial_year
from app.folder_manager import FolderManager
from app.gmail_client import (
    GmailAuthenticationError,
    GmailClient,
    GmailClientError,
    GmailDownloadError,
)
from app.models import EmailAttachment


def make_mock_message_data(
    message_id: str,
    internal_date_ms: int,
    attachment_items: list[dict[str, str]],
) -> dict:
    """Helper to construct a mock Gmail API message dictionary structure."""
    parts = []
    for item in attachment_items:
        filename = item["filename"]
        att_id = item.get("att_id", f"att_{filename}")
        parts.append(
            {
                "filename": filename,
                "mimeType": "application/octet-stream",
                "body": {
                    "attachmentId": att_id,
                    "size": 1024,
                },
            }
        )

    return {
        "id": message_id,
        "threadId": f"thread_{message_id}",
        "internalDate": str(internal_date_ms),
        "payload": {
            "parts": parts,
        },
    }


@pytest.fixture
def test_env(tmp_path: Path):
    """Sets up an isolated configuration, folder manager, and SQLite database for testing."""
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir()

    db_file = tmp_path / "archiver.db"

    cfg_file = tmp_path / "config.yaml"
    cfg_data = {
        "archive_root": str(archive_dir),
        "timezone": "Asia/Kolkata",
        "financial_year": {"start_month": 4, "start_day": 1, "end_month": 3, "end_day": 31},
        "automation": {"enabled": True},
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
    # Default dummy download returns binary bytes
    mock_client.download_attachment_bytes.return_value = b"MOCK_EXCEL_BINARY_DATA"

    return {
        "tmp_path": tmp_path,
        "archive_dir": archive_dir,
        "db_mgr": db_mgr,
        "cfg_mgr": cfg_mgr,
        "fld_mgr": fld_mgr,
        "gmail_client": mock_client,
    }


# ==============================================================================
# TESTS 1 - 6: Attachment Extension Filtering
# ==============================================================================


def test_xlsx_attachment_accepted() -> None:
    """Test 1: .xlsx attachment is accepted."""
    msg = make_mock_message_data("msg1", 1700000000000, [{"filename": "Financial_Report.xlsx"}])
    atts = GmailClient.extract_xlsx_attachments(msg)
    assert len(atts) == 1
    assert atts[0].filename == "Financial_Report.xlsx"


def test_XLSX_uppercase_attachment_accepted() -> None:
    """Test 2: .XLSX uppercase attachment is accepted (case-insensitive)."""
    msg = make_mock_message_data("msg2", 1700000000000, [{"filename": "AUDIT_DATA.XLSX"}])
    atts = GmailClient.extract_xlsx_attachments(msg)
    assert len(atts) == 1
    assert atts[0].filename == "AUDIT_DATA.XLSX"


def test_xls_rejected() -> None:
    """Test 3: Legacy .xls attachment is rejected."""
    msg = make_mock_message_data("msg3", 1700000000000, [{"filename": "Old_Spreadsheet.xls"}])
    atts = GmailClient.extract_xlsx_attachments(msg)
    assert len(atts) == 0


def test_xlsm_rejected() -> None:
    """Test 4: Macro-enabled .xlsm attachment is rejected."""
    msg = make_mock_message_data("msg4", 1700000000000, [{"filename": "Macro_Book.xlsm"}])
    atts = GmailClient.extract_xlsx_attachments(msg)
    assert len(atts) == 0


def test_xlsb_rejected() -> None:
    """Test 5: Binary .xlsb attachment is rejected."""
    msg = make_mock_message_data("msg5", 1700000000000, [{"filename": "Binary_Data.xlsb"}])
    atts = GmailClient.extract_xlsx_attachments(msg)
    assert len(atts) == 0


def test_pdf_rejected() -> None:
    """Test 6: PDF attachment is rejected."""
    msg = make_mock_message_data("msg6", 1700000000000, [{"filename": "Invoice.pdf"}])
    atts = GmailClient.extract_xlsx_attachments(msg)
    assert len(atts) == 0


# ==============================================================================
# TESTS 7 - 9: Message Attachment Variations
# ==============================================================================


def test_email_with_no_attachments_ignored() -> None:
    """Test 7: Email with no attachments is ignored."""
    msg = {"id": "msg_empty", "internalDate": "1700000000000", "payload": {"parts": []}}
    atts = GmailClient.extract_xlsx_attachments(msg)
    assert len(atts) == 0


def test_email_with_mixed_attachments_processes_only_xlsx() -> None:
    """Test 8: Email with mixed attachments extracts ONLY the .xlsx files."""
    msg = make_mock_message_data(
        "msg_mixed",
        1700000000000,
        [
            {"filename": "Statement.pdf"},
            {"filename": "Summary.xlsx"},
            {"filename": "Notes.docx"},
            {"filename": "Data.XLSX"},
            {"filename": "Archive.zip"},
        ],
    )
    atts = GmailClient.extract_xlsx_attachments(msg)
    assert len(atts) == 2
    filenames = {a.filename for a in atts}
    assert filenames == {"Summary.xlsx", "Data.XLSX"}


def test_email_with_multiple_xlsx_processes_all(test_env: dict) -> None:
    """Test 9: Email with multiple .xlsx files processes and saves all of them."""
    proc = EmailProcessor(
        config_manager=test_env["cfg_mgr"],
        folder_manager=test_env["fld_mgr"],
        db_manager=test_env["db_mgr"],
        gmail_client=test_env["gmail_client"],
    )

    # 1791331200000 ms is 2026-10-07 00:00:00 UTC
    msg = make_mock_message_data(
        "msg_multi",
        1791331200000,
        [{"filename": "Book1.xlsx"}, {"filename": "Book2.xlsx"}],
    )
    test_env["gmail_client"].search_messages.return_value = ["msg_multi"]
    test_env["gmail_client"].get_message_metadata.return_value = msg

    summary = proc.run_cycle()
    assert summary.qualifying_emails == 1
    assert summary.attachments_found == 2
    assert summary.attachments_saved == 2

    # Verify both files exist in destination
    archive_dir = test_env["archive_dir"]
    dest_folder = archive_dir / "FY 2026-27" / "October" / "07-Oct-2026"
    assert (dest_folder / "Book1.xlsx").exists()
    assert (dest_folder / "Book2.xlsx").exists()


# ==============================================================================
# TESTS 10 - 13: Received Date & Timezone Conversion
# ==============================================================================


def test_received_timestamp_conversion_to_asia_kolkata() -> None:
    """Test 10: Received timestamp conversion to Asia/Kolkata (+05:30).

    Example from prompt:
        2026-10-07T18:30:00Z UTC -> 2026-10-08 00:00:00 Asia/Kolkata (+05:30)
        Date should be 08-Oct-2026.
    """
    dt_utc = datetime(2026, 10, 7, 18, 30, 0, tzinfo=timezone.utc)
    internal_ms = int(dt_utc.timestamp() * 1000)

    local_dt = parse_gmail_received_datetime(internal_ms, target_timezone="Asia/Kolkata")
    assert local_dt.day == 8
    assert local_dt.month == 10
    assert local_dt.year == 2026

    cal_date = get_received_date(internal_ms, target_timezone="Asia/Kolkata")
    assert cal_date == date(2026, 10, 8)


def test_email_received_on_march_31_maps_to_old_fy() -> None:
    """Test 11: Email received on 31-Mar-2027 maps to FY 2026-27."""
    dt_utc = datetime(2027, 3, 31, 10, 0, 0, tzinfo=timezone.utc)
    internal_ms = int(dt_utc.timestamp() * 1000)

    cal_date = get_received_date(internal_ms, target_timezone="Asia/Kolkata")
    assert cal_date == date(2027, 3, 31)

    fy_info = get_financial_year(cal_date)
    assert fy_info.label == "FY 2026-27"


def test_email_received_on_april_1_maps_to_new_fy() -> None:
    """Test 12: Email received on 01-Apr-2027 maps to FY 2027-28."""
    dt_utc = datetime(2027, 4, 1, 6, 0, 0, tzinfo=timezone.utc)
    internal_ms = int(dt_utc.timestamp() * 1000)

    cal_date = get_received_date(internal_ms, target_timezone="Asia/Kolkata")
    assert cal_date == date(2027, 4, 1)

    fy_info = get_financial_year(cal_date)
    assert fy_info.label == "FY 2027-28"


def test_correct_month_and_date_folder_selected(test_env: dict) -> None:
    """Test 13: Destination folder matches the received date in local timezone."""
    proc = EmailProcessor(
        config_manager=test_env["cfg_mgr"],
        folder_manager=test_env["fld_mgr"],
        db_manager=test_env["db_mgr"],
        gmail_client=test_env["gmail_client"],
    )

    # 2026-10-07 18:30:00 UTC -> 2026-10-08 in Asia/Kolkata
    dt_utc = datetime(2026, 10, 7, 18, 30, 0, tzinfo=timezone.utc)
    ms = int(dt_utc.timestamp() * 1000)

    msg = make_mock_message_data("msg_tz", ms, [{"filename": "Report.xlsx"}])
    test_env["gmail_client"].search_messages.return_value = ["msg_tz"]
    test_env["gmail_client"].get_message_metadata.return_value = msg

    summary = proc.run_cycle()
    assert summary.attachments_saved == 1

    # Should be saved under 08-Oct-2026 because of the +05:30 conversion
    expected_path = test_env["archive_dir"] / "FY 2026-27" / "October" / "08-Oct-2026" / "Report.xlsx"
    assert expected_path.exists()


# ==============================================================================
# TESTS 14 - 15: Duplicate & Collision Handling
# ==============================================================================


def test_duplicate_gmail_attachment_not_processed_twice(test_env: dict) -> None:
    """Test 14: The same Gmail attachment is not re-downloaded or re-processed on subsequent cycles."""
    proc = EmailProcessor(
        config_manager=test_env["cfg_mgr"],
        folder_manager=test_env["fld_mgr"],
        db_manager=test_env["db_mgr"],
        gmail_client=test_env["gmail_client"],
    )

    dt_utc = datetime(2026, 10, 7, 5, 0, 0, tzinfo=timezone.utc)
    ms = int(dt_utc.timestamp() * 1000)
    msg = make_mock_message_data("msg_dup", ms, [{"filename": "Monthly.xlsx", "att_id": "att_dup_1"}])

    test_env["gmail_client"].search_messages.return_value = ["msg_dup"]
    test_env["gmail_client"].get_message_metadata.return_value = msg

    # Cycle 1: First download
    sum1 = proc.run_cycle()
    assert sum1.attachments_saved == 1
    assert sum1.attachments_skipped_duplicate == 0

    # Cycle 2: Same email encountered again
    sum2 = proc.run_cycle()
    assert sum2.attachments_saved == 0
    assert sum2.attachments_skipped_duplicate == 1


def test_duplicate_filename_does_not_overwrite(tmp_path: Path) -> None:
    """Test 15: Duplicate filename in the same date folder uses collision resolution without overwriting."""
    dest_dir = tmp_path / "date_folder"
    dest_dir.mkdir()

    # Pre-existing Report.xlsx
    original_file = dest_dir / "Report.xlsx"
    original_file.write_text("ORIGINAL_FILE_CONTENT", encoding="utf-8")

    # Resolve next collision
    c1 = resolve_collision_filename(dest_dir, "Report.xlsx")
    assert c1.name == "Report (1).xlsx"
    c1.write_text("SECOND_FILE_CONTENT", encoding="utf-8")

    # Resolve third collision
    c2 = resolve_collision_filename(dest_dir, "Report.xlsx")
    assert c2.name == "Report (2).xlsx"

    # Verify original file untouched
    assert original_file.read_text(encoding="utf-8") == "ORIGINAL_FILE_CONTENT"


# ==============================================================================
# TESTS 16 - 17: Automation State Integration
# ==============================================================================


def test_automation_disabled_prevents_gmail_processing(test_env: dict) -> None:
    """Test 16: When automation is disabled, Gmail processing does not run."""
    # Disable automation
    test_env["cfg_mgr"].stop_automation()

    proc = EmailProcessor(
        config_manager=test_env["cfg_mgr"],
        folder_manager=test_env["fld_mgr"],
        db_manager=test_env["db_mgr"],
        gmail_client=test_env["gmail_client"],
    )

    summary = proc.run_cycle()
    assert summary.automation_enabled is False
    assert summary.messages_scanned == 0
    # Search should never even be called
    test_env["gmail_client"].search_messages.assert_not_called()


def test_automation_enabled_permits_processing(test_env: dict) -> None:
    """Test 17: When automation is enabled, Gmail processing runs."""
    test_env["cfg_mgr"].start_automation()

    proc = EmailProcessor(
        config_manager=test_env["cfg_mgr"],
        folder_manager=test_env["fld_mgr"],
        db_manager=test_env["db_mgr"],
        gmail_client=test_env["gmail_client"],
    )

    test_env["gmail_client"].search_messages.return_value = []
    summary = proc.run_cycle()
    assert summary.automation_enabled is True
    test_env["gmail_client"].search_messages.assert_called_once()


# ==============================================================================
# TESTS 18 - 20: Error Handling & SQLite History Persistence
# ==============================================================================


def test_gmail_api_failure_handled_without_crashing(test_env: dict) -> None:
    """Test 18: Gmail API query failure is handled gracefully without crashing the application."""
    test_env["gmail_client"].search_messages.side_effect = GmailClientError("Simulated Network Timeout")

    proc = EmailProcessor(
        config_manager=test_env["cfg_mgr"],
        folder_manager=test_env["fld_mgr"],
        db_manager=test_env["db_mgr"],
        gmail_client=test_env["gmail_client"],
    )

    summary = proc.run_cycle()
    assert len(summary.errors) == 1
    assert "Simulated Network Timeout" in summary.errors[0]
    assert summary.attachments_saved == 0


def test_attachment_download_failure_logged_and_continues(test_env: dict) -> None:
    """Test 19: Attachment download failure is logged and does not halt subsequent files."""
    test_env["gmail_client"].search_messages.return_value = ["msg_fail"]

    dt_utc = datetime(2026, 10, 7, 5, 0, 0, tzinfo=timezone.utc)
    ms = int(dt_utc.timestamp() * 1000)
    msg = make_mock_message_data(
        "msg_fail",
        ms,
        [
            {"filename": "BadFile.xlsx", "att_id": "bad_att"},
            {"filename": "GoodFile.xlsx", "att_id": "good_att"},
        ],
    )
    test_env["gmail_client"].get_message_metadata.return_value = msg

    # Side effect: first attachment download raises error, second succeeds
    def mock_download(message_id: str, attachment_id: str) -> bytes:
        if attachment_id == "bad_att":
            raise GmailDownloadError("Corrupted attachment payload from Gmail")
        return b"GOOD_ATTACHMENT_BYTES"

    test_env["gmail_client"].download_attachment_bytes.side_effect = mock_download

    proc = EmailProcessor(
        config_manager=test_env["cfg_mgr"],
        folder_manager=test_env["fld_mgr"],
        db_manager=test_env["db_mgr"],
        gmail_client=test_env["gmail_client"],
    )

    summary = proc.run_cycle()
    assert summary.attachments_failed == 1
    assert summary.attachments_saved == 1
    assert summary.attachments_found == 2

    # Verify GoodFile was saved
    good_file = test_env["archive_dir"] / "FY 2026-27" / "October" / "07-Oct-2026" / "GoodFile.xlsx"
    assert good_file.exists()


def test_processing_history_persists_in_sqlite(test_env: dict) -> None:
    """Test 20: Processing history persists accurately in SQLite."""
    db: DatabaseManager = test_env["db_mgr"]

    # Record sample history
    db.record_success(
        message_id="msg_sql_1",
        attachment_id="att_sql_1",
        filename="Sales.xlsx",
        received_datetime="2026-10-07T10:00:00+05:30",
        destination_path="data/archive/FY 2026-27/October/07-Oct-2026/Sales.xlsx",
    )

    assert db.is_attachment_processed("msg_sql_1", "att_sql_1") is True
    assert db.is_attachment_processed("msg_sql_1", "different_att") is False

    history = db.get_history()
    assert len(history) == 1
    rec = history[0]
    assert rec.message_id == "msg_sql_1"
    assert rec.filename == "Sales.xlsx"
    assert rec.status == "SUCCESS"


def test_sanitize_filename_traversal_and_invalid_chars() -> None:
    """Test 21: sanitize_filename strips path traversal and invalid characters."""
    # Path traversal should be stripped
    assert sanitize_filename("../../secret.xlsx") == "secret.xlsx"
    assert sanitize_filename("folder/nested/report.xlsx") == "report.xlsx"
    assert sanitize_filename("C:\\Windows\\system32\\calc.xlsx") == "calc.xlsx"

    # Illegal filesystem characters on Windows (<>:"/\|?*) should become underscores
    assert sanitize_filename('Report: "Final" <2026>?.xlsx') == "Report_ _Final_ _2026__.xlsx"

    # Trailing dots/spaces stripped
    assert sanitize_filename("Quarterly.xlsx. ") == "Quarterly.xlsx"

    # Empty fallback
    assert sanitize_filename("") == "attachment.xlsx"


def test_database_get_counts(test_env: dict) -> None:
    """Test 22: DatabaseManager get_counts accurately aggregates status totals."""
    db: DatabaseManager = test_env["db_mgr"]
    assert db.get_counts() == (0, 0)

    db.record_success("m1", "a1", "F1.xlsx", "2026-10-07T10:00:00", "path1")
    db.record_success("m2", "a2", "F2.xlsx", "2026-10-07T10:00:00", "path2")
    db.record_failure("m3", "a3", "F3.xlsx", "2026-10-07T10:00:00", "err")

    assert db.get_counts() == (2, 1)


def test_gmail_auth_error_propagates_from_processor(test_env: dict) -> None:
    """Test 23: GmailAuthenticationError propagates from run_cycle to allow outer handlers to catch it."""
    test_env["gmail_client"].search_messages.side_effect = GmailAuthenticationError("Credentials file missing")

    proc = EmailProcessor(
        config_manager=test_env["cfg_mgr"],
        folder_manager=test_env["fld_mgr"],
        db_manager=test_env["db_mgr"],
        gmail_client=test_env["gmail_client"],
    )

    with pytest.raises(GmailAuthenticationError) as exc_info:
        proc.run_cycle()

    assert "Credentials file missing" in str(exc_info.value)

