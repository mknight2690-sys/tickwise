# PolyTimeSync: checks clock offset vs time.cloudflare.com every run; forces a resync if |offset| > 0.25s. Log: <install dir>\timesync.log
$log=Join-Path $PSScriptRoot 'timesync.log'
$line = (w32tm /stripchart /computer:time.cloudflare.com /samples:1 /dataonly 2>&1 | Select-String -Pattern '[+-]\d+\.\d+s' | Select-Object -Last 1)
$off = $null; if ($line -and ($line.ToString() -match '([+-]\d+\.\d+)s')) { $off = [double]$Matches[1] }
$act = 'ok'
if ($off -eq $null) { $act = 'no-sample'; w32tm /resync /nowait | Out-Null }
elseif ([math]::Abs($off) -gt 0.25) { $act = 'resync'; w32tm /resync /force | Out-Null }
Add-Content $log "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') offset=$off s action=$act"
if ((Get-Item $log).Length -gt 200KB) { Get-Content $log -Tail 500 | Set-Content $log }
