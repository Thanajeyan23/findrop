"""Domain models and data structures for Financial Year Email Archiver."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path


@dataclass(frozen=True)
class FinancialYearInfo:
    """Represents a computed financial year interval and metadata."""
    start_year: int
    end_year: int
    start_date: date
    end_date: date
    label: str
    days_count: int
    has_leap_day: bool
    dates: tuple[date, ...] = field(repr=False)

    def __str__(self) -> str:
        leap_str = " (Leap Year, 366 days)" if self.has_leap_day else " (365 days)"
        return f"{self.label}: {self.start_date.isoformat()} -> {self.end_date.isoformat()}{leap_str}"


@dataclass
class FolderCreationResult:
    """Summary of financial year folder hierarchy creation."""
    fy_label: str
    fy_path: Path
    months_processed: list[str]
    date_folders_created: int
    date_folders_already_existed: int
    total_dates: int

    def __str__(self) -> str:
        return (
            f"FolderCreationResult[{self.fy_label}]: "
            f"New={self.date_folders_created}, Existed={self.date_folders_already_existed}, "
            f"TotalDates={self.total_dates}, Months={len(self.months_processed)}"
        )


@dataclass
class GmailConfig:
    """Gmail API and OAuth connection settings."""
    enabled: bool = True
    credentials_file: Path = Path("./config/credentials.json")
    token_file: Path = Path("./config/token.json")
    query: str = "has:attachment filename:xlsx"
    target_email: str = ""
    max_results: int = 50


@dataclass
class WebConfig:
    """FastAPI local web control panel settings."""
    host: str = "127.0.0.1"
    port: int = 8000


@dataclass
class AppConfig:
    """Application runtime configuration."""
    archive_root: Path
    fy_start_month: int = 4
    fy_start_day: int = 1
    fy_end_month: int = 3
    fy_end_day: int = 31
    automation_enabled: bool = True
    polling_interval_seconds: int = 60
    timezone: str = "Asia/Kolkata"
    gmail: GmailConfig = field(default_factory=GmailConfig)
    web: WebConfig = field(default_factory=WebConfig)
    allowed_extensions: tuple[str, ...] = (".xlsx",)
    db_path: Path = Path("./data/archiver.db")


@dataclass(frozen=True)
class EmailAttachment:
    """Information and content of an email attachment."""
    message_id: str
    attachment_id: str
    filename: str
    size_bytes: int = 0
    mime_type: str = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    data: bytes | None = None


@dataclass(frozen=True)
class GmailMessageInfo:
    """Metadata and attachments for a retrieved Gmail message."""
    message_id: str
    thread_id: str
    internal_date_ms: int
    received_datetime: datetime
    subject: str = ""
    sender: str = ""
    attachments: tuple[EmailAttachment, ...] = ()


@dataclass
class ProcessedAttachmentRecord:
    """Persistent tracking record in SQLite database."""
    message_id: str
    attachment_id: str
    filename: str
    received_datetime: str
    destination_path: str
    processed_at: str
    status: str
    error_message: str | None = None


@dataclass
class ProcessingCycleSummary:
    """Summary of execution metrics for a Gmail processing cycle."""
    automation_enabled: bool
    messages_scanned: int = 0
    qualifying_emails: int = 0
    attachments_found: int = 0
    attachments_saved: int = 0
    attachments_skipped_duplicate: int = 0
    attachments_skipped_out_of_bounds: int = 0
    attachments_failed: int = 0
    errors: list[str] = field(default_factory=list)

    def __str__(self) -> str:
        return (
            f"ProcessingCycleSummary(Enabled={self.automation_enabled}, "
            f"Scanned={self.messages_scanned}, Saved={self.attachments_saved}, "
            f"Duplicates={self.attachments_skipped_duplicate}, "
            f"OutOfBounds={self.attachments_skipped_out_of_bounds}, "
            f"Failed={self.attachments_failed})"
        )


@dataclass
class PreviewAttachmentCandidate:
    """Candidate attachment evaluated during dry-run preview."""
    message_id: str
    attachment_id: str
    filename: str
    size_bytes: int
    received_datetime: datetime
    asia_kolkata_date: str
    financial_year: str
    intended_archive_path: Path
    is_duplicate: bool
    subject: str = ""
    sender: str = ""
    in_financial_year: bool = True


@dataclass
class PreviewCycleSummary:
    """Consolidated metrics and candidate inspection records for dry-run preview."""
    query_used: str
    fy_label: str
    fy_start: str
    fy_end: str
    messages_matched: int = 0
    qualifying_emails: int = 0
    attachments_found: int = 0
    new_attachments: int = 0
    duplicate_attachments: int = 0
    out_of_bounds_attachments: int = 0
    candidates: list[PreviewAttachmentCandidate] = field(default_factory=list)
    limitation_notice: str | None = None
    errors: list[str] = field(default_factory=list)



@dataclass
class ServiceHealthStatus:
    """Consolidated status and telemetry for the background service and control panel."""
    app_alive: bool = True
    worker_alive: bool = False
    automation_enabled: bool = True
    is_cycle_running: bool = False
    current_date_formatted: str = ""
    current_fy_label: str = ""
    last_cycle_timestamp: str | None = None
    last_success_timestamp: str | None = None
    last_cycle_status: str = "IDLE"  # "IDLE", "SUCCESS", "FAILED", "SKIPPED"
    total_emails_scanned: int = 0
    total_attachments_saved: int = 0
    total_attachments_failed: int = 0
    last_error: str | None = None
    connected_email: str | None = None
