"""Background Worker Module.

Manages the background execution loop, polling intervals, thread safety,
concurrency locking, and service telemetry for the Financial Year Email Archiver.
Ensures manual 'RUN NOW' and background polling cycles never overlap.
"""

from __future__ import annotations

from datetime import date, datetime
import logging
from pathlib import Path
import threading
import time
from typing import Any

from app.config_manager import ConfigManager
from app.date_utils import get_current_date
from app.db import DatabaseManager
from app.email_processor import EmailProcessor
from app.financial_year import get_financial_year
from app.folder_manager import FolderManager, format_date_folder_name
from app.gmail_client import GmailAuthenticationError, GmailClient
from app.models import (
    ProcessingCycleSummary,
    ServiceHealthStatus,
)


class BackgroundWorker:
    """Independent background worker for polling Gmail and orchestrating archiver cycles."""

    def __init__(
        self,
        config_manager: ConfigManager,
        folder_manager: FolderManager,
        db_manager: DatabaseManager,
        gmail_client: GmailClient,
        logger: logging.Logger | None = None,
    ) -> None:
        """Initialize worker with core components and thread locks."""
        self.config_manager = config_manager
        self.folder_manager = folder_manager
        self.db = db_manager
        self.gmail = gmail_client
        self.logger = logger or logging.getLogger("FYEmailArchiver")

        self._cycle_lock = threading.Lock()
        self._stop_requested = threading.Event()
        self._thread: threading.Thread | None = None

        # Telemetry & Health Tracking
        self._start_time = datetime.now()
        self._is_worker_alive = False
        self._last_cycle_time: datetime | None = None
        self._last_success_time: datetime | None = None
        self._last_cycle_status: str = "IDLE"
        self._total_emails_scanned: int = 0
        self._total_attachments_saved: int = 0
        self._total_attachments_failed: int = 0
        self._last_error: str | None = None

    @property
    def is_alive(self) -> bool:
        """Return True if background worker thread is running."""
        return self._is_worker_alive and (self._thread is not None and self._thread.is_alive())

    @property
    def is_cycle_running(self) -> bool:
        """Return True if a processing cycle is currently executing."""
        return self._cycle_lock.locked()

    def start(self) -> None:
        """Start the background worker in a separate daemon thread."""
        if self.is_alive:
            self.logger.warning("Background worker is already running.")
            return

        self._stop_requested.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="FYEmailArchiverWorker",
            daemon=True,
        )
        self._thread.start()
        self._is_worker_alive = True
        self.logger.info("Background worker service started.")

    def stop(self) -> None:
        """Signal the background worker to stop and wait for it to exit cleanly."""
        if not self.is_alive:
            return

        self.logger.info("Stopping background worker service...")
        self._stop_requested.set()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
        self._is_worker_alive = False
        self.logger.info("Background worker service stopped.")

    def _run_loop(self) -> None:
        """Continuous execution loop checking automation state and sleeping configured interval."""
        self.logger.info("Background worker polling loop initialized.")
        while not self._stop_requested.is_set():
            try:
                if self.config_manager.is_automation_enabled():
                    self.logger.debug("Background worker checking for incoming emails...")
                    self.run_single_cycle(triggered_by="background_worker")
                else:
                    self.logger.debug("Automation is DISABLED; background worker waiting idle.")
            except Exception as err:
                self.logger.error(f"Error in background worker loop: {err}", exc_info=True)
                self._last_error = str(err)
                self._last_cycle_status = "FAILED"

            # Sleep for polling_interval_seconds in 1-second slices so stop() is responsive
            interval = max(1, self.config_manager.config.polling_interval_seconds)
            for _ in range(interval):
                if self._stop_requested.is_set():
                    break
                time.sleep(1)

        self._is_worker_alive = False
        self.logger.info("Background worker polling loop terminated.")

    def run_single_cycle(
        self,
        triggered_by: str = "manual",
    ) -> tuple[bool, str, ProcessingCycleSummary | None]:
        """Execute a single Gmail processing cycle protected by concurrency lock.

        Prevents duplicate concurrent cycles between background worker and manual 'RUN NOW'.

        Args:
            triggered_by: Description of trigger source ('manual' or 'background_worker').

        Returns:
            Tuple of (success_bool, message_str, optional_summary).
        """
        # Non-blocking acquisition ensures two cycles never run at the same time
        acquired = self._cycle_lock.acquire(blocking=False)
        if not acquired:
            msg = "A processing cycle is already actively executing. Concurrent run prevented."
            self.logger.warning(f"Cycle trigger rejected ({triggered_by}): {msg}")
            return False, msg, None

        try:
            # Check automation state
            if not self.config_manager.is_automation_enabled():
                msg = "Automation is currently DISABLED (Paused). Enable automation to run processing."
                self.logger.info(f"Cycle skipped ({triggered_by}): {msg}")
                self._last_cycle_status = "SKIPPED"
                return False, msg, None

            self.logger.info(f"Processing cycle started (Triggered by: {triggered_by}).")
            now = datetime.now()
            self._last_cycle_time = now

            # Ensure current date's FY hierarchy exists
            today_date = get_current_date(self.config_manager.config.timezone)
            fy_info = get_financial_year(today_date)
            self.folder_manager.ensure_fy_structure(fy_info)

            # Check if Gmail enabled
            if not self.config_manager.config.gmail.enabled:
                self._last_cycle_status = "SUCCESS"
                self._last_success_time = datetime.now()
                return True, "Gmail integration is disabled in config. Folder verification complete.", None

            # Execute Gmail attachment ingestion pipeline
            processor = EmailProcessor(
                config_manager=self.config_manager,
                folder_manager=self.folder_manager,
                db_manager=self.db,
                gmail_client=self.gmail,
                logger=self.logger,
            )

            summary = processor.run_cycle()

            # Update metrics
            self._total_emails_scanned += summary.messages_scanned
            self._total_attachments_saved += summary.attachments_saved
            self._total_attachments_failed += summary.attachments_failed

            self.logger.info(
                f"Processing cycle completed: Saved={summary.attachments_saved}, "
                f"DuplicatesSkipped={summary.attachments_skipped_duplicate}, "
                f"Failed={summary.attachments_failed}."
            )

            if summary.errors:
                self._last_cycle_status = "FAILED"
                self._last_error = summary.errors[-1]
                return False, f"Cycle completed with errors: {self._last_error}", summary
            else:
                self._last_cycle_status = "SUCCESS"
                self._last_success_time = datetime.now()
                self._last_error = None
                return True, "Processing cycle completed successfully.", summary

        except GmailAuthenticationError as auth_err:
            self._last_cycle_status = "FAILED"
            self._last_error = f"Gmail Auth Error: {auth_err}"
            self.logger.warning(self._last_error)
            return False, self._last_error, None
        except Exception as err:
            self._last_cycle_status = "FAILED"
            self._last_error = str(err)
            self.logger.error(f"Processing cycle encountered an error: {err}", exc_info=True)
            return False, f"Cycle failed: {err}", None
        finally:
            self._cycle_lock.release()

    def get_health_status(self) -> ServiceHealthStatus:
        """Compute and return unified service telemetry and operational status."""
        today = get_current_date(self.config_manager.config.timezone)
        fy_info = get_financial_year(today)

        # Query total historical counts from SQLite database
        try:
            total_saved, total_failed = self.db.get_counts()
        except Exception:
            total_saved = self._total_attachments_saved
            total_failed = self._total_attachments_failed

        connected_email = None
        if hasattr(self.gmail, "get_connected_email"):
            try:
                connected_email = self.gmail.get_connected_email()
            except Exception:
                connected_email = None

        return ServiceHealthStatus(
            app_alive=True,
            worker_alive=self.is_alive,
            automation_enabled=self.config_manager.is_automation_enabled(),
            is_cycle_running=self.is_cycle_running,
            current_date_formatted=format_date_folder_name(today),
            current_fy_label=fy_info.label,
            last_cycle_timestamp=self._last_cycle_time.strftime("%Y-%m-%d %H:%M:%S") if self._last_cycle_time else None,
            last_success_timestamp=self._last_success_time.strftime("%Y-%m-%d %H:%M:%S") if self._last_success_time else None,
            last_cycle_status=self._last_cycle_status,
            total_emails_scanned=self._total_emails_scanned,
            total_attachments_saved=total_saved,
            total_attachments_failed=total_failed,
            last_error=self._last_error,
            connected_email=connected_email,
        )
