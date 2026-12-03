# Late-favorite PAPER trader keep-alive (Windows). PAPER ONLY: launches paper80.py, which has no keys and no order code.
# Do not run it while the main engine is running in the same folder (paper80.py refuses to start a second trader).
# Stop: create a file named PAPER_STOP in this folder (or run paper80_stop.ps1).
$d = $PSScriptRoot; Set-Location $d
$py = Join-Path $d 'venv\Scripts\python.exe'; if (-not (Test-Path $py)) { $py = 'python' }
Remove-Item "$d\PAPER_STOP" -ErrorAction SilentlyContinue
while (-not ((Test-Path "$d\PAPER_STOP") -or (Test-Path "$d\STOP"))) {
  $alive = $false
  if (Test-Path "$d\paper80.pid") { $p = Get-Content "$d\paper80.pid" -ErrorAction SilentlyContinue; if ($p -and (Get-Process -Id ([int]$p) -ErrorAction SilentlyContinue)) { $alive = $true } }
  if (-not $alive) { Start-Process -FilePath $py -ArgumentList 'paper80.py' -WorkingDirectory $d -WindowStyle Hidden | Out-Null; Start-Sleep -Seconds 10 }
  Start-Sleep -Seconds 10
}
