"""FastAPI Application for Financial Year Email Archiver Control Panel.

Provides a clean, lightweight HTML dashboard and REST endpoints for controlling
automation state (START / STOP), triggering manual processing, and inspecting health.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates

from app.worker import BackgroundWorker

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"


def create_app(worker: BackgroundWorker) -> FastAPI:
    """Create and configure the FastAPI control panel application.

    Args:
        worker: Initialized BackgroundWorker instance.

    Returns:
        Configured FastAPI application.
    """
    app = FastAPI(
        title="Financial Year Email Archiver Control Panel",
        description="Local web dashboard for monitoring and managing the background archiver service.",
        version="1.0.0",
    )

    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    logger = worker.logger or logging.getLogger("FYEmailArchiver")

    @app.get("/", response_class=HTMLResponse)
    def get_dashboard(request: Request) -> HTMLResponse:
        """Render the main control panel HTML dashboard."""
        status_info = worker.get_health_status()
        history = worker.db.get_history(limit=25)

        context = {
            "request": request,
            "status": {
                "automation_enabled": status_info.automation_enabled,
                "current_date_formatted": status_info.current_date_formatted,
                "current_fy_label": status_info.current_fy_label,
                "worker_alive": status_info.worker_alive,
                "is_cycle_running": status_info.is_cycle_running,
                "last_cycle_timestamp": status_info.last_cycle_timestamp,
                "last_success_timestamp": status_info.last_success_timestamp,
                "last_cycle_status": status_info.last_cycle_status,
                "total_attachments_saved": status_info.total_attachments_saved,
                "total_attachments_failed": status_info.total_attachments_failed,
                "connected_email": status_info.connected_email,
                "last_error": status_info.last_error,
                "polling_interval": worker.config_manager.config.polling_interval_seconds,
                "timezone": worker.config_manager.config.timezone,
            },
            "history": history,
        }
        return templates.TemplateResponse(
            request=request,
            name="dashboard.html",
            context=context,
        )

    @app.get("/api/status")
    def get_status_json() -> dict[str, Any]:
        """Return application and automation health telemetry as JSON."""
        health = worker.get_health_status()
        return {
            "app_alive": health.app_alive,
            "worker_alive": health.worker_alive,
            "automation_enabled": health.automation_enabled,
            "is_cycle_running": health.is_cycle_running,
            "current_date": health.current_date_formatted,
            "current_financial_year": health.current_fy_label,
            "last_cycle_timestamp": health.last_cycle_timestamp,
            "last_success_timestamp": health.last_success_timestamp,
            "last_cycle_status": health.last_cycle_status,
            "total_attachments_saved": health.total_attachments_saved,
            "total_attachments_failed": health.total_attachments_failed,
            "last_error": health.last_error,
            "connected_email": health.connected_email,
        }

    @app.post("/api/automation/start")
    def start_automation_endpoint() -> dict[str, Any]:
        """Start / enable the automated archiving cycle."""
        logger.info("Control Panel Action: User requested START AUTOMATION.")
        worker.config_manager.start_automation(persist=True)
        return {
            "success": True,
            "message": "Automation has been ENABLED. The background service is now allowed to process incoming emails.",
            "automation_enabled": True,
        }

    @app.post("/api/automation/stop")
    def stop_automation_endpoint() -> dict[str, Any]:
        """Stop / pause the automated archiving cycle without terminating the host process."""
        logger.info("Control Panel Action: User requested STOP AUTOMATION.")
        worker.config_manager.stop_automation(persist=True)
        return {
            "success": True,
            "message": "Automation has been STOPPED (Paused). Background polling will not process new emails while the control panel remains active.",
            "automation_enabled": False,
        }

    @app.post("/api/automation/run-now")
    def run_now_endpoint() -> dict[str, Any]:
        """Trigger an immediate processing cycle, strictly if automation is enabled."""
        logger.info("Control Panel Action: User requested RUN PROCESSING NOW.")

        if not worker.config_manager.is_automation_enabled():
            logger.warning("Manual run rejected: Automation is currently disabled.")
            return JSONResponse(
                status_code=status.HTTP_400_BAD_REQUEST,
                content={
                    "success": False,
                    "message": "Cannot run manual processing while automation is STOPPED. Please click START AUTOMATION first.",
                },
            )

        if worker.is_cycle_running:
            logger.warning("Manual run rejected: Another cycle is already actively running.")
            return JSONResponse(
                status_code=status.HTTP_409_CONFLICT,
                content={
                    "success": False,
                    "message": "A processing cycle is already in progress. Concurrent duplicate execution prevented.",
                },
            )

        success, msg, summary = worker.run_single_cycle(triggered_by="manual_web_control")
        return {
            "success": success,
            "message": msg,
            "details": {
                "scanned": summary.messages_scanned if summary else 0,
                "saved": summary.attachments_saved if summary else 0,
                "duplicates_skipped": summary.attachments_skipped_duplicate if summary else 0,
                "failed": summary.attachments_failed if summary else 0,
            } if summary else {},
        }

    @app.get("/api/history")
    def get_history_json() -> list[dict[str, Any]]:
        """Return recent processing history records from SQLite."""
        records = worker.db.get_history(limit=50)
        return [
            {
                "message_id": r.message_id,
                "attachment_id": r.attachment_id,
                "filename": r.filename,
                "received_datetime": r.received_datetime,
                "destination_path": r.destination_path,
                "processed_at": r.processed_at,
                "status": r.status,
                "error_message": r.error_message,
            }
            for r in records
        ]

    return app
