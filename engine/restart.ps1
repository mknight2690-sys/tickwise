# Planned engine restart: wait until we are OUT of the 15-80s signal zone, then stop the
# current process so the watchdog can start a new one. Gap is typically <3s plus short warmup
# (hist is backfilled so we do not wait 8s). Never run two live engines at once.
$d = $PSScriptRoot
# A restart needs ~35s to come up warm, so only restart when into-window is 289..299 or 0..150 (never inside 80-15s before end).
function In-SignalZone {
  $into = [int][DateTimeOffset]::UtcNow.ToUnixTimeSeconds() % 300
  return ($into -gt 150 -and $into -lt 289)
}
while (In-SignalZone) {
  $tau = 300 - ([int][DateTimeOffset]::UtcNow.ToUnixTimeSeconds() % 300)
  Write-Output "waiting out of signal zone (tau=$tau s)"
  Start-Sleep -Seconds 2
}
if (Test-Path "$d\engine.pid") {
  $p = [int](Get-Content "$d\engine.pid")
  if (Get-Process -Id $p -ErrorAction SilentlyContinue) { Stop-Process -Id $p -Force }
}
Write-Output "old engine stopped; watchdog will start the new one"
