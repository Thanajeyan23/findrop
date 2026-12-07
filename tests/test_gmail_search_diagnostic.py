"""Tests for safe Gmail Search Query Diagnostic (--diag-search / --search-diag).

Verifies:
    1. Pagination handling and diagnostic limit enforcement in diagnostic_search_messages.
    2. Comparison between unbounded query and FY-bounded query.
    3. Dynamic derivation of financial-year query bounds based on configurable date.
    4. Strict read-only safety: no downloads, no disk writes, no database writes.
    5. Reporting of message counts, result estimates, and additional pages indicators.
    6. CLI execution (--diag-search and alias --search-diag) with --diag-limit.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch
import pytest
import yaml

from app.config_manager import ConfigManager
from app.db import DatabaseManager
from app.folder_manager import FolderManager
from app.gmail_client import GmailClient
from app.main import main, reset_components, run_diagnostic_search_command


@pytest.fixture(autouse=True)
def clean_globals():
    """Ensure global singletons are reset before and after tests."""
    reset_components()
    yield
    reset_components()


@pytest.fixture
def diag_test_env(tmp_path: Path):
    """Set up isolated configuration and components for diagnostic search testing."""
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


def test_diagnostic_search_messages_single_page(diag_test_env: dict):
    """Verify diagnostic_search_messages handles single-page responses."""
    mock_service = MagicMock()
    mock_messages_resource = MagicMock()
    mock_list_call = MagicMock()

    mock_list_call.execute.return_value = {
        "messages": [{"id": f"msg_{i}"} for i in range(5)],
        "resultSizeEstimate": 5,
    }
    mock_messages_resource.list.return_value = mock_list_call
    mock_service.users.return_value.messages.return_value = mock_messages_resource

    client = GmailClient(
        credentials_file=diag_test_env["tmp_path"] / "cred.json",
        token_file=diag_test_env["tmp_path"] / "token.json",
        service=mock_service,
    )

    res = client.diagnostic_search_messages("has:attachment filename:xlsx", max_total=50)

    assert res["count"] == 5
    assert len(res["message_ids"]) == 5
    assert res["has_more"] is False
    assert res["pages_fetched"] == 1
    assert res["result_size_estimate"] == 5


def test_diagnostic_search_messages_multi_page_pagination(diag_test_env: dict):
    """Verify pagination across multiple pages until all matching results are retrieved."""
    mock_service = MagicMock()
    mock_messages_resource = MagicMock()

    # Page 1 returns 3 messages and nextPageToken
    page1_call = MagicMock()
    page1_call.execute.return_value = {
        "messages": [{"id": "m1"}, {"id": "m2"}, {"id": "m3"}],
        "nextPageToken": "token_page_2",
        "resultSizeEstimate": 5,
    }

    # Page 2 returns 2 messages and no nextPageToken
    page2_call = MagicMock()
    page2_call.execute.return_value = {
        "messages": [{"id": "m4"}, {"id": "m5"}],
    }

    mock_messages_resource.list.side_effect = [page1_call, page2_call]
    mock_service.users.return_value.messages.return_value = mock_messages_resource

    client = GmailClient(
        credentials_file=diag_test_env["tmp_path"] / "cred.json",
        token_file=diag_test_env["tmp_path"] / "token.json",
        service=mock_service,
    )

    res = client.diagnostic_search_messages("has:attachment filename:xlsx", max_total=50, page_size=3)

    assert res["count"] == 5
    assert res["message_ids"] == ["m1", "m2", "m3", "m4", "m5"]
    assert res["has_more"] is False
    assert res["pages_fetched"] == 2


def test_diagnostic_search_messages_respects_max_total_limit(diag_test_env: dict):
    """Verify search stops fetching when max_total is reached and sets has_more to True."""
    mock_service = MagicMock()
    mock_messages_resource = MagicMock()

    page1_call = MagicMock()
    page1_call.execute.return_value = {
        "messages": [{"id": f"msg_{i}"} for i in range(10)],
        "nextPageToken": "more_exist",
        "resultSizeEstimate": 25,
    }
    mock_messages_resource.list.return_value = page1_call
    mock_service.users.return_value.messages.return_value = mock_messages_resource

    client = GmailClient(
        credentials_file=diag_test_env["tmp_path"] / "cred.json",
        token_file=diag_test_env["tmp_path"] / "token.json",
        service=mock_service,
    )

    res = client.diagnostic_search_messages("has:attachment filename:xlsx", max_total=10)

    assert res["count"] == 10
    assert res["has_more"] is True
    assert res["pages_fetched"] == 1


def test_run_diagnostic_search_command_compares_both_queries(diag_test_env: dict, capsys: pytest.CaptureFixture):
    """Verify run_diagnostic_search_command executes and compares both unbounded and bounded queries."""
    cfg_mgr = diag_test_env["cfg_mgr"]
    mock_gmail: MagicMock = diag_test_env["mock_gmail"]

    # Mock query 1 (unbounded) -> 12 messages
    mock_gmail.diagnostic_search_messages.side_effect = [
        {
            "query": "has:attachment filename:xlsx",
            "message_ids": [f"m_{i}" for i in range(12)],
            "count": 12,
            "has_more": False,
            "pages_fetched": 1,
            "result_size_estimate": 12,
        },
        # Mock query 2 (FY bounded) -> 8 messages
        {
            "query": "has:attachment filename:xlsx after:2026/03/31 before:2027/04/01",
            "message_ids": [f"m_{i}" for i in range(8)],
            "count": 8,
            "has_more": False,
            "pages_fetched": 1,
            "result_size_estimate": 8,
        },
    ]

    res = run_diagnostic_search_command(
        config_manager=cfg_mgr,
        gmail_client=mock_gmail,
        target_date=date(2026, 10, 9),
        max_diagnostic_limit=50,
    )

    assert res is not None
    assert res["unbounded"]["count"] == 12
    assert res["fy_bounded"]["count"] == 8
    assert "after:2026/03/31 before:2027/04/01" in res["fy_bounded"]["query"]

    captured = capsys.readouterr()
    assert "GMAIL SEARCH QUERY DIAGNOSTIC" in captured.out
    assert "[QUERY 1 - UNBOUNDED / ALL DATES]" in captured.out
    assert "[QUERY 2 - FY-BOUNDED / FY 2026-27]" in captured.out
    assert "Total In Inbox (All Dates)    : 12 message ID(s)" in captured.out
    assert "Within Target FY 2026-27         : 8 message ID(s)" in captured.out
    assert "Difference (Outside Bounds)   : 4 message ID(s) filtered out" in captured.out


def test_run_diagnostic_search_command_date_configurable(diag_test_env: dict):
    """Verify date range is configurable and dynamically derives target financial year."""
    cfg_mgr = diag_test_env["cfg_mgr"]
    mock_gmail: MagicMock = diag_test_env["mock_gmail"]

    mock_gmail.diagnostic_search_messages.side_effect = lambda query, **kwargs: {
        "query": query,
        "message_ids": [],
        "count": 0,
        "has_more": False,
        "pages_fetched": 1,
        "result_size_estimate": 0,
    }

    # Evaluate May 1, 2025 -> FY 2025-26 (2025-04-01 to 2026-03-31)
    res = run_diagnostic_search_command(
        config_manager=cfg_mgr,
        gmail_client=mock_gmail,
        target_date=date(2025, 5, 1),
    )

    assert res["fy_info"].label == "FY 2025-26"
    assert "after:2025/03/31 before:2026/04/01" in res["fy_bounded"]["query"]


def test_diagnostic_search_no_downloads_no_archive_no_db_modifications(diag_test_env: dict):
    """Verify diagnostic search never downloads attachments, writes files, or touches DB."""
    cfg_mgr = diag_test_env["cfg_mgr"]
    mock_gmail: MagicMock = diag_test_env["mock_gmail"]
    db_mgr: DatabaseManager = diag_test_env["db_mgr"]
    archive_dir: Path = diag_test_env["archive_dir"]

    mock_gmail.diagnostic_search_messages.return_value = {
        "query": "test",
        "message_ids": ["m1", "m2"],
        "count": 2,
        "has_more": False,
        "pages_fetched": 1,
        "result_size_estimate": 2,
    }

    with patch.object(db_mgr, "record_success") as mock_rec_success, \
         patch.object(db_mgr, "record_failure") as mock_rec_failure:

        run_diagnostic_search_command(
            config_manager=cfg_mgr,
            gmail_client=mock_gmail,
            target_date=date(2026, 10, 9),
        )

        # 1. No downloads
        mock_gmail.download_attachment_bytes.assert_not_called()
        # 2. No DB writes
        mock_rec_success.assert_not_called()
        mock_rec_failure.assert_not_called()
        # 3. No files created
        assert list(archive_dir.iterdir()) == []


def test_cli_diag_search_command_execution(diag_test_env: dict, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture):
    """Verify CLI --diag-search runs comparison and skips worker and processing cycle."""
    cfg_file = diag_test_env["cfg_file"]
    mock_gmail = diag_test_env["mock_gmail"]

    mock_gmail.diagnostic_search_messages.return_value = {
        "query": "test",
        "message_ids": ["msg_diag_1"],
        "count": 1,
        "has_more": False,
        "pages_fetched": 1,
        "result_size_estimate": 1,
    }
    monkeypatch.setattr("app.main.get_gmail_client", lambda *args, **kwargs: mock_gmail)

    with patch("app.main.run_archiver_cycle") as mock_run_cycle, \
         patch("app.service.run_service") as mock_service:

        main(["--diag-search", "--config", str(cfg_file), "--diag-limit", "25"])

        mock_run_cycle.assert_not_called()
        mock_service.assert_not_called()

    captured = capsys.readouterr()
    assert "GMAIL SEARCH QUERY DIAGNOSTIC" in captured.out
    assert "Diagnostic Scan Limit  : 25 message IDs max per query" in captured.out

    # Verify automation state in config remains False
    raw_cfg = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
    assert raw_cfg["automation"]["enabled"] is False


def test_cli_search_diag_alias_command_execution(diag_test_env: dict, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture):
    """Verify --search-diag works as alias for --diag-search."""
    cfg_file = diag_test_env["cfg_file"]
    mock_gmail = diag_test_env["mock_gmail"]

    mock_gmail.diagnostic_search_messages.return_value = {
        "query": "test",
        "message_ids": [],
        "count": 0,
        "has_more": False,
        "pages_fetched": 1,
        "result_size_estimate": 0,
    }
    monkeypatch.setattr("app.main.get_gmail_client", lambda *args, **kwargs: mock_gmail)

    with patch("app.main.run_archiver_cycle") as mock_run_cycle:
        main(["--search-diag", "--config", str(cfg_file)])
        mock_run_cycle.assert_not_called()

    captured = capsys.readouterr()
    assert "GMAIL SEARCH QUERY DIAGNOSTIC" in captured.out
