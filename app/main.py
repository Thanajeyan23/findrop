"""Main entry point and orchestrator for Financial Year Email Archiver.

Coordinates configuration loading, financial year detection, folder hierarchy
generation, automation state checks, logging, and Gmail attachment archiving.
"""

from __future__ import annotations

import argparse
from datetime import date, datetime
import logging
from pathlib import Path
import sys

from app.config_manager import ConfigManager
from app.date_utils import get_current_date
from app.db import DatabaseManager
from app.email_processor import (
    EmailProcessor,
    run_gmail_preview_cycle,
    run_gmail_processing_cycle,
)
from app.financial_year import get_financial_year
from app.folder_manager import FolderManager
from app.gmail_client import GmailAuthenticationError, GmailClient
from app.logger import setup_logger
from app.models import (
    FinancialYearInfo,
    FolderCreationResult,
    PreviewCycleSummary,
    ProcessingCycleSummary,
)

# Global references for service/control interface access
_config_manager: ConfigManager | None = None
_folder_manager: FolderManager | None = None
_db_manager: DatabaseManager | None = None
_gmail_client: GmailClient | None = None
_logger: logging.Logger | None = None


def get_components(
    config_path: Path | str | None = None,
    base_dir: Path | None = None,
) -> tuple[ConfigManager, FolderManager, DatabaseManager, logging.Logger]:
    """Retrieve or initialize the core application components.

    Args:
        config_path: Path to config.yaml (defaults to ./config/config.yaml).
        base_dir: Base project root (defaults to parent of app/).

    Returns:
        Tuple of (ConfigManager, FolderManager, DatabaseManager, logging.Logger).
    """
    global _config_manager, _folder_manager, _db_manager, _logger

    if _config_manager is None or _folder_manager is None or _db_manager is None or _logger is None:
        project_root = (base_dir or Path(__file__).resolve().parent.parent).resolve()
        cfg_file = Path(config_path or project_root / "config" / "config.yaml").resolve()
        log_directory = project_root / "logs"

        _logger = setup_logger(log_dir=log_directory)
        _config_manager = ConfigManager(config_path=cfg_file, base_dir=project_root, logger=_logger)
        _folder_manager = FolderManager(archive_root=_config_manager.config.archive_root, logger=_logger)
        _db_manager = DatabaseManager(db_path=_config_manager.config.db_path, logger=_logger)

    return _config_manager, _folder_manager, _db_manager, _logger


def get_gmail_client(
    config_manager: ConfigManager | None = None,
    logger: logging.Logger | None = None,
) -> GmailClient:
    """Retrieve or initialize the Gmail client."""
    global _gmail_client
    if _gmail_client is None:
        cfg = config_manager or _config_manager
        assert cfg is not None
        log = logger or _logger
        _gmail_client = GmailClient(
            credentials_file=cfg.config.gmail.credentials_file,
            token_file=cfg.config.gmail.token_file,
            logger=log,
        )
    return _gmail_client


def authenticate_gmail(
    config_manager: ConfigManager | None = None,
    logger: logging.Logger | None = None,
    gmail_client: GmailClient | None = None,
) -> bool:
    """Perform one-time interactive Gmail OAuth authentication.

    Initializes the Gmail client and triggers its OAuth sign-in flow.
    Saves the token to the configured token path.
    Does NOT search messages, download attachments, create archive files,
    or start the background worker.

    Args:
        config_manager: Optional ConfigManager instance.
        logger: Optional logger instance.
        gmail_client: Optional GmailClient instance.

    Returns:
        True if authentication succeeded, False otherwise.
    """
    cfg = config_manager or _config_manager
    log = logger or _logger
    client = gmail_client or get_gmail_client(config_manager=cfg, logger=log)

    if log:
        log.info("Initiating one-time Gmail OAuth 2.0 authentication flow...")
    print("\nInitiating Gmail OAuth 2.0 authorization...")

    try:
        client.authenticate()
        email = client.get_connected_email() or "Authorized Account"
        print(f"\nSUCCESS: Authenticated and connected to Gmail: {email}")
        print(f"Token saved to: {client.token_file}")
        print("The background service and control panel can now archive emails from this account.\n")
        if log:
            log.info(f"Gmail OAuth authentication successful for account: {email}")
        return True
    except Exception as err:
        print(f"\nERROR: Authentication failed: {err}\n")
        if log:
            log.error(f"Gmail authentication failed: {err}")
        return False


def _sanitize_error_message(error_str: str) -> str:
    """Sanitize error messages to prevent exposing credentials, secrets, or raw tokens."""
    import re

    # Redact common credential fields
    sanitized = re.sub(
        r"(client_secret|access_token|refresh_token)[\"']?\s*[:=]\s*[\"']?[^,\s\"']+",
        r"\1: [REDACTED]",
        error_str,
        flags=re.IGNORECASE,
    )
    # Redact Google OAuth bearer tokens
    sanitized = re.sub(r"ya29\.[a-zA-Z0-9_-]+", "[REDACTED_TOKEN]", sanitized)

    # Pick the most meaningful line
    lines = [line.strip() for line in sanitized.splitlines() if line.strip()]
    return lines[0] if lines else "Unknown error"


def check_gmail_connection(
    config_manager: ConfigManager | None = None,
    logger: logging.Logger | None = None,
    gmail_client: GmailClient | None = None,
) -> bool:
    """Verify Gmail API connection using saved OAuth token.

    Loads the saved OAuth token from the configured token path and performs only
    a single users.getProfile(userId='me') request to verify connectivity and access.
    Does NOT search or list emails, download attachments, create archive files,
    or start the background worker.

    Args:
        config_manager: Optional ConfigManager instance.
        logger: Optional logger instance.
        gmail_client: Optional GmailClient instance.

    Returns:
        True if connection check succeeded, False otherwise.
    """
    cfg = config_manager or _config_manager
    log = logger or _logger
    client = gmail_client or get_gmail_client(config_manager=cfg, logger=log)

    if log:
        log.info("Performing Gmail API connection check (users.getProfile)...")
    print("\nChecking Gmail connection...")

    try:
        profile = client.check_connection()
        email = profile.get("emailAddress", "Unknown")
        token_path = getattr(client, "token_file", "Configured token path")
        print("\nSUCCESS: Gmail connection verified successfully!")
        print(f"Authenticated Account : {email}")
        print(f"Token Path            : {token_path}")
        print("Gmail API Access      : Verified (users.getProfile)\n")
        if log:
            log.info(f"Gmail connection verified successfully for account: {email}")
        return True
    except Exception as err:
        sanitized_err = _sanitize_error_message(str(err))
        token_path = getattr(client, "token_file", "Configured token path")
        print(f"\nERROR: Gmail connection check failed: {sanitized_err}")
        print(f"Token Path            : {token_path}")
        print("Action Required       : Run 'python -m app.main --auth-gmail' to authenticate.\n")
        if log:
            log.warning(f"Gmail connection check failed: {sanitized_err}")
        return False


def run_preview_command(
    config_manager: ConfigManager | None = None,
    folder_manager: FolderManager | None = None,
    db_manager: DatabaseManager | None = None,
    gmail_client: GmailClient | None = None,
    logger: logging.Logger | None = None,
    target_date: date | None = None,
) -> PreviewCycleSummary | None:
    """Execute a dry-run preview of candidate emails without downloading or archiving."""
    cfg = config_manager or _config_manager
    fld = folder_manager or _folder_manager
    db_m = db_manager or _db_manager
    log = logger or _logger
    client = gmail_client or get_gmail_client(config_manager=cfg, logger=log)

    if cfg is None or fld is None or db_m is None:
        raise ValueError("Core components must be initialized for preview.")

    tz_name = cfg.config.timezone
    eval_date = target_date or get_current_date(tz_name)

    print("\n" + "=" * 80)
    print("           GMAIL ATTACHMENT PROCESSING PREVIEW (DRY-RUN)")
    print("=" * 80)
    print(f"Evaluation Date        : {eval_date.isoformat()} ({tz_name})")
    print(f"Base Query Configured  : {cfg.config.gmail.query}")
    print(f"Max Results Setting    : {cfg.config.gmail.max_results}")
    status_label = "ENABLED" if cfg.is_automation_enabled() else "DISABLED (Paused, Unchanged)"
    print(f"Automation Status      : {status_label}")
    print("Operation Mode         : READ-ONLY (No downloads, no disk writes, no DB updates)")
    print("=" * 80 + "\n")

    try:
        summary = run_gmail_preview_cycle(
            config_manager=cfg,
            folder_manager=fld,
            db_manager=db_m,
            gmail_client=client,
            logger=log,
            target_date=eval_date,
        )
    except GmailAuthenticationError as auth_err:
        print(f"\nERROR: Gmail authentication required: {auth_err}")
        print("Tip: Run 'python -m app.main --auth-gmail' to authorize access.\n")
        return None
    except Exception as err:
        print(f"\nERROR during Gmail preview: {err}\n")
        return None

    print("SEARCH & BOUNDARY METRICS:")
    print(f"  Target Financial Year  : {summary.fy_label} ({summary.fy_start} to {summary.fy_end})")
    print(f"  Bounded Gmail Query    : {summary.query_used}")
    print(f"  Candidate Messages     : {summary.messages_matched}")
    print(f"  Qualifying Emails      : {summary.qualifying_emails}")
    print(f"  Total .xlsx Attachments: {summary.attachments_found}")
    print(f"    - New (To Archive)   : {summary.new_attachments}")
    print(f"    - Duplicates (Skip)  : {summary.duplicate_attachments}")
    if summary.out_of_bounds_attachments:
        print(f"    - Outside FY Bounds  : {summary.out_of_bounds_attachments}")

    print("\n" + "-" * 80)
    print("CANDIDATE ATTACHMENTS:")
    print("-" * 80)

    if not summary.candidates:
        print("  No qualifying .xlsx attachments found matching this criteria.")
    else:
        for idx, cand in enumerate(summary.candidates, start=1):
            dup_tag = "[DUPLICATE - ALREADY ARCHIVED]" if cand.is_duplicate else "[NEW - ELIGIBLE FOR ARCHIVE]"
            fy_tag = f"{cand.financial_year} (In Bounds)" if cand.in_financial_year else f"{cand.financial_year} (OUT OF FY BOUNDS)"
            print(f"\n  {idx}. {cand.filename} ({cand.size_bytes:,} bytes) {dup_tag}")
            print(f"     Message ID    : {cand.message_id}")
            if cand.subject:
                print(f"     Subject       : {cand.subject}")
            if cand.sender:
                print(f"     From          : {cand.sender}")
            rec_str = cand.received_datetime.strftime('%Y-%m-%d %H:%M:%S')
            print(f"     Received Date : {rec_str} ({cand.asia_kolkata_date})")
            print(f"     Financial Year: {fy_tag}")
            print(f"     Intended Path : {cand.intended_archive_path}")

    print("\n" + "=" * 80)
    if summary.limitation_notice:
        print("LIMITATION NOTICE:")
        print(f"  {summary.limitation_notice}")
        print("-" * 80)
    print("QUERY SEMANTICS & ACCURACY NOTE:")
    print("  Gmail 'after:'/'before:' query bounds filter according to UTC timestamps.")
    print("  All candidate attachments are strictly evaluated against Asia/Kolkata dates and")
    print("  validated Python-side to ensure 100% financial year boundary fidelity.")
    print("=" * 80 + "\n")

    return summary


def run_diagnostic_search_command(
    config_manager: ConfigManager | None = None,
    gmail_client: GmailClient | None = None,
    logger: logging.Logger | None = None,
    target_date: date | None = None,
    max_diagnostic_limit: int = 100,
) -> dict[str, Any] | None:
    """Execute safe comparative Gmail query diagnostic without downloading or archiving."""
    cfg = config_manager or _config_manager
    log = logger or _logger
    client = gmail_client or get_gmail_client(config_manager=cfg, logger=log)

    if cfg is None:
        raise ValueError("ConfigManager required for diagnostic search.")

    tz_name = cfg.config.timezone
    eval_date = target_date or get_current_date(tz_name)
    base_query = cfg.config.gmail.query

    # Derive FY-bounded query using existing financial-year logic
    from app.email_processor import build_gmail_fy_search_query
    bounded_query, fy_info = build_gmail_fy_search_query(base_query, eval_date, tz_name)

    print("\n" + "=" * 80)
    print("                    GMAIL SEARCH QUERY DIAGNOSTIC")
    print("=" * 80)
    print(f"Evaluation Date        : {eval_date.isoformat()} ({tz_name})")
    print(f"Target Financial Year  : {fy_info.label} ({fy_info.start_date} to {fy_info.end_date})")
    print(f"Diagnostic Scan Limit  : {max_diagnostic_limit} message IDs max per query (Page size: 100)")
    status_label = "ENABLED" if cfg.is_automation_enabled() else "DISABLED (Paused, Unchanged)"
    print(f"Automation Status      : {status_label}")
    print("Operation Mode         : READ-ONLY METADATA (No downloads, no disk writes, no DB updates)")
    print("=" * 80 + "\n")

    try:
        # Run Query 1: Unbounded base query
        print(f"Running Query 1 (Unbounded): '{base_query}' ...")
        res1 = client.diagnostic_search_messages(
            query=base_query,
            max_total=max_diagnostic_limit,
        )

        # Run Query 2: FY-bounded query
        print(f"Running Query 2 (FY-Bounded): '{bounded_query}' ...")
        res2 = client.diagnostic_search_messages(
            query=bounded_query,
            max_total=max_diagnostic_limit,
        )
    except GmailAuthenticationError as auth_err:
        print(f"\nERROR: Gmail authentication required: {auth_err}")
        print("Tip: Run 'python -m app.main --auth-gmail' to authorize access.\n")
        return None
    except Exception as err:
        print(f"\nERROR during diagnostic search: {err}\n")
        return None

    print("\n" + "-" * 80)
    print("DIAGNOSTIC SEARCH RESULTS:")
    print("-" * 80)

    print("\n[QUERY 1 - UNBOUNDED / ALL DATES]")
    print(f"  Query String         : {res1['query']}")
    print(f"  Message IDs Found    : {res1['count']}")
    est1_str = str(res1['result_size_estimate']) if res1['result_size_estimate'] is not None else "N/A"
    print(f"  Result Size Estimate : {est1_str}")
    more1_str = "YES (Additional messages exist beyond limit)" if res1['has_more'] else "No (All matching retrieved)"
    print(f"  Additional Pages     : {more1_str}")
    print(f"  API Pages Fetched    : {res1['pages_fetched']}")

    print(f"\n[QUERY 2 - FY-BOUNDED / {fy_info.label}]")
    print(f"  Query String         : {res2['query']}")
    print(f"  Message IDs Found    : {res2['count']}")
    est2_str = str(res2['result_size_estimate']) if res2['result_size_estimate'] is not None else "N/A"
    print(f"  Result Size Estimate : {est2_str}")
    more2_str = "YES (Additional messages exist beyond limit)" if res2['has_more'] else "No (All matching retrieved)"
    print(f"  Additional Pages     : {more2_str}")
    print(f"  API Pages Fetched    : {res2['pages_fetched']}")

    print("\n[COMPARISON SUMMARY]")
    print(f"  Total In Inbox (All Dates)    : {res1['count']} message ID(s)" + (" (at limit)" if res1['has_more'] else ""))
    print(f"  Within Target {fy_info.label}         : {res2['count']} message ID(s)" + (" (at limit)" if res2['has_more'] else ""))
    diff = max(0, res1['count'] - res2['count'])
    print(f"  Difference (Outside Bounds)   : {diff} message ID(s) filtered out")

    print("\n" + "=" * 80)
    print("LIMITATIONS & QUERY SEMANTICS:")
    print(f"  1. Diagnostic Limit: Results capped at {max_diagnostic_limit} message IDs per query")
    print("     to avoid excessive API scanning. Use '--diag-limit <N>' to adjust.")
    if res1['has_more'] or res2['has_more']:
        print("     NOTICE: Query hit the diagnostic limit. Total count in mailbox is higher.")
    print("  2. Gmail Result Estimates: 'resultSizeEstimate' is an index approximation")
    print("     and can vary from exact counts returned by pagination.")
    print("  3. Query Semantics: 'after:'/'before:' operators in Gmail evaluate calendar")
    print("     days in UTC. Precision timezone boundaries (Asia/Kolkata) are verified")
    print("     Python-side during preview and processing cycles.")
    print("=" * 80 + "\n")

    return {
        "unbounded": res1,
        "fy_bounded": res2,
        "fy_info": fy_info,
        "eval_date": eval_date,
    }


def reset_components() -> None:
    """Reset cached global component instances (useful for testing)."""
    global _config_manager, _folder_manager, _db_manager, _gmail_client, _logger
    _config_manager = None
    _folder_manager = None
    _db_manager = None
    _gmail_client = None
    _logger = None


def is_automation_enabled() -> bool:
    """Check whether automation processing is enabled."""
    cfg_mgr, _, _, _ = get_components()
    return cfg_mgr.is_automation_enabled()


def start_automation(persist: bool = True) -> None:
    """Enable automation processing.

    The email-processing automation is allowed to run.
    """
    cfg_mgr, _, _, logger = get_components()
    cfg_mgr.start_automation(persist=persist)
    logger.info("Application state updated: Automation ENABLED.")


def stop_automation(persist: bool = True) -> None:
    """Disable automation processing while keeping the application running.

    The email-processing automation must stop processing new emails automatically,
    while the application and control interface remain available.
    """
    cfg_mgr, _, _, logger = get_components()
    cfg_mgr.stop_automation(persist=persist)
    logger.info("Application state updated: Automation DISABLED (Paused).")


def run_archiver_cycle(
    target_date: date | None = None,
    process_gmail: bool = True,
) -> tuple[FolderCreationResult, ProcessingCycleSummary | None]:
    """Execute a single archiver check, folder management, and Gmail processing cycle.

    Steps:
        1. Determine target date (defaults to today).
        2. Detect current financial year.
        3. Ensure the financial-year folder hierarchy exists (create if missing).
        4. If automation is enabled, trigger Gmail attachment ingestion.
        5. If automation is disabled, log that email processing is paused.

    Args:
        target_date: Date to evaluate (defaults to current system date).
        process_gmail: If True, executes Gmail ingestion cycle if enabled.

    Returns:
        Tuple of (FolderCreationResult, Optional[ProcessingCycleSummary]).
    """
    cfg_mgr, fld_mgr, db_mgr, logger = get_components()
    eval_date = target_date or get_current_date(cfg_mgr.config.timezone)

    logger.info("=" * 60)
    logger.info(f"Starting Archiver Cycle for date: {eval_date.isoformat()}")

    # Step 1: Detect financial year
    fy_info: FinancialYearInfo = get_financial_year(eval_date)
    logger.info(
        f"Financial year detected: '{fy_info.label}' "
        f"({fy_info.start_date.isoformat()} to {fy_info.end_date.isoformat()}, "
        f"Total days={fy_info.days_count}, LeapYear={fy_info.has_leap_day})"
    )

    # Step 2: Ensure folder hierarchy exists
    creation_result: FolderCreationResult = fld_mgr.ensure_fy_structure(fy_info)
    logger.info(
        f"Hierarchy verification complete: {creation_result.date_folders_created} new date folder(s) created, "
        f"{creation_result.date_folders_already_existed} existing date folder(s) verified."
    )

    gmail_summary: ProcessingCycleSummary | None = None

    # Step 3: Check automation status for email ingestion
    if cfg_mgr.is_automation_enabled():
        logger.info("Automation is ENABLED: Checking incoming email attachments...")

        if process_gmail and cfg_mgr.config.gmail.enabled:
            gmail_client = get_gmail_client(config_manager=cfg_mgr, logger=logger)
            try:
                gmail_summary = run_gmail_processing_cycle(
                    config_manager=cfg_mgr,
                    folder_manager=fld_mgr,
                    db_manager=db_mgr,
                    gmail_client=gmail_client,
                    logger=logger,
                    target_date=eval_date,
                )
            except GmailAuthenticationError as auth_err:
                logger.warning(
                    f"Gmail OAuth credentials not configured: {auth_err}. "
                    "Skipping live Gmail poll. (Refer to README to configure credentials.json)."
                )
            except Exception as unhandled_err:
                logger.error(f"Unexpected error in Gmail processing cycle: {unhandled_err}", exc_info=True)
    else:
        logger.info(
            "Automation is DISABLED: Email processing is currently paused. "
            "Folder structure remains ready for when automation is resumed."
        )

    logger.info("Archiver Cycle finished successfully.")
    logger.info("=" * 60)

    return creation_result, gmail_summary


def main(argv: list[str] | None = None) -> None:
    """CLI entry point for Financial Year Email Archiver."""
    parser = argparse.ArgumentParser(
        description="Financial Year Email Archiver - Phase 1 & 2 Engine."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Path to custom config.yaml",
    )
    parser.add_argument(
        "--date",
        type=str,
        default=None,
        help="Evaluate a specific date in YYYY-MM-DD format (defaults to today)",
    )
    parser.add_argument(
        "--start",
        action="store_true",
        help="Enable automation processing",
    )
    parser.add_argument(
        "--stop",
        action="store_true",
        help="Disable automation processing (pause)",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="Display current automation control status",
    )
    parser.add_argument(
        "--skip-gmail",
        action="store_true",
        help="Skip Gmail processing during this cycle",
    )
    parser.add_argument(
        "--serve",
        action="store_true",
        help="Run as full service (Background Worker + Web Control Panel)",
    )
    parser.add_argument(
        "--check-gmail",
        action="store_true",
        help="Check Gmail connection using saved OAuth token without processing emails",
    )
    parser.add_argument(
        "--dry-run",
        "--preview",
        action="store_true",
        dest="dry_run",
        help="Preview candidate emails and attachments without downloading or archiving files",
    )
    parser.add_argument(
        "--diag-search",
        "--search-diag",
        action="store_true",
        dest="diag_search",
        help="Run safe diagnostic comparison between unbounded and FY-bounded Gmail search queries",
    )
    parser.add_argument(
        "--diag-limit",
        type=int,
        default=100,
        help="Maximum message IDs to scan per query during search diagnostic (default: 100)",
    )
    parser.add_argument(
        "--auth-gmail",
        action="store_true",
        help="Perform one-time interactive Gmail OAuth authentication without processing emails",
    )
    parser.add_argument(
        "--auth",
        action="store_true",
        help="Perform interactive browser OAuth authorization for a Gmail account (alias for --auth-gmail)",
    )

    args = parser.parse_args(argv)

    if args.serve:
        from app.service import run_service
        run_service(config_path=args.config)
        return

    project_root = (Path(__file__).resolve().parent.parent).resolve()
    cfg_file = Path(args.config or project_root / "config" / "config.yaml").resolve()
    log_directory = project_root / "logs"

    if args.check_gmail:
        logger = setup_logger(log_dir=log_directory)
        cfg_mgr = ConfigManager(config_path=cfg_file, base_dir=project_root, logger=logger)
        logger.info("Application startup initiated (Gmail Connection Check Mode).")
        try:
            success = check_gmail_connection(config_manager=cfg_mgr, logger=logger)
            if not success:
                sys.exit(1)
        finally:
            logger.info("Application shutdown complete.")
        return

    if args.auth_gmail or args.auth:
        logger = setup_logger(log_dir=log_directory)
        cfg_mgr = ConfigManager(config_path=cfg_file, base_dir=project_root, logger=logger)
        logger.info("Application startup initiated (Gmail Auth Mode).")
        try:
            success = authenticate_gmail(config_manager=cfg_mgr, logger=logger)
            if not success:
                sys.exit(1)
        finally:
            logger.info("Application shutdown complete.")
        return

    if args.dry_run:
        eval_date: date | None = None
        if args.date:
            try:
                eval_date = datetime.strptime(args.date, "%Y-%m-%d").date()
            except ValueError:
                logger = setup_logger(log_dir=log_directory)
                logger.error(f"Invalid date format '{args.date}'. Expected YYYY-MM-DD.")
                sys.exit(1)

        cfg_mgr, fld_mgr, db_mgr, logger = get_components(config_path=args.config)
        logger.info("Application startup initiated (Dry-Run / Preview Mode).")
        try:
            summary = run_preview_command(
                config_manager=cfg_mgr,
                folder_manager=fld_mgr,
                db_manager=db_mgr,
                gmail_client=get_gmail_client(config_manager=cfg_mgr, logger=logger),
                logger=logger,
                target_date=eval_date,
            )
            if summary is None and not cfg_mgr.config.gmail.token_file.exists():
                sys.exit(1)
        finally:
            logger.info("Application shutdown complete.")
        return

    if args.diag_search:
        eval_date: date | None = None
        if args.date:
            try:
                eval_date = datetime.strptime(args.date, "%Y-%m-%d").date()
            except ValueError:
                logger = setup_logger(log_dir=log_directory)
                logger.error(f"Invalid date format '{args.date}'. Expected YYYY-MM-DD.")
                sys.exit(1)

        logger = setup_logger(log_dir=log_directory)
        cfg_mgr = ConfigManager(config_path=cfg_file, base_dir=project_root, logger=logger)
        logger.info("Application startup initiated (Gmail Search Diagnostic Mode).")
        try:
            res = run_diagnostic_search_command(
                config_manager=cfg_mgr,
                gmail_client=get_gmail_client(config_manager=cfg_mgr, logger=logger),
                logger=logger,
                target_date=eval_date,
                max_diagnostic_limit=args.diag_limit,
            )
            if res is None and not cfg_mgr.config.gmail.token_file.exists():
                sys.exit(1)
        finally:
            logger.info("Application shutdown complete.")
        return

    cfg_mgr, fld_mgr, db_mgr, logger = get_components(config_path=args.config)
    logger.info("Application startup initiated.")

    try:

        if args.start:
            start_automation(persist=True)
            print("Automation has been ENABLED.")
            return

        if args.stop:
            stop_automation(persist=True)
            print("Automation has been DISABLED (Paused).")
            return

        if args.status:
            state_str = "ENABLED" if is_automation_enabled() else "DISABLED (Paused)"
            print(f"Current Automation Status: {state_str}")
            return

        eval_date: date | None = None
        if args.date:
            try:
                eval_date = datetime.strptime(args.date, "%Y-%m-%d").date()
            except ValueError:
                logger.error(f"Invalid date format '{args.date}'. Expected YYYY-MM-DD.")
                sys.exit(1)

        run_archiver_cycle(target_date=eval_date, process_gmail=not args.skip_gmail)

    except Exception as err:
        logger.critical(f"Unhandled error in main execution: {err}", exc_info=True)
        sys.exit(1)
    finally:
        logger.info("Application shutdown complete.")


if __name__ == "__main__":
    main()
