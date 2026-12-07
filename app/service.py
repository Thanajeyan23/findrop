"""Service Runner Module.

Unified runner executing both the independent BackgroundWorker (Gmail polling thread)
and the Uvicorn-hosted FastAPI Web Control Panel in a single long-running service process.
Suitable for direct execution or as a Windows background service.
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path
import sys
import uvicorn

from app.config_manager import ConfigManager
from app.db import DatabaseManager
from app.folder_manager import FolderManager
from app.gmail_client import GmailClient
from app.logger import setup_logger
from app.web.app import create_app
from app.worker import BackgroundWorker


def run_service(
    config_path: Path | str | None = None,
    base_dir: Path | None = None,
    host_override: str | None = None,
    port_override: int | None = None,
) -> None:
    """Initialize and run both background worker and web control panel."""
    project_root = (base_dir or Path(__file__).resolve().parent.parent).resolve()
    cfg_file = Path(config_path or project_root / "config" / "config.yaml").resolve()
    log_directory = project_root / "logs"

    logger = setup_logger(log_dir=log_directory)
    logger.info("============================================================")
    logger.info("Initializing Financial Year Email Archiver Service...")

    config_manager = ConfigManager(config_path=cfg_file, base_dir=project_root, logger=logger)
    folder_manager = FolderManager(archive_root=config_manager.config.archive_root, logger=logger)
    db_manager = DatabaseManager(db_path=config_manager.config.db_path, logger=logger)

    gmail_client = GmailClient(
        credentials_file=config_manager.config.gmail.credentials_file,
        token_file=config_manager.config.gmail.token_file,
        logger=logger,
    )

    worker = BackgroundWorker(
        config_manager=config_manager,
        folder_manager=folder_manager,
        db_manager=db_manager,
        gmail_client=gmail_client,
        logger=logger,
    )

    # Start the independent background polling worker
    worker.start()
    logger.info(f"Background worker started (Polling interval: {config_manager.config.polling_interval_seconds}s).")

    # Create the web application
    app = create_app(worker)

    host = host_override or config_manager.config.web.host
    port = port_override or config_manager.config.web.port

    logger.info(f"Starting Web Control Panel on http://{host}:{port} ...")
    logger.info("============================================================")

    try:
        # Run Uvicorn server (blocks until service stops)
        uvicorn.run(
            app,
            host=host,
            port=port,
            log_level="info",
            access_log=False,
        )
    except (KeyboardInterrupt, SystemExit):
        logger.info("Shutdown signal received.")
    finally:
        logger.info("Stopping background worker...")
        worker.stop()
        logger.info("Financial Year Email Archiver Service shutdown complete.")


def main() -> None:
    """CLI entry point for running the service."""
    parser = argparse.ArgumentParser(
        description="Run Financial Year Email Archiver Service (Background Worker + Web UI)."
    )
    parser.add_argument("--config", type=Path, default=None, help="Path to config.yaml")
    parser.add_argument("--host", type=str, default=None, help="Host address for Web UI")
    parser.add_argument("--port", type=int, default=None, help="Port for Web UI")

    args = parser.parse_args()
    run_service(
        config_path=args.config,
        host_override=args.host,
        port_override=args.port,
    )


if __name__ == "__main__":
    main()
