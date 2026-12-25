#Requires -Version 5.1
<#
.SYNOPSIS
    Chay Python FastAPI backend (port 8000) voi --reload.
.DESCRIPTION
    Tu dong restart backend khi file trong app/ thay doi.
    Luu y: restart giua luc dang chay job se lam dut worker thread,
    nen chi dung khi dev backend, khong chay job dai.
#>

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$venvPython = Join-Path $Root ".venv\Scripts\python.exe"

if (-not (Test-Path $venvPython)) {
    Write-Host "Virtual environment not found. Run setup.ps1 first." -ForegroundColor Red
    exit 1
}

$projectPython = [IO.Path]::GetFullPath($venvPython)
$staleBackends = Get-CimInstance Win32_Process -Filter "Name = 'python.exe' OR Name = 'pythonw.exe'" |
    Where-Object {
        $_.CommandLine -and
        $_.CommandLine -match "-m\s+uvicorn\s+app\.main:app" -and
        $_.CommandLine -match [regex]::Escape($projectPython)
    }
foreach ($backend in $staleBackends) {
    Write-Host "Stopping stale backend PID $($backend.ProcessId)..." -ForegroundColor DarkYellow
    Stop-Process -Id $backend.ProcessId -Force -ErrorAction Stop
}

Write-Host "========================================" -ForegroundColor Cyan
Write-Host "  EPUB Audiobook Studio - Backend (reload)" -ForegroundColor Cyan
Write-Host "  http://127.0.0.1:8000  |  Ctrl+C to stop" -ForegroundColor Cyan
Write-Host "========================================" -ForegroundColor Cyan

Push-Location $Root
try {
    & $venvPython -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --loop app.server:loop_factory --reload --reload-dir app
} finally {
    Pop-Location
}
