<#
.SYNOPSIS
    Uninstalls the Financial Year Email Archiver Windows Service.
#>

param (
    [string]$ServiceName = "FYEmailArchiverService"
)

$ErrorActionPreference = "Stop"

$NssmExe = (Get-Command nssm.exe -ErrorAction SilentlyContinue).Source
if (-not $NssmExe) {
    if (Test-Path "C:\nssm\nssm.exe") {
        $NssmExe = "C:\nssm\nssm.exe"
    }
}

if ($NssmExe) {
    Write-Host "Stopping and removing service '$ServiceName' via NSSM..." -ForegroundColor Cyan
    & $NssmExe stop $ServiceName
    & $NssmExe remove $ServiceName confirm
    Write-Host "Service '$ServiceName' removed successfully." -ForegroundColor Green
} else {
    Write-Host "Stopping and removing service '$ServiceName' via sc.exe..." -ForegroundColor Cyan
    Stop-Service -Name $ServiceName -ErrorAction SilentlyContinue
    & sc.exe delete $ServiceName
    Write-Host "Service '$ServiceName' deleted." -ForegroundColor Green
}
