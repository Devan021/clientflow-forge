$ErrorActionPreference = "Stop"

$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$python = "python"

Start-Process -FilePath $python -ArgumentList @("-m", "clientflow_forge.dashboard", "--port", "8788") -WorkingDirectory $root -WindowStyle Hidden
Write-Host "ClientFlow Forge dashboard started at http://localhost:8788"
