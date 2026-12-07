"""SQLite database manager for persistent processing history.

Prevents duplicate attachment processing across cycles and provides
auditable tracking of archived files.
"""

from __future__ import annotations

from datetime import datetime
import logging
from pathlib import Path
import sqlite3
from typing import Any

from app.models import ProcessedAttachmentRecord


class DatabaseManager:
    """Manages SQLite storage for tracking processed email attachments."""

    def __init__(self, db_path: Path | str, logger: logging.Logger | None = None) -> None:
        """Initialize the database manager.

        Args:
            db_path: Path to the SQLite database file (e.g., data/archiver.db).
            logger: Optional logger instance.
        """
        self.db_path = Path(db_path).resolve()
        self.logger = logger or logging.getLogger("FYEmailArchiver")
        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        """Create and return a new SQLite connection with foreign keys enabled."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        """Create tables and indexes if they do not exist."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS processed_attachments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    message_id TEXT NOT NULL,
                    attachment_id TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    received_datetime TEXT NOT NULL,
                    destination_path TEXT NOT NULL,
                    processed_at TEXT NOT NULL,
                    status TEXT NOT NULL,
                    error_message TEXT,
                    UNIQUE(message_id, attachment_id)
                )
                """
            )
            cursor.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_msg_att
                ON processed_attachments(message_id, attachment_id)
                """
            )
            cursor.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_received_date
                ON processed_attachments(received_datetime)
                """
            )
            conn.commit()

    def is_attachment_processed(self, message_id: str, attachment_id: str) -> bool:
        """Check whether a specific Gmail attachment has already been processed successfully.

        Args:
            message_id: Gmail message ID.
            attachment_id: Gmail attachment ID or unique attachment identifier.

        Returns:
            True if already recorded with status 'SUCCESS', False otherwise.
        """
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT id FROM processed_attachments
                WHERE message_id = ? AND attachment_id = ? AND status = 'SUCCESS'
                LIMIT 1
                """,
                (message_id, attachment_id),
            )
            return cursor.fetchone() is not None

    def record_success(
        self,
        message_id: str,
        attachment_id: str,
        filename: str,
        received_datetime: str,
        destination_path: str,
        processed_at: str | None = None,
    ) -> None:
        """Record successful processing of an attachment.

        Uses INSERT OR REPLACE so that retried failures update to SUCCESS.
        """
        now_iso = processed_at or datetime.now().isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT OR REPLACE INTO processed_attachments (
                    message_id, attachment_id, filename, received_datetime,
                    destination_path, processed_at, status, error_message
                ) VALUES (?, ?, ?, ?, ?, ?, 'SUCCESS', NULL)
                """,
                (message_id, attachment_id, filename, received_datetime, destination_path, now_iso),
            )
            conn.commit()

    def record_failure(
        self,
        message_id: str,
        attachment_id: str,
        filename: str,
        received_datetime: str,
        error_message: str,
        destination_path: str = "",
        processed_at: str | None = None,
    ) -> None:
        """Record a failed processing attempt for an attachment."""
        now_iso = processed_at or datetime.now().isoformat()
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT OR REPLACE INTO processed_attachments (
                    message_id, attachment_id, filename, received_datetime,
                    destination_path, processed_at, status, error_message
                ) VALUES (?, ?, ?, ?, ?, ?, 'FAILED', ?)
                """,
                (message_id, attachment_id, filename, received_datetime, destination_path, now_iso, error_message),
            )
            conn.commit()

    def get_history(self, limit: int = 100) -> list[ProcessedAttachmentRecord]:
        """Retrieve recent processing records.

        Args:
            limit: Maximum records to return.

        Returns:
            List of ProcessedAttachmentRecord instances ordered by processed_at descending.
        """
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT message_id, attachment_id, filename, received_datetime,
                       destination_path, processed_at, status, error_message
                FROM processed_attachments
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            )
            rows = cursor.fetchall()
            return [
                ProcessedAttachmentRecord(
                    message_id=row["message_id"],
                    attachment_id=row["attachment_id"],
                    filename=row["filename"],
                    received_datetime=row["received_datetime"],
                    destination_path=row["destination_path"],
                    processed_at=row["processed_at"],
                    status=row["status"],
                    error_message=row["error_message"],
                )
                for row in rows
            ]

    def get_counts(self) -> tuple[int, int]:
        """Return (total_success_count, total_failed_count) from SQLite.

        Returns:
            Tuple of (total_successful_attachments, total_failed_attachments).
        """
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT status, COUNT(*) FROM processed_attachments GROUP BY status"
            )
            rows = cursor.fetchall()
            counts = {row[0]: row[1] for row in rows}
            return counts.get("SUCCESS", 0), counts.get("FAILED", 0)

