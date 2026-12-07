"""Email Processor Module.

Orchestrates the Gmail attachment processing pipeline:
    1. Checks automation state
    2. Searches Gmail for qualifying messages
    3. Converts internalDate to local timezone (Asia/Kolkata)
    4. Filters and extracts .xlsx attachments
    5. Resolves financial year and destination date folder
    6. Saves attachments with collision avoidance (Report.xlsx -> Report (1).xlsx)
    7. Records audit history in SQLite database
    8. Handles errors per-attachment without terminating the batch cycle
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
import logging
from pathlib import Path
import re

from app.config_manager import ConfigManager
from app.date_utils import get_current_date, get_received_date, parse_gmail_received_datetime
from app.db import DatabaseManager
from app.financial_year import get_financial_year
from app.folder_manager import FolderManager, format_date_folder_name
from app.gmail_client import (
    GmailAuthenticationError,
    GmailClient,
    GmailClientError,
    GmailDownloadError,
)
from app.models import (
    EmailAttachment,
    FinancialYearInfo,
    PreviewAttachmentCandidate,
    PreviewCycleSummary,
    ProcessingCycleSummary,
)


def sanitize_filename(filename: str) -> str:
    """Sanitize attachment filename to prevent path traversal and invalid characters.

    Strips directory paths and replaces filesystem-illegal characters (<>:"/\\|?*) with underscores.
    """
    clean_name = Path(filename).name.strip()
    if not clean_name:
        clean_name = "attachment.xlsx"
    clean_name = re.sub(r'[<>:"/\\|?*]', "_", clean_name)
    clean_name = clean_name.rstrip(". ")
    if not clean_name:
        clean_name = "attachment.xlsx"
    return clean_name


def resolve_collision_filename(dest_dir: Path, original_filename: str) -> Path:
    """Determine a unique, non-overwriting destination path using sequential indexing.

    Examples:
        Report.xlsx (if not exists) -> dest_dir / Report.xlsx
        Report.xlsx (if exists)     -> dest_dir / Report (1).xlsx
        Report.xlsx (if (1) exists) -> dest_dir / Report (2).xlsx

    Args:
        dest_dir: Target directory.
        original_filename: Desired filename.

    Returns:
        Collision-free Path inside dest_dir.
    """
    safe_filename = sanitize_filename(original_filename)
    candidate = dest_dir / safe_filename
    if not candidate.exists():
        return candidate

    path_obj = Path(safe_filename)
    stem = path_obj.stem
    suffix = path_obj.suffix

    counter = 1
    while True:
        candidate = dest_dir / f"{stem} ({counter}){suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def build_gmail_fy_search_query(
    base_query: str,
    target_date: date,
    timezone_str: str = "Asia/Kolkata",
) -> tuple[str, FinancialYearInfo]:
    """Construct a Gmail search query bounded by the financial year of target_date.

    Accounts for the inclusive start date and exclusive end boundary:
    - Inclusive start: FY begins on start_date (April 1). To capture all emails received
      in the local timezone (UTC+05:30) from midnight onwards (which may fall on the evening
      of the previous calendar day in UTC), the query specifies `after:YYYY/MM/DD` pointing
      to 1 day prior (March 31).
    - Exclusive end boundary: FY ends on end_date (March 31). The query specifies
      `before:YYYY/MM/DD` pointing to the day after end_date (April 1 of next calendar year).

    Args:
        base_query: Configured base query (e.g. 'has:attachment filename:xlsx').
        target_date: Date used to detect the target financial year.
        timezone_str: Local timezone name.

    Returns:
        Tuple of (bounded_query_string, FinancialYearInfo).
    """
    fy_info = get_financial_year(target_date)

    has_after = "after:" in base_query
    has_before = "before:" in base_query

    parts = [base_query.strip()] if base_query.strip() else []

    if not has_after:
        start_bound = (fy_info.start_date - timedelta(days=1)).strftime("%Y/%m/%d")
        parts.append(f"after:{start_bound}")

    if not has_before:
        end_bound = (fy_info.end_date + timedelta(days=1)).strftime("%Y/%m/%d")
        parts.append(f"before:{end_bound}")

    return " ".join(parts), fy_info


class EmailProcessor:
    """Processes incoming emails and archives qualifying Excel attachments."""

    def __init__(
        self,
        config_manager: ConfigManager,
        folder_manager: FolderManager,
        db_manager: DatabaseManager,
        gmail_client: GmailClient,
        logger: logging.Logger | None = None,
    ) -> None:
        """Initialize the email processor with required subsystem managers."""
        self.config_manager = config_manager
        self.folder_manager = folder_manager
        self.db = db_manager
        self.gmail = gmail_client
        self.logger = logger or logging.getLogger("FYEmailArchiver")

    def process_attachment(
        self,
        attachment: EmailAttachment,
        received_dt: datetime,
    ) -> Path:
        """Download and store a single qualifying attachment in the appropriate FY date folder.

        Args:
            attachment: EmailAttachment descriptor.
            received_dt: Timezone-aware received datetime.

        Returns:
            The Path where the attachment was saved.
        """
        received_date: date = received_dt.date()
        fy_info: FinancialYearInfo = get_financial_year(received_date)

        # Ensure target FY/month/date folder hierarchy exists on disk
        target_folder = self.folder_manager.get_date_folder(received_date, auto_create=True)

        # Determine non-destructive collision-free path
        final_file_path = resolve_collision_filename(target_folder, attachment.filename)

        # Download raw bytes from Gmail
        file_bytes = self.gmail.download_attachment_bytes(
            message_id=attachment.message_id,
            attachment_id=attachment.attachment_id,
        )

        # Write to disk safely
        final_file_path.write_bytes(file_bytes)

        # Record in SQLite history
        self.db.record_success(
            message_id=attachment.message_id,
            attachment_id=attachment.attachment_id,
            filename=attachment.filename,
            received_datetime=received_dt.isoformat(),
            destination_path=str(final_file_path),
        )

        self.logger.info(
            f"Archived Attachment SUCCESS: [MessageID: {attachment.message_id}] "
            f"[Filename: '{attachment.filename}'] [ReceivedDate: {received_date.isoformat()}] "
            f"[FY: {fy_info.label}] [Destination: '{final_file_path}']"
        )

        return final_file_path

    def run_cycle(self, target_date: date | None = None) -> ProcessingCycleSummary:
        """Execute a single polling and processing cycle for Gmail messages.

        Args:
            target_date: Optional calendar date to evaluate FY bounds for (defaults to current date in timezone).

        Returns:
            ProcessingCycleSummary detailing execution metrics.
        """
        # Step 1: Check automation control state
        if not self.config_manager.is_automation_enabled():
            self.logger.info(
                "Gmail Processing Cycle Skipped: Automation is currently DISABLED (Paused). "
                "No Gmail messages or attachments will be processed."
            )
            return ProcessingCycleSummary(automation_enabled=False)

        summary = ProcessingCycleSummary(automation_enabled=True)
        self.logger.info("Starting Gmail attachment archiving cycle...")

        tz_name = self.config_manager.config.timezone
        eval_date = target_date or get_current_date(tz_name)
        base_query = self.config_manager.config.gmail.query
        max_results = self.config_manager.config.gmail.max_results

        bounded_query, fy_info = build_gmail_fy_search_query(base_query, eval_date, tz_name)

        # Step 2: Search Gmail for candidate messages within financial year query bounds
        try:
            message_ids = self.gmail.search_messages(query=bounded_query, max_results=max_results)
        except GmailAuthenticationError:
            raise
        except Exception as err:
            error_msg = f"Failed to query Gmail messages: {err}"
            self.logger.error(error_msg)
            summary.errors.append(error_msg)
            return summary

        summary.messages_scanned = len(message_ids)

        allowed_exts = getattr(self.config_manager.config, "allowed_extensions", (".xlsx",))

        # Step 3: Process each message individually
        for msg_id in message_ids:
            try:
                msg_data = self.gmail.get_message_metadata(msg_id)
            except GmailAuthenticationError:
                raise
            except Exception as err:
                error_msg = f"Failed to retrieve metadata for message '{msg_id}': {err}"
                self.logger.error(error_msg)
                summary.errors.append(error_msg)
                continue

            # Extract internalDate and convert to local timezone
            internal_ms = msg_data.get("internalDate")
            if not internal_ms:
                self.logger.warning(f"Message '{msg_id}' missing internalDate timestamp. Skipping.")
                continue

            try:
                received_dt = parse_gmail_received_datetime(internal_ms, target_timezone=tz_name)
            except Exception as err:
                self.logger.error(f"Failed to parse timestamp '{internal_ms}' for message '{msg_id}': {err}")
                continue

            # Extract ONLY .xlsx attachments (case-insensitive, rejects all other types)
            qualifying_attachments = GmailClient.extract_xlsx_attachments(msg_data, allowed_extensions=allowed_exts)
            if not qualifying_attachments:
                # Email did not contain any .xlsx attachments
                continue

            # Python-side financial year boundary validation
            received_date = received_dt.date()
            if not (fy_info.start_date <= received_date <= fy_info.end_date):
                self.logger.info(
                    f"Skipping message '{msg_id}': received date {received_date.isoformat()} ({tz_name}) "
                    f"is outside active financial year {fy_info.label} "
                    f"({fy_info.start_date.isoformat()} to {fy_info.end_date.isoformat()})."
                )
                summary.attachments_skipped_out_of_bounds += len(qualifying_attachments)
                continue

            summary.qualifying_emails += 1
            summary.attachments_found += len(qualifying_attachments)

            # Process all qualifying .xlsx attachments in the email
            for attachment in qualifying_attachments:
                # Check for duplicate processing
                if self.db.is_attachment_processed(attachment.message_id, attachment.attachment_id):
                    self.logger.debug(
                        f"Skipping duplicate attachment '{attachment.filename}' "
                        f"(MessageID: {attachment.message_id}, AttachmentID: {attachment.attachment_id})."
                    )
                    summary.attachments_skipped_duplicate += 1
                    continue

                # Attempt processing
                try:
                    self.process_attachment(attachment, received_dt)
                    summary.attachments_saved += 1
                except GmailAuthenticationError:
                    raise
                except Exception as err:
                    summary.attachments_failed += 1
                    error_msg = f"Failed processing attachment '{attachment.filename}' (MessageID: {msg_id}): {err}"
                    self.logger.error(
                        f"Archived Attachment FAILED: [MessageID: {msg_id}] "
                        f"[Filename: '{attachment.filename}'] [Error: {err}]"
                    )
                    summary.errors.append(error_msg)
                    self.db.record_failure(
                        message_id=attachment.message_id,
                        attachment_id=attachment.attachment_id,
                        filename=attachment.filename,
                        received_datetime=received_dt.isoformat(),
                        error_message=str(err),
                    )

        self.logger.info(
            f"Gmail Archiving Cycle Finished: Scanned={summary.messages_scanned}, "
            f"QualifyingEmails={summary.qualifying_emails}, Saved={summary.attachments_saved}, "
            f"DuplicatesSkipped={summary.attachments_skipped_duplicate}, "
            f"OutOfBoundsSkipped={summary.attachments_skipped_out_of_bounds}, "
            f"Failed={summary.attachments_failed}."
        )

        return summary

    def run_preview(self, target_date: date | None = None) -> PreviewCycleSummary:
        """Execute a safe, read-only preview of Gmail candidate attachments.

        Inspects candidate messages and qualifying .xlsx attachments, resolves
        Asia/Kolkata dates, financial years, intended destination paths, and duplicate
        status WITHOUT downloading attachment bodies, creating folders, writing
        files, or writing to the database.

        Args:
            target_date: Optional calendar date to evaluate FY bounds for (defaults to current date in timezone).

        Returns:
            PreviewCycleSummary populated with candidate records and execution metrics.
        """
        tz_name = self.config_manager.config.timezone
        eval_date = target_date or get_current_date(tz_name)
        base_query = self.config_manager.config.gmail.query
        max_results = self.config_manager.config.gmail.max_results

        bounded_query, fy_info = build_gmail_fy_search_query(base_query, eval_date, tz_name)

        summary = PreviewCycleSummary(
            query_used=bounded_query,
            fy_label=fy_info.label,
            fy_start=fy_info.start_date.isoformat(),
            fy_end=fy_info.end_date.isoformat(),
        )

        self.logger.info(f"Starting Gmail preview cycle with query: '{bounded_query}'...")

        try:
            message_ids, has_more, estimate = self.gmail.search_messages_with_metadata(
                query=bounded_query,
                max_results=max_results,
            )
        except GmailAuthenticationError:
            raise
        except Exception as err:
            err_msg = f"Failed to search Gmail messages for preview: {err}"
            self.logger.error(err_msg)
            summary.errors.append(err_msg)
            return summary

        summary.messages_matched = len(message_ids)

        if has_more or len(message_ids) >= max_results:
            summary.limitation_notice = (
                f"Configured max-results limit ({max_results}) was reached. "
                "Additional candidate emails exist on Gmail that are not included in this batch. "
                "Query semantics, token pagination, and the max-results limit cap the current preview results."
            )

        for msg_id in message_ids:
            try:
                msg_data = self.gmail.get_message_metadata(msg_id)
            except Exception as err:
                summary.errors.append(f"Failed to retrieve metadata for message '{msg_id}': {err}")
                continue

            internal_ms = msg_data.get("internalDate")
            if not internal_ms:
                continue

            try:
                received_dt = parse_gmail_received_datetime(internal_ms, target_timezone=tz_name)
            except Exception as err:
                summary.errors.append(f"Failed to parse timestamp for message '{msg_id}': {err}")
                continue

            allowed_exts = getattr(self.config_manager.config, "allowed_extensions", (".xlsx",))
            qualifying_attachments = GmailClient.extract_xlsx_attachments(msg_data, allowed_extensions=allowed_exts)
            if not qualifying_attachments:
                continue

            received_date = received_dt.date()
            in_fy = (fy_info.start_date <= received_date <= fy_info.end_date)
            if not in_fy:
                summary.out_of_bounds_attachments += len(qualifying_attachments)

            summary.qualifying_emails += 1
            summary.attachments_found += len(qualifying_attachments)

            headers = msg_data.get("payload", {}).get("headers", [])
            subject = next((h["value"] for h in headers if h.get("name", "").lower() == "subject"), "")
            sender = next((h["value"] for h in headers if h.get("name", "").lower() == "from"), "")

            for att in qualifying_attachments:
                # Read-only destination path resolution: auto_create=False ensures NO directory is created on disk
                dest_dir = self.folder_manager.get_date_folder(received_date, auto_create=False)
                intended_path = resolve_collision_filename(dest_dir, att.filename)

                # Read-only duplicate check
                is_dup = self.db.is_attachment_processed(att.message_id, att.attachment_id)
                if is_dup:
                    summary.duplicate_attachments += 1
                else:
                    summary.new_attachments += 1

                candidate = PreviewAttachmentCandidate(
                    message_id=att.message_id,
                    attachment_id=att.attachment_id,
                    filename=att.filename,
                    size_bytes=att.size_bytes,
                    received_datetime=received_dt,
                    asia_kolkata_date=format_date_folder_name(received_date),
                    financial_year=fy_info.label if in_fy else get_financial_year(received_date).label,
                    intended_archive_path=intended_path,
                    is_duplicate=is_dup,
                    subject=subject,
                    sender=sender,
                    in_financial_year=in_fy,
                )
                summary.candidates.append(candidate)

        self.logger.info(
            f"Gmail Preview Finished: Matched={summary.messages_matched}, "
            f"QualifyingEmails={summary.qualifying_emails}, Attachments={summary.attachments_found}, "
            f"New={summary.new_attachments}, Duplicates={summary.duplicate_attachments}."
        )
        return summary


def run_gmail_processing_cycle(
    config_manager: ConfigManager,
    folder_manager: FolderManager,
    db_manager: DatabaseManager,
    gmail_client: GmailClient,
    logger: logging.Logger | None = None,
    target_date: date | None = None,
) -> ProcessingCycleSummary:
    """Helper entry point to execute a Gmail processing cycle."""
    processor = EmailProcessor(
        config_manager=config_manager,
        folder_manager=folder_manager,
        db_manager=db_manager,
        gmail_client=gmail_client,
        logger=logger,
    )
    return processor.run_cycle(target_date=target_date)


def run_gmail_preview_cycle(
    config_manager: ConfigManager,
    folder_manager: FolderManager,
    db_manager: DatabaseManager,
    gmail_client: GmailClient,
    logger: logging.Logger | None = None,
    target_date: date | None = None,
) -> PreviewCycleSummary:
    """Helper entry point to execute a read-only Gmail preview cycle."""
    processor = EmailProcessor(
        config_manager=config_manager,
        folder_manager=folder_manager,
        db_manager=db_manager,
        gmail_client=gmail_client,
        logger=logger,
    )
    return processor.run_preview(target_date=target_date)

