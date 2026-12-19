# One-time setup: project-local virtual environment, packages and the model (about 25 MB).
# Nothing is installed system-wide. Use -Dev to add the test and sample-generator packages.
param([switch]$Dev)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$uv = (Get-Command uv -ErrorAction SilentlyContinue).Source
if (-not $uv) { $uv = Join-Path $env:LOCALAPPDATA "devtools\uv\uv.exe" }
$requirements = if ($Dev) { "requirements-dev.txt" } else { "requirements.txt" }

if (Test-Path $uv) {
    if (-not (Test-Path .venv)) { & $uv venv .venv --python 3.12 }
    & $uv pip install --python .venv\Scripts\python.exe -r $requirements
} else {
    if (-not (Test-Path .venv)) { py -3.12 -m venv .venv }
    & .venv\Scripts\python.exe -m pip install -r $requirements
}
if ($LASTEXITCODE -ne 0) { throw "Package installation failed." }
& .venv\Scripts\python.exe tools\download_models.py
if ($LASTEXITCODE -ne 0) { throw "Model download failed." }
Write-Host "Setup complete. Start the app with .\run.ps1"
