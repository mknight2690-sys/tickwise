# Tickwise engine setup: creates the Python venv, installs dependencies, writes config.json (PAPER mode)
# and registers the "PolyPaperLive" logon task that runs watchdog.ps1. Safe to re-run.
param([switch]$NoPause, [switch]$NoTask, [string]$Venue = '')
if ($Venue -and $Venue -notin @('international', 'us')) { throw "-Venue must be 'international' or 'us'" }
$ErrorActionPreference = 'Stop'
$d = $PSScriptRoot; Set-Location $d
Write-Host "Tickwise engine setup in $d" -ForegroundColor Cyan
function Find-Python {
  $cands = @()
  if (Get-Command py -ErrorAction SilentlyContinue) { $cands += ,@('py', '-3.12') }
  if (Get-Command python -ErrorAction SilentlyContinue) { $cands += ,@('python') }
  foreach ($c in $cands) {
    try {
      $exe = $c[0]; $pre = @($c | Select-Object -Skip 1)
      $v = & $exe @pre -c "import sys;print('%d.%d' % sys.version_info[:2])" 2>$null
      if ("$v" -match '^3\.1[1-9]$') { return ,$c }
    } catch {}
  }
  return $null
}
function Run-Py($c, [string[]]$a) { $exe = $c[0]; $pre = @($c | Select-Object -Skip 1); & $exe @pre @a }
$py = Find-Python
if (-not $py) {
  Write-Host "Python 3.12 not found - installing with winget..." -ForegroundColor Yellow
  winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
  $env:Path = [Environment]::GetEnvironmentVariable('Path', 'User') + ';' + [Environment]::GetEnvironmentVariable('Path', 'Machine')
  $py = Find-Python
  if (-not $py) { Write-Host "Could not find Python after install. Install Python 3.12 from python.org and run setup.ps1 again." -ForegroundColor Red; if (-not $NoPause) { Read-Host 'Press Enter to close' }; exit 1 }
}
if (-not (Test-Path "$d\venv\Scripts\python.exe")) { Write-Host "Creating venv..."; Run-Py $py @('-m', 'venv', "$d\venv") }
Write-Host "Installing dependencies (this can take a few minutes)..."
& "$d\venv\Scripts\python.exe" -m pip install --upgrade pip --quiet
& "$d\venv\Scripts\python.exe" -m pip install -r "$d\requirements.txt" --quiet
& "$d\venv\Scripts\python.exe" -m pip install edge-tts --quiet
if (-not (Test-Path "$d\config.json")) { Copy-Item "$d\config.example.json" "$d\config.json"; Write-Host "Wrote config.json (MODE=paper)." }
if ($Venue) {  # -Venue us = Polymarket US (polymarket.us), -Venue international = polymarket.com
  & "$d\venv\Scripts\python.exe" -c "import json,sys;p=sys.argv[1];c=json.load(open(p,encoding='utf-8-sig'));c['VENUE']=sys.argv[2];json.dump(c,open(p,'w'),indent=2)" "$d\config.json" $Venue
  Write-Host "Exchange set: VENUE=$Venue"
}
New-Item -ItemType Directory -Force "$d\live" | Out-Null
if (-not $NoTask) {
$act = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$d\watchdog.ps1`""
$trg = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName 'PolyPaperLive' -Action $act -Trigger $trg -Settings $set -Description 'Tickwise trading engine watchdog' -Force | Out-Null
$vact = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$d\voice\run_voice.ps1`""
Register-ScheduledTask -TaskName 'TickwiseVoice' -Action $vact -Trigger $trg -Settings $set -Description 'Tickwise voice announcements (127.0.0.1:18896)' -Force | Out-Null
Start-ScheduledTask -TaskName 'TickwiseVoice' -ErrorAction SilentlyContinue
}
Write-Host ""
Write-Host "Done. Open Tickwise and press Start (paper mode, no real money)." -ForegroundColor Green
Write-Host "To trade live: Vault tab -> add your Polymarket private key, then see README 'Going live'."
if (-not $NoPause) { Read-Host 'Press Enter to close' }
