# Start the web UI (default), or pass CLI arguments:  .\run.ps1 scan "D:\Some folder"
Set-Location $PSScriptRoot
if (-not (Test-Path .venv\Scripts\python.exe)) { Write-Host "Run .\setup.ps1 first."; exit 1 }
$env:HF_HUB_OFFLINE = "1"
if ($args.Count -eq 0) { & .venv\Scripts\python.exe -m twinsift.cli serve }
else { & .venv\Scripts\python.exe -m twinsift.cli @args }
exit $LASTEXITCODE
