"""Logging configuration for Financial Year Email Archiver.

Provides unified file and console logging adhering to production standards.
Logs startup, shutdown, state transitions, folder generation, and runtime errors.
"""

from __future__ import annotations

import logging
from pathlib import Path
import sys

LOGGER_NAME = "FYEmailArchiver"


def setup_logger(
    log_dir: Path | str | None = None,
    log_file_name: str = "archiver.log",
    log_level: int = logging.INFO,
) -> logging.Logger:
    """Configure and return the application logger.

    Args:
        log_dir: Directory where log files are stored. Defaults to ./logs.
        log_file_name: Name of the log file.
        log_level: Logging severity level.

    Returns:
        Configured logging.Logger instance.
    """
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(log_level)

    # Prevent duplicate handlers if re-initialized
    if logger.handlers:
        return logger

    formatter = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # Console Handler (stdout)
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setLevel(log_level)
    stream_handler.setFormatter(formatter)
    logger.addHandler(stream_handler)

    # File Handler
    if log_dir is not None:
        target_dir = Path(log_dir).resolve()
        target_dir.mkdir(parents=True, exist_ok=True)
        log_file_path = target_dir / log_file_name

        file_handler = logging.FileHandler(filename=str(log_file_path), encoding="utf-8")
        file_handler.setLevel(log_level)
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

    return logger


def get_logger() -> logging.Logger:
    """Retrieve the application logger."""
    return logging.getLogger(LOGGER_NAME)
