"""Tests for Automation start/stop control state architecture."""

from __future__ import annotations

from pathlib import Path
import pytest
import yaml

from app.config_manager import ConfigManager
from app.main import run_archiver_cycle


def test_automation_enabled_state(tmp_path: Path) -> None:
    """Test 13: Automation enabled state verification."""
    config_file = tmp_path / "config.yaml"
    config_data = {
        "archive_root": str(tmp_path / "archive"),
        "financial_year": {"start_month": 4, "start_day": 1, "end_month": 3, "end_day": 31},
        "automation": {"enabled": True},
    }
    config_file.write_text(yaml.safe_dump(config_data), encoding="utf-8")

    mgr = ConfigManager(config_path=config_file)
    assert mgr.is_automation_enabled() is True

    # Calling start_automation keeps it enabled
    mgr.start_automation()
    assert mgr.is_automation_enabled() is True


def test_automation_disabled_state(tmp_path: Path) -> None:
    """Test 14: Automation disabled state verification."""
    config_file = tmp_path / "config.yaml"
    config_data = {
        "archive_root": str(tmp_path / "archive"),
        "financial_year": {"start_month": 4, "start_day": 1, "end_month": 3, "end_day": 31},
        "automation": {"enabled": True},
    }
    config_file.write_text(yaml.safe_dump(config_data), encoding="utf-8")

    mgr = ConfigManager(config_path=config_file)
    assert mgr.is_automation_enabled() is True

    # Stop automation
    mgr.stop_automation()
    assert mgr.is_automation_enabled() is False

    # Start again
    mgr.start_automation()
    assert mgr.is_automation_enabled() is True


def test_automation_state_persists_to_yaml(tmp_path: Path) -> None:
    """Test persisting automation state changes back to config.yaml."""
    config_file = tmp_path / "config.yaml"
    config_data = {
        "archive_root": str(tmp_path / "archive"),
        "automation": {"enabled": True},
    }
    config_file.write_text(yaml.safe_dump(config_data), encoding="utf-8")

    mgr = ConfigManager(config_path=config_file)
    mgr.stop_automation(persist=True)

    # Re-read YAML from disk
    new_data = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    assert new_data["automation"]["enabled"] is False

    # Re-enable and persist
    mgr.start_automation(persist=True)
    reloaded_data = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    assert reloaded_data["automation"]["enabled"] is True


def test_concurrent_automation_state_persistence(tmp_path: Path) -> None:
    """Verify concurrent start/stop persistence does not corrupt config.yaml."""
    import threading

    config_file = tmp_path / "config.yaml"
    config_data = {
        "archive_root": str(tmp_path / "archive"),
        "automation": {"enabled": False},
    }
    config_file.write_text(yaml.safe_dump(config_data), encoding="utf-8")

    mgr = ConfigManager(config_path=config_file)
    errors: list[Exception] = []

    def toggle(enable: bool) -> None:
        try:
            for _ in range(15):
                if enable:
                    mgr.start_automation(persist=True)
                else:
                    mgr.stop_automation(persist=True)
        except Exception as exc:
            errors.append(exc)

    threads = [
        threading.Thread(target=toggle, args=(True,)),
        threading.Thread(target=toggle, args=(False,)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []
    final_data = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    assert isinstance(final_data["automation"]["enabled"], bool)

