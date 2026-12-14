$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path

$processes = Get-CimInstance Win32_Process |
    Where-Object {
        $_.Name -in @("python.exe", "pythonw.exe") -and
        $_.CommandLine -like "*CollegeLabMonitor*"
    }

foreach ($process in $processes) {
    try {
        Stop-Process -Id $process.ProcessId -Force -ErrorAction Stop
        Write-Host "Stopped process $($process.ProcessId)" -ForegroundColor Yellow
    }
    catch {
        Write-Host "Process $($process.ProcessId) already stopped." -ForegroundColor DarkYellow
    }
}

Write-Host "College Lab Monitoring processes stopped." -ForegroundColor Green
