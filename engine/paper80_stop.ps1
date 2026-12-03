# Stop the late-favorite paper trader and its keep-alive loop.
$d = $PSScriptRoot
New-Item -ItemType File -Force "$d\PAPER_STOP" | Out-Null
Start-Sleep -Seconds 2
if (Test-Path "$d\paper80.pid") { $p = [int](Get-Content "$d\paper80.pid"); Stop-Process -Id $p -Force -ErrorAction SilentlyContinue }
Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'paper80\.ps1' -and $_.ProcessId -ne $PID } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
"paper80 stopped"
