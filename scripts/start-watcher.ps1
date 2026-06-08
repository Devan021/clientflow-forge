$ErrorActionPreference = "Stop"

$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$python = "python"
$script = Join-Path $root "clientflow_forge\agent.py"
$log = Join-Path $root "logs\watcher-stdout.log"

New-Item -ItemType Directory -Force -Path (Join-Path $root "logs") | Out-Null
Start-Process -FilePath $python -ArgumentList @($script, "watch") -WorkingDirectory $root -RedirectStandardOutput $log -RedirectStandardError (Join-Path $root "logs\watcher-stderr.log") -WindowStyle Hidden
Write-Host "ClientFlow Forge watcher started. Inbox: $root\inbox"
