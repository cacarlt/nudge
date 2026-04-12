#!/usr/bin/env pwsh
# stop.ps1 — Shut down the Approval Bot environment
#
# Usage: .\stop.ps1

$root = $PSScriptRoot

Write-Host "Stopping Nudge..." -ForegroundColor Yellow

# Stop the container
Push-Location $root
docker-compose down 2>&1 | Out-Null
Pop-Location
Write-Host "  Container stopped" -ForegroundColor Green

# Stop the relay
Get-NetTCPConnection -LocalPort 51033 -ErrorAction SilentlyContinue | ForEach-Object {
    Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue
}
Write-Host "  Relay stopped" -ForegroundColor Green

Write-Host "Done. Data persists in the appdata/ directory." -ForegroundColor DarkGray

