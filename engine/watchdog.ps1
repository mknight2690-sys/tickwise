# Keeps the PolyPaperLive engine alive. Planned restarts wait until we are OUT of the 15-80s
# signal zone, then kill+start with a short gap (do not run two live engines at once â€” they would double-order).
$d = $PSScriptRoot; Set-Location $d
$py = "$d\venv\Scripts\python.exe"
$env:SSL_CERT_FILE = "$d\venv\Lib\site-packages\certifi\cacert.pem"
function In-SignalZone {
  $into = [int][DateTimeOffset]::UtcNow.ToUnixTimeSeconds() % 300
  # tau = 300-into; signal zone is 15 <= tau <= 80  =>  220 <= into <= 285
  return ($into -ge 215 -and $into -le 288)
}
function Venue-US {
  try { return ([string]((Get-Content "$d\config.json" -Raw | ConvertFrom-Json).VENUE) -match '^(?i)\s*(us|usa|polymarket[ .]us)\s*$') } catch { return $false }
}
function Geo-OK {
  # Polymarket US (VENUE=us): no polymarket.com geoblock and no VPN - just wait until the US exchange is reachable.
  if (Venue-US) { try { $null = Invoke-RestMethod -Uri 'https://gateway.polymarket.us/v1/markets?limit=1' -TimeoutSec 8; return $true } catch { return $false } }
  try { $g = Invoke-RestMethod -Uri 'https://polymarket.com/api/geoblock' -TimeoutSec 8; return (-not $g.blocked) } catch { return $false }
}
function Start-Engine {
  $n = 0
  while (-not (Geo-OK)) {
    if ($n % 12 -eq 0) { Add-Content "$d\watchdog.log" "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') watchdog: geoblocked or offline (VPN down?) - waiting before start" }
    $n++; Start-Sleep -Seconds 5
  }
  while (In-SignalZone) { Start-Sleep -Seconds 1 }
  Add-Content "$d\watchdog.log" "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') watchdog: starting engine"
  $script = 'engine.py'; try { if ((Get-Content "$d\config.json" -Raw | ConvertFrom-Json).STRATEGY -eq 'late80') { $script = 'paper80.py' } } catch {}
  $pr = Start-Process -FilePath $py -ArgumentList $script -WorkingDirectory $d -WindowStyle Hidden -PassThru -RedirectStandardOutput "$d\engine_stdout.txt" -RedirectStandardError "$d\engine_stderr.txt"
  try { $pr.PriorityClass = 'Normal' } catch {}
}
while ($true) {
  if (Test-Path "$d\STOP") { if (Test-Path "$d\engine.pid") { $sp = Get-Content "$d\engine.pid" -ErrorAction SilentlyContinue; if ($sp -and (Get-Process -Id ([int]$sp) -ErrorAction SilentlyContinue)) { Stop-Process -Id ([int]$sp) -Force -ErrorAction SilentlyContinue; Add-Content "$d\watchdog.log" "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') watchdog: STOP file -> engine stopped" } }; Start-Sleep -Seconds 2; continue }
  if (Test-Path "$d\LIVE_REFUSED.txt") { Start-Sleep -Seconds 15; continue }
  $P = $null; if (Test-Path "$d\engine.pid") { $P = Get-Content "$d\engine.pid" -ErrorAction SilentlyContinue }
  $alive = $false; $young = $false
  if ($P) {
    $proc = Get-Process -Id ([int]$P) -ErrorAction SilentlyContinue
    if ($proc) {
      $alive = $true
      try { $young = ((Get-Date) - $proc.StartTime).TotalSeconds -lt 90 } catch { $young = $true }
    }
  }
  $age = 999
  if (Test-Path "$d\heartbeat.json") { $age = ((Get-Date) - (Get-Item "$d\heartbeat.json").LastWriteTime).TotalSeconds }
  # A living engine with a slightly stale heartbeat (Tickwise file lock) is not a crash.
  # A process younger than 90s is still in preflight/backfill â€” do not kill it just because the last heartbeat is old.
  $dead = -not $alive
  $stuck = $alive -and ($age -gt 120) -and (-not $young)
  if ($dead -or $stuck) {
    if ($dead -and (In-SignalZone)) {
      # Never (re)start an engine inside the 80-15s entry zone: it would be cold. Wait for a safe moment (<=75s).
      Add-Content "$d\watchdog.log" "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') watchdog: engine down, waiting for safe moment (signal zone)"
      while (In-SignalZone) { Start-Sleep -Seconds 1 }
    }
    if ($stuck -and (In-SignalZone) -and $age -lt 180) {
      # Don't kill a living engine in the 15-80s zone unless it has been stuck a long time.
      Add-Content "$d\watchdog.log" "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') watchdog: defer restart, in signal zone age=$([int]$age)s"
      Start-Sleep -Seconds 5; continue
    }
    if ($stuck) {
      try { Stop-Process -Id ([int]$P) -Force } catch {}
      Start-Sleep -Milliseconds 400
    }
    Start-Engine
    Start-Sleep -Seconds 5
  }
  Start-Sleep -Seconds 5
}

