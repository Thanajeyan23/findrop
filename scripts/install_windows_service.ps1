<#
.SYNOPSIS
    Installs the Financial Year Email Archiver as a Windows Background Service using NSSM.

.DESCRIPTION
    This script configures the application to run as an independent Windows Service.
    The service will start automatically with Windows and remain active across RDP logouts.
    Prerequisite: NSSM (https://nssm.cc/download) placed in system PATH or in C:\nssm\nssm.exe.

.EXAMPLE
    powershell.exe -ExecutionPolicy Bypass -File .\scripts\install_windows_service.ps1
#>

param (
    [string]$ServiceName = "FYEmailArchiverService",
    [string]$DisplayName = "Financial Year Email Archiver Service",
    [string]$Description = "Automated Gmail attachment archiver and local web control panel.",
    [string]$PythonExe = (Get-Command python.exe -ErrorAction SilentlyContinue).Source
)

$ErrorActionPreference = "Stop"

$ProjectRoot = (Get-Item $PSScriptRoot).Parent.FullName
Write-Host "Project Root: $ProjectRoot" -ForegroundColor Cyan

# Check Python executable
if (-not $PythonExe -or -not (Test-Path $PythonExe)) {
    # Check for venv python
    $VenvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
    if (Test-Path $VenvPython) {
        $PythonExe = $VenvPython
    } else {
        Write-Error "Python executable not found. Please specify -PythonExe parameter."
    }
}
Write-Host "Using Python: $PythonExe" -ForegroundColor Cyan

# Check NSSM
$NssmExe = (Get-Command nssm.exe -ErrorAction SilentlyContinue).Source
if (-not $NssmExe) {
    if (Test-Path "C:\nssm\nssm.exe") {
        $NssmExe = "C:\nssm\nssm.exe"
    } elseif (Test-Path "$ProjectRoot\bin\nssm.exe") {
        $NssmExe = "$ProjectRoot\bin\nssm.exe"
    } else {
        Write-Warning "NSSM executable not found in PATH."
        Write-Host "Please download NSSM from https://nssm.cc/download and place nssm.exe in C:\Windows\System32 or C:\nssm\." -ForegroundColor Yellow
        Write-Host ""
        Write-Host "Alternatively, to test or run in background without NSSM right now:" -ForegroundColor Green
        Write-Host "Start-Process python.exe -ArgumentList '-m app.service' -WorkingDirectory '$ProjectRoot' -WindowStyle Hidden" -ForegroundColor White
        Exit 1
    }
}

Write-Host "Installing Windows Service '$ServiceName' via NSSM..." -ForegroundColor Cyan

# Install Service
& $NssmExe install $ServiceName $PythonExe "-m app.service"
& $NssmExe set $ServiceName AppDirectory $ProjectRoot
& $NssmExe set $ServiceName DisplayName $DisplayName
& $NssmExe set $ServiceName Description $Description
& $NssmExe set $ServiceName Start SERVICE_AUTO_START
& $NssmExe set $ServiceName AppStdout "$ProjectRoot\logs\service_stdout.log"
& $NssmExe set $ServiceName AppStderr "$ProjectRoot\logs\service_stderr.log"
& $NssmExe set $ServiceName AppRestartDelay 5000

Write-Host "Service '$ServiceName' successfully installed." -ForegroundColor Green
Write-Host "Starting service..." -ForegroundColor Cyan
& $NssmExe start $ServiceName

Write-Host "Service is running. Verify at http://127.0.0.1:8000" -ForegroundColor Green
