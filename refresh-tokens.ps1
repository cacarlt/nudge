#!/usr/bin/env pwsh
# refresh-tokens.ps1
# Run this on your host machine to refresh tokens for the container.
# Scheduled via Task Scheduler or run manually before use.
#
# Usage: .\refresh-tokens.ps1

$appdataDir = "$PSScriptRoot\appdata"

Write-Host "Refreshing Graph token..."
$graphToken = az account get-access-token --resource https://graph.microsoft.com --query accessToken -o tsv 2>$null
if ($graphToken) {
    Set-Content -Path "$appdataDir\graph_token" -Value $graphToken -NoNewline
    Write-Host "  Graph token written ($($graphToken.Length) chars)"
} else {
    Write-Host "  FAILED - run 'az login' first" -ForegroundColor Red
}

Write-Host "Refreshing ADO token..."
$adoToken = az account get-access-token --resource "499b84ac-1321-427f-aa17-267ca6975798" --query accessToken -o tsv 2>$null
if ($adoToken) {
    Set-Content -Path "$appdataDir\ado_token" -Value $adoToken -NoNewline
    Write-Host "  ADO token written ($($adoToken.Length) chars)"
} else {
    Write-Host "  FAILED" -ForegroundColor Red
}

Write-Host "Done. Tokens valid for ~1 hour."
Write-Host "Container will pick them up automatically."

