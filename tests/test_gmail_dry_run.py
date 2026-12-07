"""Tests for safe Gmail Dry-Run / Preview Mode.

Verifies:
    1. Financial year date bounds in Gmail search query (inclusive start date, exclusive end boundary).
    2. March 31 / April 1 boundary transitions across financial years.
    3. Timezone conversion from UTC epoch timestamps to Asia/Kolkata dates.
    4. Duplicate detection via SQLite database lookup without recording new entries.
    5. Absence of attachment downloads, file writes, directory creation, or database modifications.
    6. Limitation reporting when Gmail search results reach max_results / pagination.
    7. CLI execution (--dry-run and --preview) without starting background worker or changing automation state.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch
import pytest
import yaml

from app.config_manager import ConfigManager
from app.db import DatabaseManager
from app.email_processor import (
    EmailProcessor,
    build_gmail_fy_search_query,
    run_gmail_preview_cycle,
)
from app.folder_manager import FolderManager
from app.gmail_client import GmailClient
from app.main import main, reset_components, run_preview_command
from app.models import EmailAttachment, PreviewCycleSummary


@pytest.fixture(autouse=True)
def clean_globals():
    """Reset cached global component instances before and after tests."""
    reset_components()
    yield
    reset_components()


@pytest.fixture
def dry_run_env(tmp_path: Path):
    """Set up an isolated configuration, database, and archive directory for preview tests."""
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir()
    db_file = tmp_path / "archiver.db"
    cred_file = tmp_path / "credentials.json"
    cred_file.write_text('{"installed": {"client_id": "test", "client_secret": "test"}}', encoding="utf-8")
    token_file = tmp_path / "token.json"
    token_file.write_text('{"token": "mock_token"}', encoding="utf-8")

    cfg_file = tmp_path / "config.yaml"
    cfg_data = {
        "archive_root": str(archive_dir),
        "timezone": "Asia/Kolkata",
        "financial_year": {"start_month": 4, "start_day": 1, "end_month": 3, "end_day": 31},
        "automation": {
            "enabled": False,
            "polling_interval_seconds": 60,
        },
        "web": {
            "host": "127.0.0.1",
            "port": 8000,
        },
        "gmail": {
            "enabled": True,
            "credentials_file": str(cred_file),
            "token_file": str(token_file),
            "query": "has:attachment filename:xlsx",
            "max_results": 50,
        },
        "database": {"db_path": str(db_file)},
    }
    cfg_file.write_text(yaml.safe_dump(cfg_data), encoding="utf-8")

    cfg_mgr = ConfigManager(config_path=cfg_file)
    fld_mgr = FolderManager(archive_root=archive_dir)
    db_mgr = DatabaseManager(db_path=db_file)

    mock_gmail = MagicMock(spec=GmailClient)
    mock_gmail.credentials_file = cred_file
    mock_gmail.token_file = token_file

    return {
        "tmp_path": tmp_path,
        "archive_dir": archive_dir,
        "db_file": db_file,
        "cfg_file": cfg_file,
        "cfg_mgr": cfg_mgr,
        "fld_mgr": fld_mgr,
        "db_mgr": db_mgr,
        "mock_gmail": mock_gmail,
    }


def make_preview_message(
    message_id: str,
    internal_date_ms: int,
    filename: str = "Report.xlsx",
    size_bytes: int = 15000,
    subject: str = "Test Subject",
    sender: str = "sender@example.com",
) -> dict:
    """Helper to create a realistic Gmail message dictionary with headers and attachment."""
    return {
        "id": message_id,
        "internalDate": str(internal_date_ms),
        "payload": {
            "headers": [
                {"name": "Subject", "value": subject},
                {"name": "From", "value": sender},
            ],
            "parts": [
                {
                    "filename": filename,
                    "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    "body": {
                        "attachmentId": f"att_{message_id}",
                        "size": size_bytes,
                    },
                }
            ],
        },
    }


def test_build_gmail_fy_search_query_boundaries():
    """Verify FY date query bounds correctly account for inclusive start and exclusive end."""
    # Date in FY 2026-27: April 1, 2026 to March 31, 2027
    eval_date = date(2026, 10, 9)
    base_query = "has:attachment filename:xlsx"

    bounded_query, fy_info = build_gmail_fy_search_query(base_query, eval_date, "Asia/Kolkata")

    assert fy_info.label == "FY 2026-27"
    assert fy_info.start_date == date(2026, 4, 1)
    assert fy_info.end_date == date(2027, 3, 31)

    # Inclusive start: 1 day before start_date (2026/03/31)
    # Exclusive end: 1 day after end_date (2027/04/01)
    assert "after:2026/03/31" in bounded_query
    assert "before:2027/04/01" in bounded_query
    assert bounded_query.startswith("has:attachment filename:xlsx")


def test_build_gmail_fy_search_query_avoids_duplicate_bounds():
    """Verify that existing after/before tokens in base query are not duplicated."""
    eval_date = date(2026, 10, 9)
    custom_query = "has:attachment filename:xlsx after:2026/05/01"

    bounded_query, _ = build_gmail_fy_search_query(custom_query, eval_date, "Asia/Kolkata")
    assert bounded_query.count("after:") == 1
    assert "before:2027/04/01" in bounded_query


def test_dry_run_march_31_april_1_transition(dry_run_env: dict):
    """Verify March 31 and April 1 emails map to their respective financial years in preview."""
    cfg_mgr = dry_run_env["cfg_mgr"]
    fld_mgr = dry_run_env["fld_mgr"]
    db_mgr = dry_run_env["db_mgr"]
    mock_gmail: MagicMock = dry_run_env["mock_gmail"]

    # 1. Email received on March 31, 2026 23:30 IST (UTC: 2026-03-31 18:00:00) -> 1774980000000 ms
    # Belongs to FY 2025-26
    dt_mar31 = datetime(2026, 3, 31, 18, 0, 0, tzinfo=timezone.utc)
    ms_mar31 = int(dt_mar31.timestamp() * 1000)

    # 2. Email received on April 1, 2026 00:30 IST (UTC: 2026-03-31 19:00:00) -> 1774983600000 ms
    # Belongs to FY 2026-27
    dt_apr1 = datetime(2026, 3, 31, 19, 0, 0, tzinfo=timezone.utc)
    ms_apr1 = int(dt_apr1.timestamp() * 1000)

    mock_gmail.search_messages_with_metadata.return_value = (["msg_mar31", "msg_apr1"], False, 2)
    mock_gmail.get_message_metadata.side_effect = lambda m_id: (
        make_preview_message("msg_mar31", ms_mar31, "March31.xlsx")
        if m_id == "msg_mar31"
        else make_preview_message("msg_apr1", ms_apr1, "April01.xlsx")
    )

    processor = EmailProcessor(cfg_mgr, fld_mgr, db_mgr, mock_gmail)
    summary = processor.run_preview(target_date=date(2026, 4, 1))

    assert len(summary.candidates) == 2

    # March 31 candidate
    cand_mar31 = next(c for c in summary.candidates if c.filename == "March31.xlsx")
    assert cand_mar31.asia_kolkata_date == "31-Mar-2026"
    assert cand_mar31.financial_year == "FY 2025-26"
    assert "FY 2025-26" in str(cand_mar31.intended_archive_path)

    # April 1 candidate
    cand_apr1 = next(c for c in summary.candidates if c.filename == "April01.xlsx")
    assert cand_apr1.asia_kolkata_date == "01-Apr-2026"
    assert cand_apr1.financial_year == "FY 2026-27"
    assert "FY 2026-27" in str(cand_apr1.intended_archive_path)


def test_dry_run_timezone_conversion_utc_to_asia_kolkata(dry_run_env: dict):
    """Verify UTC epoch timestamp is accurately converted to Asia/Kolkata date folder name."""
    cfg_mgr = dry_run_env["cfg_mgr"]
    fld_mgr = dry_run_env["fld_mgr"]
    db_mgr = dry_run_env["db_mgr"]
    mock_gmail: MagicMock = dry_run_env["mock_gmail"]

    # 2026-10-09 20:00:00 UTC = 2026-10-10 01:30:00 IST (+05:30)
    # The local date is 10-Oct-2026, NOT 09-Oct-2026
    dt_utc = datetime(2026, 10, 9, 20, 0, 0, tzinfo=timezone.utc)
    ms_utc = int(dt_utc.timestamp() * 1000)

    mock_gmail.search_messages_with_metadata.return_value = (["msg_tz"], False, 1)
    mock_gmail.get_message_metadata.return_value = make_preview_message("msg_tz", ms_utc, "TzTest.xlsx")

    processor = EmailProcessor(cfg_mgr, fld_mgr, db_mgr, mock_gmail)
    summary = processor.run_preview(target_date=date(2026, 10, 10))

    assert len(summary.candidates) == 1
    cand = summary.candidates[0]
    assert cand.asia_kolkata_date == "10-Oct-2026"
    assert "10-Oct-2026" in str(cand.intended_archive_path)


def test_dry_run_duplicate_detection(dry_run_env: dict):
    """Verify preview accurately identifies already-archived vs new attachments."""
    cfg_mgr = dry_run_env["cfg_mgr"]
    fld_mgr = dry_run_env["fld_mgr"]
    db_mgr: DatabaseManager = dry_run_env["db_mgr"]
    mock_gmail: MagicMock = dry_run_env["mock_gmail"]

    # Record message 1 in the database as already archived
    db_mgr.record_success(
        message_id="msg_existing",
        attachment_id="att_msg_existing",
        filename="Existing.xlsx",
        received_datetime="2026-10-09T10:00:00",
        destination_path=str(dry_run_env["archive_dir"] / "dummy.xlsx"),
    )

    dt_now = datetime(2026, 10, 9, 10, 0, 0, tzinfo=timezone.utc)
    ms_now = int(dt_now.timestamp() * 1000)

    mock_gmail.search_messages_with_metadata.return_value = (["msg_existing", "msg_new"], False, 2)
    mock_gmail.get_message_metadata.side_effect = lambda m_id: (
        make_preview_message("msg_existing", ms_now, "Existing.xlsx")
        if m_id == "msg_existing"
        else make_preview_message("msg_new", ms_now, "NewReport.xlsx")
    )

    processor = EmailProcessor(cfg_mgr, fld_mgr, db_mgr, mock_gmail)
    summary = processor.run_preview(target_date=date(2026, 10, 9))

    assert summary.new_attachments == 1
    assert summary.duplicate_attachments == 1

    cand_existing = next(c for c in summary.candidates if c.message_id == "msg_existing")
    assert cand_existing.is_duplicate is True

    cand_new = next(c for c in summary.candidates if c.message_id == "msg_new")
    assert cand_new.is_duplicate is False


def test_dry_run_no_downloads_no_archive_writes_no_db_writes(dry_run_env: dict):
    """Verify dry-run strictly avoids downloads, file writes, and database mutations."""
    cfg_mgr = dry_run_env["cfg_mgr"]
    fld_mgr = dry_run_env["fld_mgr"]
    db_mgr: DatabaseManager = dry_run_env["db_mgr"]
    mock_gmail: MagicMock = dry_run_env["mock_gmail"]
    archive_dir: Path = dry_run_env["archive_dir"]

    dt_now = datetime(2026, 10, 9, 10, 0, 0, tzinfo=timezone.utc)
    ms_now = int(dt_now.timestamp() * 1000)

    mock_gmail.search_messages_with_metadata.return_value = (["msg_1"], False, 1)
    mock_gmail.get_message_metadata.return_value = make_preview_message("msg_1", ms_now, "SafePreview.xlsx")

    with patch.object(db_mgr, "record_success") as mock_record_success, \
         patch.object(db_mgr, "record_failure") as mock_record_failure:

        processor = EmailProcessor(cfg_mgr, fld_mgr, db_mgr, mock_gmail)
        summary = processor.run_preview(target_date=date(2026, 10, 9))

        # 1. No downloads from Gmail
        mock_gmail.download_attachment_bytes.assert_not_called()

        # 2. No database write calls
        mock_record_success.assert_not_called()
        mock_record_failure.assert_not_called()

        # 3. No folders or files created on disk
        assert list(archive_dir.iterdir()) == []


def test_dry_run_max_results_and_pagination_limitation_reported(dry_run_env: dict):
    """Verify that limitation notices are generated when max-results limit is hit."""
    cfg_mgr = dry_run_env["cfg_mgr"]
    fld_mgr = dry_run_env["fld_mgr"]
    db_mgr = dry_run_env["db_mgr"]
    mock_gmail: MagicMock = dry_run_env["mock_gmail"]

    # Simulate 50 messages with has_next_page=True
    msg_ids = [f"msg_{i}" for i in range(50)]
    mock_gmail.search_messages_with_metadata.return_value = (msg_ids, True, 120)
    mock_gmail.get_message_metadata.return_value = make_preview_message("msg_0", 1774980000000, "Sample.xlsx")

    processor = EmailProcessor(cfg_mgr, fld_mgr, db_mgr, mock_gmail)
    summary = processor.run_preview(target_date=date(2026, 10, 9))

    assert summary.limitation_notice is not None
    assert "max-results limit (50) was reached" in summary.limitation_notice
    assert "pagination" in summary.limitation_notice


def test_cli_dry_run_command_execution(dry_run_env: dict, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture):
    """Verify CLI --dry-run prints report and does not trigger archiver cycle or background worker."""
    cfg_file = dry_run_env["cfg_file"]
    mock_gmail = dry_run_env["mock_gmail"]
    archive_dir = dry_run_env["archive_dir"]

    dt_now = datetime(2026, 10, 9, 10, 0, 0, tzinfo=timezone.utc)
    ms_now = int(dt_now.timestamp() * 1000)
    mock_gmail.search_messages_with_metadata.return_value = (["msg_cli"], False, 1)
    mock_gmail.get_message_metadata.return_value = make_preview_message(
        "msg_cli", ms_now, "PreviewDoc.xlsx", size_bytes=24500, subject="Q3 Numbers", sender="finance@acme.com"
    )

    monkeypatch.setattr("app.main.get_gmail_client", lambda *args, **kwargs: mock_gmail)

    with patch("app.main.run_archiver_cycle") as mock_run_cycle, \
         patch("app.service.run_service") as mock_service:

        main(["--dry-run", "--config", str(cfg_file)])

        mock_run_cycle.assert_not_called()
        mock_service.assert_not_called()

    captured = capsys.readouterr()
    assert "GMAIL ATTACHMENT PROCESSING PREVIEW (DRY-RUN)" in captured.out
    assert "PreviewDoc.xlsx" in captured.out
    assert "Q3 Numbers" in captured.out
    assert "finance@acme.com" in captured.out
    assert "[NEW - ELIGIBLE FOR ARCHIVE]" in captured.out
    assert "OPERATION MODE         : READ-ONLY" in captured.out.upper()

    # Verify no archive folders were created on disk
    assert list(archive_dir.iterdir()) == []

    # Verify automation.enabled in config.yaml remains False
    raw_cfg = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
    assert raw_cfg["automation"]["enabled"] is False


def test_cli_preview_alias_command_execution(dry_run_env: dict, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture):
    """Verify --preview works as alias for --dry-run."""
    cfg_file = dry_run_env["cfg_file"]
    mock_gmail = dry_run_env["mock_gmail"]

    mock_gmail.search_messages_with_metadata.return_value = ([], False, 0)
    monkeypatch.setattr("app.main.get_gmail_client", lambda *args, **kwargs: mock_gmail)

    with patch("app.main.run_archiver_cycle") as mock_run_cycle:
        main(["--preview", "--config", str(cfg_file)])
        mock_run_cycle.assert_not_called()

    captured = capsys.readouterr()
    assert "GMAIL ATTACHMENT PROCESSING PREVIEW (DRY-RUN)" in captured.out
