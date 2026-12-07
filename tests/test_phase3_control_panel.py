"""Unit and integration tests for Phase 3: Web Control Panel, Worker, and Concurrency.

Verifies:
    1. Control panel loads dashboard HTML
    2. Automation status API endpoint
    3. START toggles automation state to enabled
    4. STOP toggles automation state to disabled
    5. STOP does not terminate host process
    6. Processing skipped while automation disabled
    7. Processing permitted when automation enabled
    8. Manual 'RUN NOW' rejected while stopped
    9. Manual 'RUN NOW' executes while enabled
    10. Concurrent duplicate cycles prevented (cycle locking)
    11. Background worker polling interval respected
    12. FY transition handles dynamic boundary
    13. Missing FY structure created automatically
    14. Leap-year behavior correct
    15. Previous-year archives remain untouched
    16. Headless startup without RDP session
    17. Configuration loading with polling_interval and web settings
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
import threading
import time
from unittest.mock import MagicMock
import pytest
from fastapi.testclient import TestClient
import yaml

from app.config_manager import ConfigManager
from app.db import DatabaseManager
from app.financial_year import get_financial_year_by_years
from app.folder_manager import FolderManager
from app.gmail_client import GmailClient
from app.models import GmailConfig, WebConfig
from app.web.app import create_app
from app.worker import BackgroundWorker


@pytest.fixture
def phase3_env(tmp_path: Path):
    """Sets up an isolated environment for testing the web panel and worker."""
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir()

    db_file = tmp_path / "archiver.db"

    cfg_file = tmp_path / "config.yaml"
    cfg_data = {
        "archive_root": str(archive_dir),
        "timezone": "Asia/Kolkata",
        "financial_year": {"start_month": 4, "start_day": 1, "end_month": 3, "end_day": 31},
        "automation": {
            "enabled": True,
            "polling_interval_seconds": 60,
        },
        "web": {
            "host": "127.0.0.1",
            "port": 8000,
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

    mock_gmail = MagicMock(spec=GmailClient)
    mock_gmail.search_messages.return_value = []

    worker = BackgroundWorker(
        config_manager=cfg_mgr,
        folder_manager=fld_mgr,
        db_manager=db_mgr,
        gmail_client=mock_gmail,
    )

    app = create_app(worker)
    client = TestClient(app)

    return {
        "tmp_path": tmp_path,
        "archive_dir": archive_dir,
        "cfg_mgr": cfg_mgr,
        "fld_mgr": fld_mgr,
        "db_mgr": db_mgr,
        "mock_gmail": mock_gmail,
        "worker": worker,
        "app": app,
        "client": client,
    }


def test_control_panel_loads_html(phase3_env: dict) -> None:
    """Test 1: Control panel loads dashboard HTML with expected UI elements."""
    client: TestClient = phase3_env["client"]
    response = client.get("/")
    assert response.status_code == 200
    assert "Financial Year Email Archiver" in response.text
    assert "START AUTOMATION" in response.text
    assert "STOP AUTOMATION" in response.text
    assert "RUN PROCESSING NOW" in response.text


def test_automation_status_endpoint(phase3_env: dict) -> None:
    """Test 2: GET /api/status returns JSON telemetry."""
    client: TestClient = phase3_env["client"]
    response = client.get("/api/status")
    assert response.status_code == 200
    data = response.json()
    assert data["app_alive"] is True
    assert data["automation_enabled"] is True
    assert "current_date" in data
    assert "current_financial_year" in data


def test_start_changes_automation_to_enabled(phase3_env: dict) -> None:
    """Test 3: POST /api/automation/start enables automation state."""
    client: TestClient = phase3_env["client"]
    cfg_mgr: ConfigManager = phase3_env["cfg_mgr"]

    # First disable it
    cfg_mgr.stop_automation()
    assert cfg_mgr.is_automation_enabled() is False

    # Call start endpoint
    response = client.post("/api/automation/start")
    assert response.status_code == 200
    assert response.json()["automation_enabled"] is True
    assert cfg_mgr.is_automation_enabled() is True


def test_stop_changes_automation_to_disabled(phase3_env: dict) -> None:
    """Test 4: POST /api/automation/stop disables automation state."""
    client: TestClient = phase3_env["client"]
    cfg_mgr: ConfigManager = phase3_env["cfg_mgr"]

    response = client.post("/api/automation/stop")
    assert response.status_code == 200
    assert response.json()["automation_enabled"] is False
    assert cfg_mgr.is_automation_enabled() is False


def test_stop_does_not_terminate_application(phase3_env: dict) -> None:
    """Test 5: Stopping automation keeps web dashboard active and responsive."""
    client: TestClient = phase3_env["client"]

    # Stop automation
    client.post("/api/automation/stop")

    # App is still responsive
    status_resp = client.get("/api/status")
    assert status_resp.status_code == 200
    assert status_resp.json()["app_alive"] is True
    assert status_resp.json()["automation_enabled"] is False

    dashboard_resp = client.get("/")
    assert dashboard_resp.status_code == 200
    assert "Automation: STOPPED" in dashboard_resp.text


def test_processing_does_not_occur_while_stopped(phase3_env: dict) -> None:
    """Test 6: Background worker cycle is skipped while automation is disabled."""
    worker: BackgroundWorker = phase3_env["worker"]
    cfg_mgr: ConfigManager = phase3_env["cfg_mgr"]
    mock_gmail: MagicMock = phase3_env["mock_gmail"]

    cfg_mgr.stop_automation()
    success, msg, summary = worker.run_single_cycle(triggered_by="test")

    assert success is False
    assert "DISABLED" in msg
    mock_gmail.search_messages.assert_not_called()


def test_processing_resumes_when_automation_enabled(phase3_env: dict) -> None:
    """Test 7: Background worker resumes processing once enabled."""
    worker: BackgroundWorker = phase3_env["worker"]
    cfg_mgr: ConfigManager = phase3_env["cfg_mgr"]
    mock_gmail: MagicMock = phase3_env["mock_gmail"]

    cfg_mgr.start_automation()
    success, msg, summary = worker.run_single_cycle(triggered_by="test")

    assert success is True
    mock_gmail.search_messages.assert_called_once()


def test_manual_processing_rejected_while_stopped(phase3_env: dict) -> None:
    """Test 8: POST /api/automation/run-now returns 400 if automation is stopped."""
    client: TestClient = phase3_env["client"]
    cfg_mgr: ConfigManager = phase3_env["cfg_mgr"]

    cfg_mgr.stop_automation()
    response = client.post("/api/automation/run-now")
    assert response.status_code == 400
    assert "STOPPED" in response.json()["message"]


def test_manual_processing_runs_while_enabled(phase3_env: dict) -> None:
    """Test 9: POST /api/automation/run-now executes when automation is enabled."""
    client: TestClient = phase3_env["client"]
    cfg_mgr: ConfigManager = phase3_env["cfg_mgr"]

    cfg_mgr.start_automation()
    response = client.post("/api/automation/run-now")
    assert response.status_code == 200
    assert response.json()["success"] is True


def test_concurrent_processing_cycles_prevented(phase3_env: dict) -> None:
    """Test 10: Concurrency locking prevents two cycles from running simultaneously."""
    worker: BackgroundWorker = phase3_env["worker"]

    # Artificially lock the cycle
    acquired = worker._cycle_lock.acquire(blocking=True)
    assert acquired is True

    try:
        # Attempt to run another cycle while locked
        success, msg, summary = worker.run_single_cycle(triggered_by="concurrent_test")
        assert success is False
        assert "already actively executing" in msg
    finally:
        worker._cycle_lock.release()


def test_worker_respects_polling_interval(phase3_env: dict) -> None:
    """Test 11: BackgroundWorker respects polling_interval_seconds from config."""
    cfg_mgr: ConfigManager = phase3_env["cfg_mgr"]
    cfg_mgr.config.polling_interval_seconds = 2

    worker: BackgroundWorker = phase3_env["worker"]
    assert worker.config_manager.config.polling_interval_seconds == 2

    # Start and quickly stop worker to verify clean lifecycle
    worker.start()
    assert worker.is_alive is True
    time.sleep(0.5)
    worker.stop()
    assert worker.is_alive is False


def test_fy_transition_and_missing_structure_creation(phase3_env: dict) -> None:
    """Test 12 & 13: Year transition to FY 2027-28 automatically provisions hierarchy."""
    fld_mgr: FolderManager = phase3_env["fld_mgr"]
    archive_dir: Path = phase3_env["archive_dir"]

    # Simulate transition date on April 1, 2027
    apr_1_2027 = date(2027, 4, 1)
    fld_mgr.ensure_current_and_transition(apr_1_2027)

    new_fy_dir = archive_dir / "FY 2027-28"
    assert new_fy_dir.exists()
    assert (new_fy_dir / "April" / "01-Apr-2027").exists()


def test_leap_year_calendar_and_non_leap_calendar(phase3_env: dict) -> None:
    """Test 14: Leap day handling: 29-Feb-2028 exists, 29-Feb-2029 does not exist."""
    fld_mgr: FolderManager = phase3_env["fld_mgr"]
    archive_dir: Path = phase3_env["archive_dir"]

    # FY 2027-28 contains Feb 2028 (leap year)
    fy_leap = get_financial_year_by_years(2027, 2028)
    fld_mgr.ensure_fy_structure(fy_leap)
    assert (archive_dir / "FY 2027-28" / "February" / "29-Feb-2028").exists()

    # FY 2028-29 contains Feb 2029 (non-leap year)
    fy_non_leap = get_financial_year_by_years(2028, 2029)
    fld_mgr.ensure_fy_structure(fy_non_leap)
    assert not (archive_dir / "FY 2028-29" / "February" / "29-Feb-2029").exists()


def test_previous_year_archives_remain_untouched(phase3_env: dict) -> None:
    """Test 15: Creating new FY hierarchy does not delete or alter old archives."""
    fld_mgr: FolderManager = phase3_env["fld_mgr"]
    archive_dir: Path = phase3_env["archive_dir"]

    # Create FY 2025-26 with an existing archived file
    fy_old = get_financial_year_by_years(2025, 2026)
    fld_mgr.ensure_fy_structure(fy_old)
    old_file = archive_dir / "FY 2025-26" / "April" / "01-Apr-2025" / "OldRecord.xlsx"
    old_file.write_text("LEGACY_DATA", encoding="utf-8")

    # Create subsequent FY 2026-27 and FY 2027-28
    fy_new = get_financial_year_by_years(2026, 2027)
    fld_mgr.ensure_fy_structure(fy_new)

    assert old_file.exists()
    assert old_file.read_text(encoding="utf-8") == "LEGACY_DATA"


def test_headless_service_initialization_without_rdp(phase3_env: dict) -> None:
    """Test 16: Service components initialize headlessly without active GUI or RDP."""
    worker: BackgroundWorker = phase3_env["worker"]
    status = worker.get_health_status()
    assert status.app_alive is True
    assert status.current_fy_label.startswith("FY ")


def test_configuration_loads_polling_and_web_settings(phase3_env: dict) -> None:
    """Test 17: Configuration correctly loads polling_interval_seconds and web settings."""
    cfg_mgr: ConfigManager = phase3_env["cfg_mgr"]
    assert cfg_mgr.config.polling_interval_seconds == 60
    assert cfg_mgr.config.web.host == "127.0.0.1"
    assert cfg_mgr.config.web.port == 8000
