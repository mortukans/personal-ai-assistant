<#
.SYNOPSIS
  Run ruff + pytest for services/backend and services/pc-worker (mirrors CI).
.DESCRIPTION
  Uses each package's .venv if present (create with dev-backend.ps1 / dev-worker.ps1),
  otherwise creates one and installs. Runs both packages even if the first fails,
  then exits non-zero if anything failed.
#>
[CmdletBinding()]
param(
    [switch]$SkipInstall
)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$failed = @()

function Invoke-PackageChecks {
    param([string]$Name, [string]$Dir)

    Write-Host "=== $Name ===" -ForegroundColor Cyan
    Push-Location $Dir
    try {
        $py = Join-Path $Dir '.venv\Scripts\python.exe'
        if (-not (Test-Path $py)) {
            if (Get-Command py -ErrorAction SilentlyContinue) { & py -3.12 -m venv .venv } else { & python -m venv .venv }
            if ($LASTEXITCODE -ne 0) { return $false }
        }
        if (-not $SkipInstall) {
            & $py -m pip install --quiet -e '.[dev]'
            if ($LASTEXITCODE -ne 0) { return $false }
        }
        & $py -m ruff check .
        $lintOk = ($LASTEXITCODE -eq 0)
        & $py -m pytest -q
        $testOk = ($LASTEXITCODE -eq 0)
        return ($lintOk -and $testOk)
    }
    finally {
        Pop-Location
    }
}

foreach ($pkg in @(
        @{ Name = 'backend'; Dir = (Join-Path $repoRoot 'services\backend') },
        @{ Name = 'pc-worker'; Dir = (Join-Path $repoRoot 'services\pc-worker') })) {
    if (-not (Invoke-PackageChecks -Name $pkg.Name -Dir $pkg.Dir)) { $failed += $pkg.Name }
}

if ($failed.Count -gt 0) {
    Write-Host "FAILED: $($failed -join ', ')" -ForegroundColor Red
    exit 1
}
Write-Host 'All checks passed.' -ForegroundColor Green
