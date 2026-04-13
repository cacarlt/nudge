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

# 1. Wait for Docker to be ready (polls in background-friendly way)
Write-Host "[1/5] Waiting for Docker..." -ForegroundColor Yellow
$maxWait = 300  # 5 minutes max
$elapsed = 0
$interval = 10
$docker = $null
while ($elapsed -lt $maxWait) {
    $docker = docker info 2>&1 | Select-String "Server Version"
    if ($docker) { break }
    if ($elapsed -eq 0) {
        # First check failed — try launching Docker Desktop
        $dd = Get-Command "Docker Desktop.exe" -ErrorAction SilentlyContinue
        if (-not $dd) {
            $dd = Get-Command "$env:ProgramFiles\Docker\Docker\Docker Desktop.exe" -ErrorAction SilentlyContinue
        }
        if ($dd) {
            Write-Host "  Docker not ready — launching Docker Desktop..." -ForegroundColor Yellow
            Start-Process $dd.Source
        } else {
            Write-Host "  Docker not ready — waiting for it to start..." -ForegroundColor Yellow
        }
    }
    Start-Sleep $interval
    $elapsed += $interval
    Write-Host "  Still waiting for Docker... ($elapsed s / $maxWait s)" -ForegroundColor DarkGray
}
if ($docker) {
    Write-Host "  Docker OK: $($docker.Line.Trim())" -ForegroundColor Green
} else {
    Write-Host "  Docker did not start within $maxWait seconds — giving up." -ForegroundColor Red
    exit 1
}

# 2. Ensure shared Traefik proxy is running
Write-Host "[2/6] Starting shared Traefik proxy..." -ForegroundColor Yellow
$traefikDir = Join-Path (Split-Path $root -Parent) "traefik"
if (Test-Path "$traefikDir\docker-compose.yml") {
    $traefikRunning = docker ps --filter "name=^traefik$" --format "{{.Names}}" 2>$null
    if ($traefikRunning -ne "traefik") {
        Push-Location $traefikDir
        docker-compose up -d 2>&1 | Out-Null
        Pop-Location
        Write-Host "  Traefik started (http://*.localhost)" -ForegroundColor Green
    } else {
        Write-Host "  Traefik already running" -ForegroundColor Green
    }
} else {
    Write-Host "  Traefik not found at $traefikDir — skipping (direct port access still works)" -ForegroundColor Yellow
}

# 3. Start the relay server (on host, not in Docker)
Write-Host "[3/6] Starting relay server (port 51033)..." -ForegroundColor Yellow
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

# 4. Build and start the bot container
Write-Host "[4/6] Starting approval bot container (port 51032)..." -ForegroundColor Yellow
Push-Location $root
docker-compose up -d --build 2>&1 | Out-Null
Pop-Location
Start-Sleep 5

# 5. Verify bot is healthy
Write-Host "[5/6] Checking bot health..." -ForegroundColor Yellow
try {
    $botHealth = Invoke-RestMethod -Uri "http://localhost:51032/health" -TimeoutSec 10
    Write-Host "  Bot OK: uptime $([math]::Round($botHealth.uptime_seconds))s, active requests: $($botHealth.active_requests)" -ForegroundColor Green
} catch {
    Write-Host "  Bot not responding — check: docker logs nudge" -ForegroundColor Red
}

# 6. Check startup logs
Write-Host "[6/6] Startup log summary:" -ForegroundColor Yellow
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
Write-Host "  Dashboard: http://nudge.localhost" -ForegroundColor Cyan
Write-Host "       also: http://localhost:51032" -ForegroundColor Cyan
Write-Host "  Relay:     http://localhost:51033" -ForegroundColor Cyan
Write-Host "========================================" -ForegroundColor Cyan
Write-Host ""
Write-Host "To stop: .\stop.ps1" -ForegroundColor DarkGray

# Desktop notification
try {
    $xml = @"
<toast activationType="protocol" launch="http://nudge.localhost">
  <visual>
    <binding template="ToastGeneric">
      <text>Nudge is ready</text>
      <text>http://nudge.localhost</text>
    </binding>
  </visual>
</toast>
"@
    $toastXml = [Windows.Data.Xml.Dom.XmlDocument]::new()
    $toastXml.LoadXml($xml)
    [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("Nudge").Show(
        [Windows.UI.Notifications.ToastNotification]::new($toastXml)
    )
} catch {
    # Notifications not available (e.g., headless session) — ignore
}
