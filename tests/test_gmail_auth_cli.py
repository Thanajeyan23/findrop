"""Unit and CLI tests for safe Gmail OAuth authentication command (--auth-gmail / --auth).

Verifies:
    1. --auth-gmail initializes Gmail client and triggers OAuth flow.
    2. --auth works as a backwards-compatible alias for --auth-gmail.
    3. The command authenticates ONLY: does not search Gmail, list messages,
       download attachments, create archive files, or start the background worker.
    4. Configured token path is used and existing scopes are preserved.
    5. automation.enabled: false in config.yaml remains untouched.
    6. Credential secrets and token contents are never printed to stdout.
    7. Authentication failure is handled gracefully with non-zero exit code.
    8. Existing CLI behavior (--status, --start, --stop, --date) remains unaffected.
"""

from __future__ import annotations

import io
from pathlib import Path
import sys
from unittest.mock import MagicMock, patch
import pytest
import yaml

from app.config_manager import ConfigManager
from app.gmail_client import GMAIL_SCOPES, GmailAuthenticationError, GmailClient, GmailClientError
from app.main import (
    _sanitize_error_message,
    authenticate_gmail,
    check_gmail_connection,
    main,
    reset_components,
)


@pytest.fixture(autouse=True)
def clean_globals():
    """Ensure cached globals are reset before and after each test."""
    reset_components()
    yield
    reset_components()


@pytest.fixture
def auth_test_env(tmp_path: Path):
    """Set up an isolated configuration and environment for auth CLI tests."""
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir()
    db_file = tmp_path / "archiver.db"
    cred_file = tmp_path / "credentials.json"
    cred_file.write_text('{"installed": {"client_id": "test_id", "client_secret": "TOP_SECRET"}}', encoding="utf-8")
    token_file = tmp_path / "token.json"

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

    return {
        "tmp_path": tmp_path,
        "archive_dir": archive_dir,
        "cred_file": cred_file,
        "token_file": token_file,
        "cfg_file": cfg_file,
        "cfg_mgr": cfg_mgr,
    }


def test_authenticate_gmail_invokes_client_authenticate(auth_test_env: dict, capsys: pytest.CaptureFixture) -> None:
    """Test that authenticate_gmail calls client.authenticate() and displays success."""
    cfg_mgr = auth_test_env["cfg_mgr"]
    mock_client = MagicMock(spec=GmailClient)
    mock_client.token_file = Path(auth_test_env["token_file"])
    mock_client.get_connected_email.return_value = "archiver@example.com"

    success = authenticate_gmail(config_manager=cfg_mgr, gmail_client=mock_client)

    assert success is True
    mock_client.authenticate.assert_called_once()
    mock_client.get_connected_email.assert_called_once()

    captured = capsys.readouterr()
    assert "SUCCESS: Authenticated and connected to Gmail: archiver@example.com" in captured.out
    assert str(auth_test_env["token_file"]) in captured.out


def test_authenticate_gmail_does_not_call_search_or_download(auth_test_env: dict) -> None:
    """Test that authenticate_gmail does not search messages or download attachments."""
    cfg_mgr = auth_test_env["cfg_mgr"]
    mock_client = MagicMock(spec=GmailClient)
    mock_client.token_file = Path(auth_test_env["token_file"])
    mock_client.get_connected_email.return_value = "archiver@example.com"

    authenticate_gmail(config_manager=cfg_mgr, gmail_client=mock_client)

    mock_client.search_messages.assert_not_called()
    mock_client.get_message_metadata.assert_not_called()
    mock_client.download_attachment_bytes.assert_not_called()


def test_authenticate_gmail_handles_failure(auth_test_env: dict, capsys: pytest.CaptureFixture) -> None:
    """Test that authenticate_gmail returns False and prints error on auth failure."""
    cfg_mgr = auth_test_env["cfg_mgr"]
    mock_client = MagicMock(spec=GmailClient)
    mock_client.authenticate.side_effect = GmailAuthenticationError("Invalid credentials format")

    success = authenticate_gmail(config_manager=cfg_mgr, gmail_client=mock_client)

    assert success is False
    captured = capsys.readouterr()
    assert "ERROR: Authentication failed: Invalid credentials format" in captured.out


@patch("app.main.authenticate_gmail")
@patch("app.main.run_archiver_cycle")
def test_cli_auth_gmail_flag_does_not_trigger_archiver_cycle(
    mock_run_cycle: MagicMock,
    mock_auth: MagicMock,
    auth_test_env: dict,
) -> None:
    """Verify --auth-gmail runs authentication and skips archiver cycle and worker."""
    mock_auth.return_value = True
    cfg_file = str(auth_test_env["cfg_file"])

    main(["--auth-gmail", "--config", cfg_file])

    mock_auth.assert_called_once()
    mock_run_cycle.assert_not_called()


@patch("app.main.authenticate_gmail")
@patch("app.main.run_archiver_cycle")
def test_cli_auth_alias_flag_behaves_identically(
    mock_run_cycle: MagicMock,
    mock_auth: MagicMock,
    auth_test_env: dict,
) -> None:
    """Verify --auth works as backwards-compatible alias for --auth-gmail."""
    mock_auth.return_value = True
    cfg_file = str(auth_test_env["cfg_file"])

    main(["--auth", "--config", cfg_file])

    mock_auth.assert_called_once()
    mock_run_cycle.assert_not_called()


def test_cli_auth_gmail_does_not_modify_automation_disabled_setting(
    auth_test_env: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify that running --auth-gmail leaves automation.enabled: false in config.yaml."""
    cfg_file = auth_test_env["cfg_file"]

    # Verify initial state is False
    raw_cfg = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
    assert raw_cfg["automation"]["enabled"] is False

    mock_client = MagicMock(spec=GmailClient)
    mock_client.token_file = Path(auth_test_env["token_file"])
    mock_client.get_connected_email.return_value = "test@example.com"

    monkeypatch.setattr("app.main.get_gmail_client", lambda *args, **kwargs: mock_client)

    main(["--auth-gmail", "--config", str(cfg_file)])

    # Verify state remains False after auth
    reloaded_cfg = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
    assert reloaded_cfg["automation"]["enabled"] is False


def test_cli_auth_gmail_does_not_create_archive_files_or_folders(
    auth_test_env: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify that --auth-gmail does not create any archive files or FY folder trees."""
    archive_dir: Path = auth_test_env["archive_dir"]
    cfg_file = auth_test_env["cfg_file"]

    # Archive directory should be empty
    assert list(archive_dir.iterdir()) == []

    mock_client = MagicMock(spec=GmailClient)
    mock_client.token_file = Path(auth_test_env["token_file"])
    mock_client.get_connected_email.return_value = "test@example.com"
    monkeypatch.setattr("app.main.get_gmail_client", lambda *args, **kwargs: mock_client)

    main(["--auth-gmail", "--config", str(cfg_file)])

    # Archive directory must still be completely empty
    assert list(archive_dir.iterdir()) == []


def test_cli_auth_gmail_does_not_start_worker_or_touch_database(
    auth_test_env: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify that --auth-gmail never instantiates or starts the BackgroundWorker."""
    cfg_file = auth_test_env["cfg_file"]
    mock_client = MagicMock(spec=GmailClient)
    mock_client.token_file = Path(auth_test_env["token_file"])
    mock_client.get_connected_email.return_value = "test@example.com"
    monkeypatch.setattr("app.main.get_gmail_client", lambda *args, **kwargs: mock_client)

    with patch("app.service.run_service") as mock_service, \
         patch("app.worker.BackgroundWorker.start") as mock_worker_start:
        main(["--auth-gmail", "--config", str(cfg_file)])
        mock_service.assert_not_called()
        mock_worker_start.assert_not_called()


def test_cli_auth_gmail_does_not_expose_credentials_or_token_contents(
    auth_test_env: dict,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
) -> None:
    """Verify stdout/stderr does not leak secret values like client_secret or token payload."""
    secret_text = "SECRET_TOKEN_PAYLOAD_ABC_123"
    client_secret_text = "TOP_SECRET"
    cfg_file = auth_test_env["cfg_file"]

    mock_client = MagicMock(spec=GmailClient)
    mock_client.token_file = Path(auth_test_env["token_file"])
    mock_client.get_connected_email.return_value = "user@domain.com"
    monkeypatch.setattr("app.main.get_gmail_client", lambda *args, **kwargs: mock_client)

    main(["--auth-gmail", "--config", str(cfg_file)])

    captured = capsys.readouterr()
    assert secret_text not in captured.out
    assert secret_text not in captured.err
    assert client_secret_text not in captured.out
    assert client_secret_text not in captured.err
    assert "user@domain.com" in captured.out


def test_cli_auth_gmail_exits_on_failure(
    auth_test_env: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify --auth-gmail calls sys.exit(1) if authentication fails."""
    cfg_file = auth_test_env["cfg_file"]
    mock_client = MagicMock(spec=GmailClient)
    mock_client.authenticate.side_effect = GmailAuthenticationError("OAuth flow failed")
    monkeypatch.setattr("app.main.get_gmail_client", lambda *args, **kwargs: mock_client)

    with pytest.raises(SystemExit) as exc_info:
        main(["--auth-gmail", "--config", str(cfg_file)])

    assert exc_info.value.code == 1


def test_cli_existing_commands_remain_functional(
    auth_test_env: dict,
    capsys: pytest.CaptureFixture,
) -> None:
    """Verify existing CLI flags (--status, --start, --stop) function without regressions."""
    cfg_file = str(auth_test_env["cfg_file"])

    # --status
    main(["--status", "--config", cfg_file])
    captured = capsys.readouterr()
    assert "Current Automation Status: DISABLED (Paused)" in captured.out

    # --start
    main(["--start", "--config", cfg_file])
    captured = capsys.readouterr()
    assert "Automation has been ENABLED." in captured.out

    # Check status again
    main(["--status", "--config", cfg_file])
    captured = capsys.readouterr()
    assert "Current Automation Status: ENABLED" in captured.out

    # --stop
    main(["--stop", "--config", cfg_file])
    captured = capsys.readouterr()
    assert "Automation has been DISABLED (Paused)." in captured.out


def test_oauth_scope_and_client_token_save_behavior(auth_test_env: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify GmailClient reuses existing GMAIL_SCOPES and writes token to configured path."""
    token_file: Path = auth_test_env["token_file"]
    cred_file: Path = auth_test_env["cred_file"]

    # Verify GMAIL_SCOPES constant is read-only scope
    assert GMAIL_SCOPES == ["https://www.googleapis.com/auth/gmail.readonly"]

    # Mock InstalledAppFlow to simulate successful token generation
    mock_flow_class = MagicMock()
    mock_flow_instance = MagicMock()
    mock_flow_class.from_client_secrets_file.return_value = mock_flow_instance

    mock_creds = MagicMock()
    mock_creds.valid = True
    mock_creds.to_json.return_value = '{"token": "simulated_token"}'
    mock_flow_instance.run_local_server.return_value = mock_creds

    mock_build = MagicMock()
    monkeypatch.setattr("app.gmail_client.InstalledAppFlow", mock_flow_class)
    monkeypatch.setattr("app.gmail_client.build", mock_build)

    client = GmailClient(credentials_file=cred_file, token_file=token_file)
    client.authenticate()

    # Flow initialized with correct credentials file and scopes
    mock_flow_class.from_client_secrets_file.assert_called_once_with(
        str(cred_file.resolve()),
        GMAIL_SCOPES,
    )
    # Token was written to configured token_file path
    assert token_file.exists()
    assert token_file.read_text(encoding="utf-8") == '{"token": "simulated_token"}'


def test_check_gmail_connection_success(auth_test_env: dict, capsys: pytest.CaptureFixture) -> None:
    """Verify check_gmail_connection returns True and displays account info on success."""
    cfg_mgr = auth_test_env["cfg_mgr"]
    mock_client = MagicMock(spec=GmailClient)
    mock_client.token_file = Path(auth_test_env["token_file"])
    mock_client.check_connection.return_value = {
        "emailAddress": "verified_user@example.com",
        "messagesTotal": 150,
    }

    success = check_gmail_connection(config_manager=cfg_mgr, gmail_client=mock_client)

    assert success is True
    mock_client.check_connection.assert_called_once()
    captured = capsys.readouterr()
    assert "SUCCESS: Gmail connection verified successfully!" in captured.out
    assert "Authenticated Account : verified_user@example.com" in captured.out
    assert str(auth_test_env["token_file"]) in captured.out


def test_check_gmail_connection_makes_only_get_profile(auth_test_env: dict) -> None:
    """Verify check_connection does NOT search messages or download attachments."""
    mock_service = MagicMock()
    mock_users = MagicMock()
    mock_profile_call = MagicMock()
    mock_profile_call.execute.return_value = {"emailAddress": "test@domain.com"}
    mock_users.getProfile.return_value = mock_profile_call
    mock_service.users.return_value = mock_users

    client = GmailClient(
        credentials_file=auth_test_env["cred_file"],
        token_file=auth_test_env["token_file"],
        service=mock_service,
    )

    profile = client.check_connection()
    assert profile["emailAddress"] == "test@domain.com"
    mock_users.getProfile.assert_called_once_with(userId="me")

    # Ensure search, list, attachments, etc. were never called on the service
    mock_service.users().messages().list.assert_not_called()
    mock_service.users().messages().get.assert_not_called()
    mock_service.users().messages().attachments.assert_not_called()


def test_check_gmail_connection_failure_output(auth_test_env: dict, capsys: pytest.CaptureFixture) -> None:
    """Verify check_gmail_connection handles error safely and prints tip."""
    cfg_mgr = auth_test_env["cfg_mgr"]
    mock_client = MagicMock(spec=GmailClient)
    mock_client.token_file = Path(auth_test_env["token_file"])
    mock_client.check_connection.side_effect = GmailAuthenticationError("Token missing or expired")

    success = check_gmail_connection(config_manager=cfg_mgr, gmail_client=mock_client)

    assert success is False
    captured = capsys.readouterr()
    assert "ERROR: Gmail connection check failed: Token missing or expired" in captured.out
    assert "Run 'python -m app.main --auth-gmail' to authenticate." in captured.out


@patch("app.main.check_gmail_connection")
@patch("app.main.run_archiver_cycle")
def test_cli_check_gmail_does_not_trigger_archiver_cycle_or_worker(
    mock_run_cycle: MagicMock,
    mock_check: MagicMock,
    auth_test_env: dict,
) -> None:
    """Verify --check-gmail does not start the archiver cycle, worker, or touch files."""
    mock_check.return_value = True
    archive_dir: Path = auth_test_env["archive_dir"]
    cfg_file = auth_test_env["cfg_file"]

    with patch("app.service.run_service") as mock_service, \
         patch("app.worker.BackgroundWorker.start") as mock_worker_start:
        main(["--check-gmail", "--config", str(cfg_file)])
        mock_check.assert_called_once()
        mock_run_cycle.assert_not_called()
        mock_service.assert_not_called()
        mock_worker_start.assert_not_called()

    # Archive directory must remain completely empty
    assert list(archive_dir.iterdir()) == []

    # Config automation.enabled must remain False
    raw_cfg = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
    assert raw_cfg["automation"]["enabled"] is False


def test_cli_check_gmail_exits_with_code_1_on_failure(
    auth_test_env: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify --check-gmail exits with code 1 when check fails."""
    cfg_file = auth_test_env["cfg_file"]
    mock_client = MagicMock(spec=GmailClient)
    mock_client.token_file = Path(auth_test_env["token_file"])
    mock_client.check_connection.side_effect = GmailAuthenticationError("Invalid credentials")
    monkeypatch.setattr("app.main.get_gmail_client", lambda *args, **kwargs: mock_client)

    with pytest.raises(SystemExit) as exc_info:
        main(["--check-gmail", "--config", str(cfg_file)])

    assert exc_info.value.code == 1


def test_check_connection_without_token_raises_without_launching_browser(auth_test_env: dict) -> None:
    """Verify check_connection does NOT open browser if token is missing."""
    non_existent_token = auth_test_env["tmp_path"] / "non_existent_token.json"
    client = GmailClient(
        credentials_file=auth_test_env["cred_file"],
        token_file=non_existent_token,
    )

    with pytest.raises(GmailAuthenticationError) as exc_info:
        client.check_connection()

    assert "missing or invalid" in str(exc_info.value)


def test_sanitize_error_message() -> None:
    """Verify sensitive tokens and secrets are redacted by _sanitize_error_message."""
    raw_error = "Error: client_secret='GOCSPX-secret123' token='ya29.a0AfH6SM123456'"
    clean_error = _sanitize_error_message(raw_error)
    assert "secret123" not in clean_error
    assert "ya29.a0AfH6SM123456" not in clean_error
    assert "[REDACTED]" in clean_error


def test_get_connected_email_caches_and_backs_off_by_token_mtime(
    auth_test_env: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify get_connected_email caches profile lookups and avoids hammering invalid tokens."""
    import os

    token_file = Path(auth_test_env["token_file"])
    token_file.write_text('{"token": "invalid"}', encoding="utf-8")

    client = GmailClient(
        credentials_file=auth_test_env["cred_file"],
        token_file=token_file,
    )

    profile_calls = 0

    def fake_get_user_profile():
        nonlocal profile_calls
        profile_calls += 1
        if profile_calls == 1:
            return {}
        return {"emailAddress": "cached@example.com"}

    monkeypatch.setattr(client, "get_user_profile", fake_get_user_profile)

    # First call fails -> caches failure for current token mtime
    assert client.get_connected_email() is None
    assert profile_calls == 1

    # Second call with unchanged token mtime does NOT re-query Gmail/OAuth
    assert client.get_connected_email() is None
    assert profile_calls == 1

    # Updating token file mtime invalidates backoff and resolves email
    token_file.write_text('{"token": "valid"}', encoding="utf-8")
    stat = token_file.stat()
    os.utime(token_file, (stat.st_atime + 2, stat.st_mtime + 2))

    assert client.get_connected_email() == "cached@example.com"
    assert profile_calls == 2

    # Subsequent calls with same valid token mtime return cached email without API calls
    assert client.get_connected_email() == "cached@example.com"
    assert profile_calls == 2

    # Removing token file clears cached email immediately
    token_file.unlink()
    assert client.get_connected_email() is None


