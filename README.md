# Financial Year Email Archiver (Production Guide: Phase 1, 2 & 3)

A production-grade Python automation system that dynamically generates and maintains a financial-year-based archive hierarchy (April 1 to March 31), automatically ingests qualifying `.xlsx` attachments from Gmail using OAuth 2.0, and operates headlessly as a Windows background service with a local web control panel.

---

## 1. Architecture Overview (Phase 3)

The application is structured for long-term deployment on a private Windows Server accessed by workers via Remote Desktop (RDP). The automation does **not** depend on an active RDP session.

```
Windows Server (Session 0 / Background Service)
│
├── Financial Year Email Archiver Service (app/service.py)
│   │
│   ├── Background Polling Worker (Thread)
│   │   ├── Evaluates Automation State (ENABLED / STOPPED)
│   │   ├── Respects Concurrency Lock
│   │   ├── Executes Gmail Ingestion Cycle (Every N seconds)
│   │   └── Provisions Missing Financial-Year Structures Dynamically
│   │
│   └── Local Web Control Panel (FastAPI + Uvicorn)
│       ├── Bound to 127.0.0.1:8000 (Private Access Only)
│       ├── Real-time Telemetry & KPIs
│       ├── START AUTOMATION / STOP AUTOMATION Controls
│       └── Manual "RUN PROCESSING NOW" Control
│
├── SQLite Database (data/archiver.db)
│   └── Deduplication tracking for Gmail message ID + attachment ID
│
└── Archive Folders (data/archive/)
    └── FY YYYY-YY / Month / DD-MMM-YYYY / *.xlsx
```

---

## 2. Web Control Panel (FastAPI)

The control panel provides a clean, responsive HTML dashboard accessible via standard browser:

- **URL**: `http://127.0.0.1:8000` (or configured host/port)
- **Status Badges**:
  - `Automation: RUNNING` (Green) when enabled
  - `Automation: STOPPED` (Red) when paused
  - `App: Active`
- **Telemetry Displayed**:
  - Active Financial Year (`FY 2026-27`) & Current Date (`07-Oct-2026`) in `Asia/Kolkata`
  - Total Archived `.xlsx` Attachments count
  - Failed Attachments count
  - Last Execution Cycle timestamp & status (`SUCCESS` / `FAILED` / `IDLE`)
  - Last Successful Archive time
  - Background Worker polling interval
  - Recent processing activity table (timestamp, filename, received date, message ID, destination)

### Control Actions:
1. **START AUTOMATION**: Sets `automation.enabled = true` in memory and config. Background polling resumes processing incoming emails.
2. **STOP AUTOMATION**: Sets `automation.enabled = false`. Background worker pauses polling.
   - **Crucial Safety Guarantee**: STOPPING automation does **not** kill the Python process, terminate the web server, modify files, delete archives, or alter SQLite history. The web interface remains fully operational.
3. **RUN PROCESSING NOW**: Triggers one immediate Gmail processing cycle.
   - Rejects execution with HTTP 400 if automation is STOPPED.
   - Rejects execution with HTTP 409 if another cycle is already running (concurrency protection).

---

## 3. Concurrency & Collision Protection

1. **Cycle Mutex Lock**:
   A thread-safe lock (`_cycle_lock`) guarantees that the background worker loop and a manual "RUN NOW" button can **never** execute simultaneous duplicate cycles.
2. **Attachment Deduplication (SQLite)**:
   The database enforces `UNIQUE(message_id, attachment_id)`. Re-polling the mailbox skips previously archived attachments.
3. **File Collision Renaming**:
   If an email on the same date has an attachment with the same filename (`Report.xlsx`), it is saved as `Report (1).xlsx`, `Report (2).xlsx`. Existing files are never overwritten.

---

## 4. Configuration (`config/config.yaml`)

```yaml
# Root archive directory
archive_root: "./data/archive"

# Financial Year Boundary Definitions (April 1 to March 31)
financial_year:
  start_month: 4
  start_day: 1
  end_month: 3
  end_day: 31

# Automation Control & Background Worker Polling
automation:
  enabled: false
  polling_interval_seconds: 60

# Local Web Control Panel
web:
  host: "127.0.0.1"
  port: 8000

# Timezone conversion for Gmail internalDate
timezone: "Asia/Kolkata"

# File filter
archive:
  allowed_extensions:
    - ".xlsx"

# Gmail API Configuration
gmail:
  enabled: true
  credentials_file: "./config/credentials.json"
  token_file: "./config/token.json"
  query: "has:attachment filename:xlsx"
  max_results: 50

# SQLite Processing Database
database:
  db_path: "./data/archiver.db"
```

---

## 5. Local Execution Commands

### Run Full Service (Background Worker + Web UI)
```powershell
python -m app.service
# Or via main:
python -m app.main --serve
```

# One-time Gmail OAuth authentication (safe sign-in, does not process emails or start worker)
python -m app.main --auth-gmail

# Safe Gmail connection check (verifies saved token using users.getProfile without processing)
python -m app.main --check-gmail

# Safe Dry-Run / Preview (inspects candidate .xlsx emails, FY dates, and duplicates without archiving)
python -m app.main --dry-run
# Or with specific evaluation date:
python -m app.main --dry-run --date 2026-10-09

# Run single cycle
python -m app.main

# Check automation status
python -m app.main --status

# Start / stop via CLI
python -m app.main --start
python -m app.main --stop
```

---

## 6. Windows Server Production Deployment (NSSM)

To ensure the archiver runs independently of RDP sessions and starts automatically on system boot, deploy the application as a Windows Service using **NSSM (Non-Sucking Service Manager)**.

### Prerequisites on Windows Server
1. Python 3.11+ installed.
2. Download NSSM from [https://nssm.cc/download](https://nssm.cc/download) and place `nssm.exe` in `C:\Windows\System32\` (or `C:\nssm\`).
3. Complete the initial one-time OAuth authentication to create `config/token.json`.

### Install Service (Automated Script)
Run PowerShell as Administrator:
```powershell
powershell.exe -ExecutionPolicy Bypass -File .\scripts\install_windows_service.ps1
```

### Manual Service Management Commands
```powershell
# Check service status
Get-Service FYEmailArchiverService

# Start service
Start-Service FYEmailArchiverService
# Or via NSSM:
nssm start FYEmailArchiverService

# Stop service
Stop-Service FYEmailArchiverService
# Or via NSSM:
nssm stop FYEmailArchiverService

# Restart service
Restart-Service FYEmailArchiverService
# Or via NSSM:
nssm restart FYEmailArchiverService

# Uninstall service
powershell.exe -ExecutionPolicy Bypass -File .\scripts\uninstall_windows_service.ps1
```

### Viewing Logs
- Application log: `logs/archiver.log`
- Service stdout: `logs/service_stdout.log`
- Service stderr: `logs/service_stderr.log`

---

## 7. Running the Automated Test Suite

All 109 tests execute with mocks and isolated environments. No live Gmail connection is required.

```powershell
python -m pytest -v
```

### Test Breakdown:
- **Core & Financial Year** (`tests/test_financial_year.py`, `test_folder_manager.py`, `test_automation_state.py`): 20 tests
- **Gmail Client, Auth, Dry-Run & Diagnostics** (`tests/test_gmail_auth_cli.py`, `test_gmail_dry_run.py`, `test_gmail_processor.py`, `test_gmail_search_diagnostic.py`): 60 tests
- **Web Control Panel & Concurrency** (`tests/test_phase3_control_panel.py`): 16 tests
- **Requirements Compliance** (`tests/test_requirements_compliance.py`): 13 tests
- **Total: 109 / 109 Passed (100%)**

---

## 8. Backup & Maintenance Policy

1. **`data/archive/`**: Regularly backup this directory using Windows Server Backup, Robocopy, or snapshot tools. The archiver **never deletes or prunes** historical archives.
2. **`data/archiver.db`**: Include in regular file backups. Stores message deduplication records.
3. **`config/credentials.json` & `config/token.json`**: Store in a secure password vault or configuration backup.
4. **Maintenance**: Monitor `logs/archiver.log` periodically for email format anomalies.

---

## 9. Client Server Configuration Checklist

Before going live on the client's production Windows server:

1. [ ] Install Python 3.11+ on the server.
2. [ ] Clone/copy repository to `C:\FinancialYearEmailArchiver` (or desired directory).
3. [ ] Run `python -m pip install -r requirements.txt`.
4. [ ] Place client `credentials.json` into `config/credentials.json`.
5. [ ] Run `python -m app.main --auth-gmail` once interactively from an RDP session to authenticate in browser and generate `config/token.json`.
6. [ ] Install Windows Service via `scripts/install_windows_service.ps1`.
7. [ ] Open browser to `http://127.0.0.1:8000` to verify control panel dashboard is running.
8. [ ] Log out of Remote Desktop session and verify service continues archiving incoming `.xlsx` emails.
