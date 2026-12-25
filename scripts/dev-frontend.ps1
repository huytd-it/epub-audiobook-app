#Requires -Version 5.1
<#
.SYNOPSIS
    Chay Vite dev server cho frontend (port 5173).
.DESCRIPTION
    Chi chay frontend. Backend can chay rieng (scripts/dev-backend.ps1)
    de cac request /api duoc proxy sang http://127.0.0.1:8000.
#>

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot

if (-not (Test-Path (Join-Path $Root "node_modules"))) {
    Write-Host "node_modules not found. Run 'npm install' first." -ForegroundColor Red
    exit 1
}

Write-Host "========================================" -ForegroundColor Cyan
Write-Host "  EPUB Audiobook Studio - Frontend (Vite)" -ForegroundColor Cyan
Write-Host "  http://localhost:5173  |  Ctrl+C to stop" -ForegroundColor Cyan
Write-Host "========================================" -ForegroundColor Cyan

Push-Location $Root
try {
    npm run dev
} finally {
    Pop-Location
}
