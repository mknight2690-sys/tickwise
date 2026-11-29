$W=$PSScriptRoot; $env:TW_WEB_CONFIG="$W\web_config.json"
while($true){
  Add-Content "$W\data\runner.log" "$(Get-Date -f s) start web"
  $p = Start-Process -FilePath 'node.exe' -ArgumentList "$W\server.js" -WorkingDirectory $W -WindowStyle Hidden -PassThru -RedirectStandardOutput "$W\data\node_out.log" -RedirectStandardError "$W\data\node_err.log"
  try { $p.PriorityClass = 'BelowNormal' } catch {}
  $p.WaitForExit(); Start-Sleep 3
}
