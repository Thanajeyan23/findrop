"""Configuration manager for Financial Year Email Archiver.

Handles loading, validating, and updating config/config.yaml, as well
as managing the runtime automation enabled/disabled state.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
import tempfile
import threading
from typing import Any

import yaml

from app.models import AppConfig, GmailConfig


class ConfigManager:
    """Manages application configuration and automation control state."""

    def __init__(
        self,
        config_path: Path | str,
        base_dir: Path | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        """Initialize the configuration manager.

        Args:
            config_path: Relative or absolute path to config.yaml.
            base_dir: Base project directory for resolving relative paths.
            logger: Optional logger instance.
        """
        self.config_path = Path(config_path)
        self.base_dir = (base_dir or Path.cwd()).resolve()
        self.logger = logger or logging.getLogger("FYEmailArchiver")
        self._lock = threading.RLock()
        self._raw_data: dict[str, Any] = {}
        self.config: AppConfig = self.load_config()

    def load_config(self) -> AppConfig:
        """Load and parse config.yaml into AppConfig dataclass.

        Returns:
            AppConfig populated from YAML file.

        Raises:
            FileNotFoundError: If configuration file does not exist.
            ValueError: If configuration values are invalid.
        """
        resolved_path = self.config_path
        if not resolved_path.is_absolute():
            resolved_path = (self.base_dir / resolved_path).resolve()

        if not resolved_path.exists():
            raise FileNotFoundError(f"Configuration file not found: {resolved_path}")

        try:
            with open(resolved_path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
        except Exception as err:
            raise ValueError(f"Failed to parse YAML configuration '{resolved_path}': {err}") from err

        self._raw_data = data

        # Resolve archive_root relative to base_dir
        raw_archive_root = data.get("archive_root", "./data/archive")
        archive_root_path = Path(raw_archive_root)
        if not archive_root_path.is_absolute():
            archive_root_path = (self.base_dir / archive_root_path).resolve()

        fy_cfg = data.get("financial_year", {})
        start_month = int(fy_cfg.get("start_month", 4))
        start_day = int(fy_cfg.get("start_day", 1))
        end_month = int(fy_cfg.get("end_month", 3))
        end_day = int(fy_cfg.get("end_day", 31))

        auto_cfg = data.get("automation", {})
        automation_enabled = bool(auto_cfg.get("enabled", True))
        polling_interval_seconds = int(auto_cfg.get("polling_interval_seconds", 60))

        # Web Control Panel settings
        web_data = data.get("web", {})
        web_host = str(web_data.get("host", "127.0.0.1"))
        web_port = int(web_data.get("port", 8000))
        from app.models import WebConfig
        web_cfg = WebConfig(host=web_host, port=web_port)

        # Timezone
        timezone_str = str(data.get("timezone", "Asia/Kolkata"))

        # Gmail configuration
        gmail_data = data.get("gmail", {})
        gmail_enabled = bool(gmail_data.get("enabled", True))
        cred_path = Path(gmail_data.get("credentials_file", "./config/credentials.json"))
        if not cred_path.is_absolute():
            cred_path = (self.base_dir / cred_path).resolve()
        token_path = Path(gmail_data.get("token_file", "./config/token.json"))
        if not token_path.is_absolute():
            token_path = (self.base_dir / token_path).resolve()
        query = str(gmail_data.get("query", "has:attachment filename:xlsx"))
        target_email = str(gmail_data.get("target_email", "")).strip()
        max_results = int(gmail_data.get("max_results", 50))

        gmail_cfg = GmailConfig(
            enabled=gmail_enabled,
            credentials_file=cred_path,
            token_file=token_path,
            query=query,
            target_email=target_email,
            max_results=max_results,
        )

        # Archive rules
        archive_data = data.get("archive", {})
        raw_exts = archive_data.get("allowed_extensions", [".xlsx"])
        allowed_extensions = tuple(str(e).lower() for e in raw_exts)

        # Database path
        db_data = data.get("database", {})
        raw_db = db_data.get("db_path", "./data/archiver.db")
        db_path = Path(raw_db)
        if not db_path.is_absolute():
            db_path = (self.base_dir / db_path).resolve()

        self.config = AppConfig(
            archive_root=archive_root_path,
            fy_start_month=start_month,
            fy_start_day=start_day,
            fy_end_month=end_month,
            fy_end_day=end_day,
            automation_enabled=automation_enabled,
            polling_interval_seconds=polling_interval_seconds,
            timezone=timezone_str,
            gmail=gmail_cfg,
            web=web_cfg,
            allowed_extensions=allowed_extensions,
            db_path=db_path,
        )

        return self.config

    def save_config(self) -> None:
        """Persist current configuration back to YAML file atomically."""
        with self._lock:
            resolved_path = self.config_path
            if not resolved_path.is_absolute():
                resolved_path = (self.base_dir / resolved_path).resolve()

            resolved_path.parent.mkdir(parents=True, exist_ok=True)
            # Update raw dictionary representation
            self._raw_data.setdefault("automation", {})["enabled"] = self.config.automation_enabled

            tmp_path: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8",
                    dir=str(resolved_path.parent),
                    prefix=f".{resolved_path.name}.",
                    suffix=".tmp",
                    delete=False,
                ) as tmp_file:
                    tmp_path = Path(tmp_file.name)
                    yaml.safe_dump(self._raw_data, tmp_file, default_flow_style=False, sort_keys=False)
                os.replace(str(tmp_path), str(resolved_path))
            except Exception:
                if tmp_path is not None and tmp_path.exists():
                    tmp_path.unlink(missing_ok=True)
                raise

    def is_automation_enabled(self) -> bool:
        """Return True if automation processing is enabled, False if stopped/paused."""
        with self._lock:
            return self.config.automation_enabled

    def start_automation(self, persist: bool = False) -> None:
        """Enable automation processing.

        Args:
            persist: If True, writes the enabled state back to config.yaml.
        """
        with self._lock:
            self.config.automation_enabled = True
            self.logger.info("Automation control state set to: ENABLED.")
            if persist:
                self.save_config()

    def stop_automation(self, persist: bool = False) -> None:
        """Disable automation processing while keeping the application running.

        Args:
            persist: If True, writes the disabled state back to config.yaml.
        """
        with self._lock:
            self.config.automation_enabled = False
            self.logger.info("Automation control state set to: DISABLED (Paused).")
            if persist:
                self.save_config()
