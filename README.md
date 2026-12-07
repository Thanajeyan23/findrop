# FinDrop – Automated Financial Report Archiver

**FinDrop** automatically checks a Gmail inbox for Excel (`.xlsx`) email attachments and files each spreadsheet into an organized **Indian Financial Year** folder hierarchy (`FY YYYY-YY / Month / DD-MMM-YYYY`), while giving you a local web dashboard to monitor and control everything.

It is built in Python to run either interactively on your computer or headlessly in the background as a Windows Service—with zero duplicate downloads and zero overwritten files.

---

## Table of Contents

1. [What FinDrop Does (Plain Overview)](#1-what-findrop-does-plain-overview)
2. [How Files Are Organized](#2-how-files-are-organized)
3. [Project Folder Structure](#3-project-folder-structure)
4. [Prerequisites](#4-prerequisites)
5. [Step-by-Step Setup Guide (From Scratch)](#5-step-by-step-setup-guide-from-scratch)
6. [Configuration Reference (`config/config.yaml`)](#6-configuration-reference-configconfigyaml)
7. [Running FinDrop & Using the Web Control Panel](#7-running-findrop--using-the-web-control-panel)
8. [All CLI Commands Reference](#8-all-cli-commands-reference)
9. [Deploying as a 24/7 Windows Background Service (NSSM)](#9-deploying-as-a-247-windows-background-service-nssm)
10. [Safety, Deduplication & Reliability Guarantees](#10-safety-deduplication--reliability-guarantees)
11. [Running the Automated Test Suite](#11-running-the-automated-test-suite)
12. [Troubleshooting & Backup Policy](#12-troubleshooting--backup-policy)

---

## 1. What FinDrop Does (Plain Overview)

1. **Reads Gmail Safely (Read-Only):** Connects to your Gmail account using Google OAuth 2.0 (`gmail.readonly` permission—it never modifies, deletes, or sends emails).
2. **Filters Strictly for `.xlsx` Files:** Picks up `.xlsx` attachments (case-insensitive, including `.XLSX`) and ignores `.xls`, `.xlsm`, `.xlsb`, `.pdf`, `.csv`, images, and other file types.
3. **Uses India Standard Time (`Asia/Kolkata`):** Converts each email's UTC timestamp to your configured timezone so late-night/early-morning emails land on the exact right local date.
4. **Files by Indian Financial Year (April 1 – March 31):** Automatically creates the required `FY YYYY-YY / Month / DD-MMM-YYYY` folder tree, including `29-Feb` only in valid leap years.
5. **Never Duplicates or Overwrites:** Remembers every processed attachment in a local SQLite database (`data/archiver.db`). If two different emails send `Report.xlsx` on the same day, both are kept (`Report.xlsx` and `Report (1).xlsx`).
6. **Provides a Private Control Panel:** Runs a local dashboard at `http://127.0.0.1:8000` where you can **Start**, **Stop (Pause)**, or manually trigger **Run Processing Now**, and view recent activity.

---

## 2. How Files Are Organized

Every archived `.xlsx` file is stored under your configured `archive_root` (default: `./data/archive`) like this:

```text
data/archive/
├── FY 2026-27/
│   ├── April/
│   │   ├── 01-Apr-2026/
│   │   │   └── Opening_Balances.xlsx
│   │   └── ...
│   ├── ...
│   ├── October/
│   │   ├── 08-Oct-2026/
│   │   │   ├── Sales_Report.xlsx
│   │   │   └── Sales_Report (1).xlsx
│   │   └── ...
│   └── March/
│       └── 31-Mar-2027/
└── FY 2027-28/          <-- Automatically created on April 1 (leap year includes 29-Feb-2028)
```

---

## 3. Project Folder Structure

```text
FinDrop/
├── app/
│   ├── __init__.py
│   ├── config_manager.py     # Loads & atomically updates config/config.yaml
│   ├── date_utils.py         # UTC-to-Asia/Kolkata timestamp conversion
│   ├── db.py                 # SQLite deduplication & processing history
│   ├── email_processor.py    # Email scanning, filtering, dry-run, and file saving
│   ├── financial_year.py     # April 1 – March 31 FY engine & leap-year calendar
│   ├── folder_manager.py     # Idempotent FY/Month/Date directory builder
│   ├── gmail_client.py       # Gmail API & OAuth 2.0 client
│   ├── logger.py             # Console + file logger (logs/archiver.log)
│   ├── main.py               # CLI entry point (auth, check, dry-run, diagnostics, single cycle)
│   ├── models.py             # Typed dataclasses for config, attachments, and telemetry
│   ├── service.py            # Unified runner (Background Worker + FastAPI Web UI)
│   ├── worker.py             # Thread-safe polling loop with concurrency lock
│   └── web/
│       ├── app.py            # FastAPI routes and JSON API
│       └── templates/
│           └── dashboard.html # Web Control Panel UI
├── config/
│   └── config.yaml           # Main configuration file (credentials/tokens stay local & gitignored)
├── data/
│   └── archive/              # Default destination for archived .xlsx files
├── logs/                     # Application and Windows service logs
├── scripts/
│   ├── install_windows_service.ps1    # Installs FinDrop as a Windows Service via NSSM
│   └── uninstall_windows_service.ps1  # Stops & removes the Windows Service
├── tests/                    # Automated pytest suite (109 tests, fully mocked)
├── .gitignore
├── requirements.txt
└── README.md
```

---

## 4. Prerequisites

* **Operating System:** Windows 10/11 or Windows Server (works on other OSes for local CLI/web use; the NSSM service scripts target Windows).
* **Python:** Python **3.11** or higher ([python.org/downloads](https://www.python.org/downloads/)). During Windows installation, check **"Add Python to PATH"**.
* **Google Account & Google Cloud Project:** Needed once to generate your `credentials.json` OAuth client file for Gmail read-only access.
* **NSSM (Optional — only for Windows Background Service):** Needed if you want FinDrop to start automatically on boot without anyone logged in.

---

## 5. Step-by-Step Setup Guide (From Scratch)

### Step 1: Download / Clone the Project

```powershell
git clone https://github.com/<your-username>/<your-repo-name>.git
cd <your-repo-name>
```

### Step 2: Create a Virtual Environment & Install Dependencies

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

*(If PowerShell blocks `Activate.ps1`, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once, or use `.\.venv\Scripts\python.exe` directly.)*

### Step 3: Create Gmail API Credentials (`config/credentials.json`)

1. Open [Google Cloud Console](https://console.cloud.google.com/) and create (or select) a project.
2. Go to **APIs & Services → Library**, search for **Gmail API**, and click **Enable**.
3. Go to **APIs & Services → OAuth consent screen**:
   * Choose **External** (or **Internal** if using Google Workspace).
   * Fill in the required App name and support email.
   * Under **Scopes**, add `https://www.googleapis.com/auth/gmail.readonly` (or leave default and allow at sign-in).
   * If your app is in **Testing** mode, add your target Gmail address under **Test users**.
4. Go to **APIs & Services → Credentials → Create Credentials → OAuth client ID**:
   * Application type: **Desktop app**.
   * Name it (e.g. `FinDrop Desktop Client`) and click **Create**.
5. Click **Download JSON**, rename the downloaded file to `credentials.json`, and place it at:
   ```text
   config/credentials.json
   ```

> **Security Note:** Never commit `config/credentials.json` or `config/token.json` to GitHub. Both are already excluded in `.gitignore`.

### Step 4: Configure Your Archive Destination (`config/config.yaml`)

Open `config/config.yaml` and set `archive_root` to the folder where you want spreadsheets saved—for example `./data/archive` or an absolute Windows path like `D:\Excel_Archive`. See [Section 6](#6-configuration-reference-configconfigyaml) for every setting.

### Step 5: Authenticate Your Gmail Account (One-Time Sign-In)

Run the safe authentication command:

```powershell
python -m app.main --auth-gmail
```

* Your browser will open to Google's sign-in screen.
* Sign in with the Gmail account whose `.xlsx` attachments you want archived and grant read-only Gmail access.
* This saves your reusable OAuth token to `config/token.json` without downloading any emails or modifying files.

### Step 6: Verify Connection & Preview Safely (Recommended)

Verify that your saved token works:

```powershell
python -m app.main --check-gmail
```

Run a read-only dry-run preview (inspects matching emails and shows where files *would* go without downloading or saving anything):

```powershell
python -m app.main --dry-run
```

---

## 6. Configuration Reference (`config/config.yaml`)

```yaml
# Root directory where FY folders are created.
# Can be relative (./data/archive) or an absolute Windows path (D:\Excel_Archive or \\server\share\archive).
archive_root: ./data/archive

# Financial Year boundary definitions (April 1 to March 31)
financial_year:
  start_month: 4
  start_day: 1
  end_month: 3
  end_day: 31

# Automation control & background worker polling
automation:
  enabled: false               # Kept false by default for safety; enable via Dashboard or --start
  polling_interval_seconds: 60 # How often the background worker checks Gmail when enabled

# Local Web Control Panel address (keep 127.0.0.1 for private local/RDP access)
web:
  host: 127.0.0.1
  port: 8000

# Timezone used to convert Gmail UTC timestamps into local archive dates
timezone: Asia/Kolkata

# Allowed attachment extensions (case-insensitive)
archive:
  allowed_extensions:
  - .xlsx

# Gmail API search & credential paths
gmail:
  enabled: true
  credentials_file: ./config/credentials.json
  token_file: ./config/token.json
  query: has:attachment filename:xlsx
  max_results: 50              # Max candidate messages fetched per cycle (newest first)

# SQLite database used for duplicate protection & activity history
database:
  db_path: ./data/archiver.db
```

---

## 7. Running FinDrop & Using the Web Control Panel

### Start the Full Service (Background Worker + Web Dashboard)

```powershell
python -m app.service
# Or equivalently:
python -m app.main --serve
```

To use a custom config, host, or port:

```powershell
python -m app.service --config .\config\config.yaml --host 127.0.0.1 --port 8000
```

### Open the Web Control Panel

Open your browser to:

* **Dashboard:** [http://127.0.0.1:8000](http://127.0.0.1:8000)

From the dashboard you can:
* **Check Status Badges:** See whether the app is active, which Gmail mailbox is connected, and whether automation is `RUNNING` (green) or `STOPPED` (red).
* **START AUTOMATION:** Enables automatic background polling (and saves `automation.enabled: true` to `config/config.yaml`).
* **STOP AUTOMATION:** Pauses automatic polling **without** shutting down the server, deleting archives, or altering the SQLite database.
* **RUN PROCESSING NOW:** Runs one immediate archive cycle (rejected with HTTP `400` if automation is stopped, or HTTP `409` if a cycle is already running).
* **Inspect Telemetry & Activity:** View the active Financial Year, total saved/failed counts, last cycle time/status, and a live table of the 25 most recent processed attachments.

### Web API Endpoints

| Method | Path | Description |
| :--- | :--- | :--- |
| `GET` | `/` | HTML Control Panel dashboard |
| `GET` | `/api/status` | JSON health & telemetry status |
| `POST` | `/api/automation/start` | Enable background automation |
| `POST` | `/api/automation/stop` | Pause background automation |
| `POST` | `/api/automation/run-now` | Trigger one immediate cycle (requires automation enabled) |
| `GET` | `/api/history` | JSON list of up to 50 recent attachment records |

---

## 8. All CLI Commands Reference

Run any command from the project root with your virtual environment activated:

| Command | What It Does |
| :--- | :--- |
| `python -m app.service` | Starts the background polling worker + FastAPI web dashboard |
| `python -m app.main --serve` | Same as `python -m app.service` |
| `python -m app.main --auth-gmail` | Opens browser for one-time Gmail OAuth sign-in (`--auth` is an alias) |
| `python -m app.main --check-gmail` | Verifies the saved OAuth token via `users.getProfile` without touching emails/files |
| `python -m app.main --dry-run` | Read-only preview of matching emails, target FY paths, and duplicate status (`--preview` is an alias) |
| `python -m app.main --dry-run --date 2026-10-08` | Dry-run preview evaluated for a specific date (`YYYY-MM-DD`) |
| `python -m app.main --diag-search` | Compares unbounded Gmail results vs FY-bounded query results (`--search-diag` is an alias; adjust cap with `--diag-limit N`) |
| `python -m app.main` | Runs a single archiver cycle (builds FY folders + processes Gmail if automation is enabled) |
| `python -m app.main --skip-gmail` | Runs a single cycle to build/verify FY folders only without calling Gmail |
| `python -m app.main --status` | Prints whether `automation.enabled` is currently `ENABLED` or `DISABLED` |
| `python -m app.main --start` | Sets `automation.enabled: true` in `config/config.yaml` |
| `python -m app.main --stop` | Sets `automation.enabled: false` in `config/config.yaml` |

> **Tip:** If the web service (`app.service`) is already running, toggle automation from the web dashboard rather than CLI `--start`/`--stop`, because the running service holds its active state in memory.

---

## 9. Deploying as a 24/7 Windows Background Service (NSSM)

To keep FinDrop running independently of Remote Desktop (RDP) logouts and start automatically when Windows boots:

1. **Complete interactive OAuth sign-in first:** Run `python -m app.main --auth-gmail` so `config/token.json` exists.
2. **Download NSSM:** Get NSSM from [https://nssm.cc/download](https://nssm.cc/download) and place `nssm.exe` in `C:\Windows\System32\`, `C:\nssm\`, or `<project-root>\bin\`.
3. **Install & start the service** (run PowerShell **as Administrator** in the project root):
   ```powershell
   powershell.exe -ExecutionPolicy Bypass -File .\scripts\install_windows_service.ps1
   ```
   *(If using a `.venv`, the script automatically detects `.venv\Scripts\python.exe` if global `python.exe` isn't found, or you can pass `-PythonExe "C:\path\to\.venv\Scripts\python.exe"`.)*
4. **Verify:** Open [http://127.0.0.1:8000](http://127.0.0.1:8000) in your browser and click **START AUTOMATION** when ready to go live.

### Service Management Commands (Administrator PowerShell)

```powershell
Get-Service FYEmailArchiverService      # Check service status
Start-Service FYEmailArchiverService    # Start service
Stop-Service FYEmailArchiverService     # Stop service
Restart-Service FYEmailArchiverService  # Restart service

# Uninstall service completely:
powershell.exe -ExecutionPolicy Bypass -File .\scripts\uninstall_windows_service.ps1
```

### Service Logs
* **Application log:** `logs/archiver.log`
* **Service stdout:** `logs/service_stdout.log`
* **Service stderr:** `logs/service_stderr.log`

---

## 10. Safety, Deduplication & Reliability Guarantees

* **Non-Destructive Folder Creation:** `FolderManager` only creates missing directories; existing FY folders and archived spreadsheets are never deleted or modified.
* **Cycle Mutex Lock:** `BackgroundWorker` uses a thread lock (`_cycle_lock`) so scheduled polling and manual **RUN PROCESSING NOW** clicks can never run simultaneously.
* **SQLite Deduplication:** `data/archiver.db` enforces `UNIQUE(message_id, attachment_id)`. Successfully archived attachments are skipped on future polls; failed downloads are recorded as `FAILED` and automatically retried on later cycles.
* **Filename Sanitization & Collision Protection:** Strips unsafe path characters (`<>:"/\|?*`) and renames duplicate filenames on the same date (`Report.xlsx` → `Report (1).xlsx` → `Report (2).xlsx`).
* **Python-Side Date Boundary Check:** Gmail `after:` / `before:` search filters operate on UTC calendar days, so FinDrop widens the search by 1 day and strictly verifies each email's `Asia/Kolkata` date in Python before archiving.

---

## 11. Running the Automated Test Suite

All **109 automated tests** run offline using mocks and isolated temporary directories (no live Gmail account required):

```powershell
python -m pytest -v
```

### Test Breakdown
* **Core & Financial Year** (`tests/test_financial_year.py`, `test_folder_manager.py`, `test_automation_state.py`): 20 tests
* **Gmail Client, Auth, Dry-Run & Diagnostics** (`tests/test_gmail_auth_cli.py`, `tests/test_gmail_dry_run.py`, `tests/test_gmail_processor.py`, `tests/test_gmail_search_diagnostic.py`): 60 tests
* **Web Control Panel & Concurrency** (`tests/test_phase3_control_panel.py`): 16 tests
* **Requirements Compliance** (`tests/test_requirements_compliance.py`): 13 tests
* **Total: 109 / 109 Passed**

---

## 12. Troubleshooting & Backup Policy

### Common Issues
* **`Saved OAuth token ... is missing or invalid` / `invalid_grant`:**
  Your Google OAuth refresh token has expired or been revoked (common for Google Cloud apps still in "Testing" mode after 7 days). Re-run `python -m app.main --auth-gmail` to refresh `config/token.json`.
* **Older emails in the same Financial Year aren't showing up:**
  `config/config.yaml` defaults to `gmail.max_results: 50` (newest 50 messages). Run `python -m app.main --diag-search` to check if your inbox has more matching emails than `max_results`, and increase `max_results` if needed.
* **Dashboard says `Automation: STOPPED` and `RUN PROCESSING NOW` returns an error:**
  Click **START AUTOMATION** first. By design, manual runs are blocked while automation is paused.

### Backup Policy
Include these local items in your regular server backup (they are intentionally excluded from Git):
1. `data/archive/` (or your custom `archive_root`) — all archived `.xlsx` spreadsheets.
2. `data/archiver.db` — deduplication and audit history.
3. `config/credentials.json` & `config/token.json` — store in a secure vault.
