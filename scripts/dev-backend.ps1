<#
.SYNOPSIS
  Create a venv for services/backend, install it, and run uvicorn on port 8077.
.PARAMETER Port
  Port to listen on (default 8077).
.PARAMETER NoReload
  Disable uvicorn auto-reload.
.PARAMETER SkipInstall
  Skip pip install (faster restarts).
#>
[CmdletBinding()]
param(
    [int]$Port = 8077,
    [switch]$NoReload,
    [switch]$SkipInstall
)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$svc = Join-Path $repoRoot 'services\backend'
if (-not (Test-Path $svc)) { throw "Not found: $svc" }

Push-Location $svc
try {
    $venvPython = Join-Path $svc '.venv\Scripts\python.exe'
    if (-not (Test-Path $venvPython)) {
        Write-Host 'Creating virtual environment...'
        # Prefer the Windows py launcher for 3.12; fall back to python.
        if (Get-Command py -ErrorAction SilentlyContinue) { & py -3.12 -m venv .venv } else { & python -m venv .venv }
        if ($LASTEXITCODE -ne 0) { throw 'venv creation failed (is Python 3.12 installed?)' }
    }

    if (-not $SkipInstall) {
        & $venvPython -m pip install --quiet --upgrade pip
        & $venvPython -m pip install --quiet -e '.[dev]'
        if ($LASTEXITCODE -ne 0) { throw 'pip install failed' }
    }

    if (-not (Test-Path '.env') -and (Test-Path '.env.example')) {
        Copy-Item '.env.example' '.env'
        Write-Host 'Created .env from .env.example. Review it; it is git-ignored.'
    }

    $uvArgs = @('-m', 'uvicorn', 'app.main:app', '--port', $Port)
    if (-not $NoReload) { $uvArgs += '--reload' }
    Write-Host "Backend: http://localhost:$Port  (docs: /docs, health: /health)"
    & $venvPython @uvArgs
}
finally {
    Pop-Location
}
