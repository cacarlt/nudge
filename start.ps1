#!/usr/bin/env pwsh
# start.ps1 — Cold boot startup for the Approval Bot
# Run this to bring up the full environment from scratch.
#
# Usage: .\start.ps1

$ErrorActionPreference = "Continue"
$root = $PSScriptRoot

Write-Host "========================================" -ForegroundColor Cyan
Write-Host "  Nudge — Starting Up" -ForegroundColor Cyan
Write-Host "========================================" -ForegroundColor Cyan
Write-Host ""

# 1. Check Docker is running
Write-Host "[1/5] Checking Docker..." -ForegroundColor Yellow
$docker = docker info 2>&1 | Select-String "Server Version"
if ($docker) {
    Write-Host "  Docker OK: $($docker.Line.Trim())" -ForegroundColor Green
} else {
    Write-Host "  Docker is not running! Start Docker Desktop first." -ForegroundColor Red
    exit 1
}

# 2. Start the relay server (on host, not in Docker)
Write-Host "[2/5] Starting relay server (port 51033)..." -ForegroundColor Yellow
# Kill any existing relay
Get-NetTCPConnection -LocalPort 51033 -ErrorAction SilentlyContinue | ForEach-Object {
    Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue
}
Start-Sleep 1
Start-Process -FilePath python -ArgumentList "$root\relay_server.py" -WindowStyle Hidden
Start-Sleep 3
try {
    $health = Invoke-RestMethod -Uri "http://localhost:51033/relay/health" -TimeoutSec 5
    if ($health.status -eq "ok") {
        Write-Host "  Relay OK (agency copilot available)" -ForegroundColor Green
    } else {
        Write-Host "  Relay running but 'agency' CLI not found on PATH" -ForegroundColor Yellow
    }
} catch {
    Write-Host "  Relay failed to start!" -ForegroundColor Red
}

# 3. Build and start the bot container
Write-Host "[3/5] Starting approval bot container (port 51032)..." -ForegroundColor Yellow
Push-Location $root
docker-compose up -d --build 2>&1 | Out-Null
Pop-Location
Start-Sleep 5

# 4. Verify bot is healthy
Write-Host "[4/5] Checking bot health..." -ForegroundColor Yellow
try {
    $botHealth = Invoke-RestMethod -Uri "http://localhost:51032/health" -TimeoutSec 10
    Write-Host "  Bot OK: uptime $([math]::Round($botHealth.uptime_seconds))s, active requests: $($botHealth.active_requests)" -ForegroundColor Green
} catch {
    Write-Host "  Bot not responding — check: docker logs nudge" -ForegroundColor Red
}

# 5. Check startup logs
Write-Host "[5/5] Startup log summary:" -ForegroundColor Yellow
docker logs nudge 2>&1 | Select-String "\[startup\]" | ForEach-Object {
    $line = ($_ -split '"message": "')[1]
    if ($line) {
        $line = $line.TrimEnd('"', '}')
        if ($line -match "OK|loaded|enabled|configured") {
            Write-Host "  $line" -ForegroundColor Green
        } else {
            Write-Host "  $line" -ForegroundColor Yellow
        }
    }
}

Write-Host ""
Write-Host "========================================" -ForegroundColor Cyan
Write-Host "  Dashboard: http://localhost:51032" -ForegroundColor Cyan
Write-Host "  Relay:     http://localhost:51033" -ForegroundColor Cyan
Write-Host "========================================" -ForegroundColor Cyan
Write-Host ""
Write-Host "To stop: docker-compose down" -ForegroundColor DarkGray
Write-Host "To stop relay: Get-NetTCPConnection -LocalPort 51033 | ForEach-Object { Stop-Process -Id `$_.OwningProcess -Force }" -ForegroundColor DarkGray
