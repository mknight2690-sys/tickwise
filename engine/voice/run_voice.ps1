# Tickwise Voice runner: keeps tw_voice.py alive (restarts after 3 s). Serves 127.0.0.1:18896. Log: voice\data\voice.log
$V = $PSScriptRoot; Set-Location $V
$py = if (Test-Path "$V\venv\Scripts\python.exe") { "$V\venv\Scripts\python.exe" } else { (Resolve-Path "$V\..\venv\Scripts\python.exe").Path }
New-Item -ItemType Directory -Force "$V\data" | Out-Null
while ($true) {
  $p = Start-Process -FilePath $py -ArgumentList "`"$V\tw_voice.py`"" -WorkingDirectory $V -WindowStyle Hidden -PassThru -RedirectStandardOutput "$V\data\stdout.txt" -RedirectStandardError "$V\data\stderr.txt"
  try { $p.PriorityClass = 'BelowNormal' } catch {}
  $p.WaitForExit(); Start-Sleep 3
}
