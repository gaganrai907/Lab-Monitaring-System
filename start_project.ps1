$ErrorActionPreference = "Stop"

$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = Join-Path $projectRoot "..\.venv\Scripts\python.exe"

if (-not (Test-Path $python)) {
    throw "Python environment not found at $python"
}

$env:PYTHONUTF8 = "1"

$running = @(Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" |
    Where-Object {
        $_.CommandLine -like "*CollegeLabMonitor*"
    })

if ($running.Count -gt 0) {
    $running | Select-Object ProcessId, CommandLine | Format-Table -Wrap
    throw "Project processes are already running. Run .\stop_project.ps1 first."
}

if (Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue) {
    throw "Port 8000 is already in use. Stop the existing server first."
}

Write-Host "Starting College Lab Monitoring Server..." -ForegroundColor Cyan
Start-Process -FilePath $python `
    -WorkingDirectory (Join-Path $projectRoot "server") `
    -ArgumentList "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", "8000"

Start-Sleep -Seconds 2
$health = Invoke-RestMethod -Uri "http://127.0.0.1:8000/health"
if ($health.status -ne "ok") {
    throw "Server health check failed."
}

Write-Host "Starting monitoring agent..." -ForegroundColor Cyan
Start-Process -FilePath $python `
    -WorkingDirectory (Join-Path $projectRoot "agent") `
    -ArgumentList "agent.py"

Write-Host "Starting Telegram bot..." -ForegroundColor Cyan
Start-Process -FilePath $python `
    -WorkingDirectory (Join-Path $projectRoot "bot") `
    -ArgumentList "bot.py"

Write-Host "Server, agent, and bot started." -ForegroundColor Green
Write-Host "Health: http://127.0.0.1:8000/health"
