# STOP live trading: blocks restarts, kills engine + watchdog, disables the logon task. (Open positions stay in the wallet; they settle on their own.)
$d = $PSScriptRoot
New-Item -ItemType File -Force "$d\STOP" | Out-Null
Disable-ScheduledTask -TaskName 'PolyPaperLive' -ErrorAction SilentlyContinue | Out-Null
Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'PolyPaperLive' -and $_.ProcessId -ne $PID } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
"stopped (STOP file created, task disabled). To resume: Remove-Item $d\STOP; Enable-ScheduledTask PolyPaperLive; Start-ScheduledTask PolyPaperLive"
