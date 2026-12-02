<#
.SYNOPSIS
  Create a venv for services/pc-worker, install it, and run the worker with the mock adapter.
.DESCRIPTION
  The worker is outbound-only: it dials the backend (BACKEND_URL) and listens on nothing.
  Set WORKER_TOKEN (from pairing) in services/pc-worker/.env or the environment.
  The adapter defaults to 'mock' here; pass -Adapter claude_agent_sdk for the real one
  (needs ANTHROPIC_API_KEY from your environment / credential store; never commit it).
#>
[CmdletBinding()]
param(
    [ValidateSet('mock', 'claude_agent_sdk')]
    [string]$Adapter = 'mock',
    [switch]$SkipInstall
)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$svc = Join-Path $repoRoot 'services\pc-worker'
if (-not (Test-Path $svc)) { throw "Not found: $svc" }

Push-Location $svc
try {
    $venvPython = Join-Path $svc '.venv\Scripts\python.exe'
    if (-not (Test-Path $venvPython)) {
        Write-Host 'Creating virtual environment...'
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
        Write-Host 'Created .env from .env.example. Set BACKEND_URL and WORKER_TOKEN; file is git-ignored.'
    }

    $env:CLAUDE_ADAPTER = $Adapter
    Write-Host "Worker starting with CLAUDE_ADAPTER=$Adapter (outbound-only)"
    & $venvPython -m worker.main
}
finally {
    Pop-Location
}
