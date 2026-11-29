$d = $PSScriptRoot
Remove-Item "$d\STOP" -ErrorAction SilentlyContinue; Enable-ScheduledTask -TaskName 'PolyPaperLive' | Out-Null
$running = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'PolyPaperLive.*watchdog' -or $_.CommandLine -match 'watchdog.ps1' }
if (-not $running) { Start-ScheduledTask -TaskName 'PolyPaperLive' }
"started"
