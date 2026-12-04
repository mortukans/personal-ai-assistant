<#
.SYNOPSIS
    Register the backend (python -m uvicorn app.main:app) as a Windows Scheduled Task that
    starts at logon of the current user and restarts on failure (BUILD_SPEC §14).

.DESCRIPTION
    No third-party service wrapper. The task runs as the user who registers it, with the
    working directory set to services/backend so the app finds its .env, SQLite DB and
    var/blobs. stdout/stderr are appended to services/backend/var/logs/backend.log via
    cmd.exe redirection. Binds 127.0.0.1 by default: put TLS in front (e.g.
    `tailscale serve --bg 8077`), never expose the plain port. Re-running replaces the task.

.PARAMETER RepoPath
    Repository root. Default: three levels above this script.
.PARAMETER PythonPath
    Interpreter to run uvicorn with. Default: services/backend/.venv/Scripts/python.exe when
    it exists, otherwise the first `python` on PATH.
.PARAMETER BindHost
    Address uvicorn listens on. Default 127.0.0.1 (loopback only).
.PARAMETER Port
    Port uvicorn listens on. Default 8077.
.PARAMETER TaskName
    Scheduled Task name. Default: AssistantBackend.
.PARAMETER StartNow
    Also start the task right away (otherwise it starts at the next logon).

.EXAMPLE
    .\install-backend-task.ps1
    .\install-backend-task.ps1 -RepoPath C:\code\assistant -Port 8077 -StartNow
#>
[CmdletBinding()]
param(
    [string]$RepoPath = "",
    [string]$PythonPath = "",
    [string]$BindHost = "127.0.0.1",
    [int]$Port = 8077,
    [string]$TaskName = "AssistantBackend",
    [switch]$StartNow
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if (-not $RepoPath) {
    $RepoPath = Join-Path $PSScriptRoot "..\..\.."
}
$RepoPath = (Resolve-Path $RepoPath).Path
$serviceDir = Join-Path $RepoPath "services\backend"
if (-not (Test-Path (Join-Path $serviceDir "app\main.py"))) {
    throw "app\main.py not found under $serviceDir; pass -RepoPath <repo root>"
}

if (-not $PythonPath) {
    $venvPython = Join-Path $serviceDir ".venv\Scripts\python.exe"
    if (Test-Path $venvPython) {
        $PythonPath = $venvPython
    } else {
        $found = Get-Command python -ErrorAction SilentlyContinue
        if ($null -eq $found) {
            throw "no python found: create services\backend\.venv or pass -PythonPath"
        }
        $PythonPath = $found.Source
    }
}
$PythonPath = (Resolve-Path $PythonPath).Path

$logDir = Join-Path $serviceDir "var\logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$logFile = Join-Path $logDir "backend.log"

$uvicorn = "-m uvicorn app.main:app --host $BindHost --port $Port --log-level info"
# cmd.exe /s strips the outer quotes and runs the rest verbatim, so paths with spaces work.
$argument = '/d /s /c ""' + $PythonPath + '" ' + $uvicorn + ' >> "' + $logFile + '" 2>&1"'
$action = New-ScheduledTaskAction -Execute $env:ComSpec -Argument $argument -WorkingDirectory $serviceDir

$user = "$env:USERDOMAIN\$env:USERNAME"
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user

$settings = New-ScheduledTaskSettingsSet `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries
$settings.ExecutionTimeLimit = "PT0S"   # explicit "no limit" (the default would stop it after 3 days)

$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

$description = "Personal AI Assistant backend on ${BindHost}:$Port. Logs: $logFile"
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Settings $settings -Principal $principal -Description $description -Force | Out-Null

Write-Host "Registered Scheduled Task '$TaskName'"
Write-Host "  runs   : $PythonPath $uvicorn"
Write-Host "  cwd    : $serviceDir"
Write-Host "  log    : $logFile"
Write-Host "  trigger: at logon of $user, restart on failure 3x"

if ($StartNow) {
    Start-ScheduledTask -TaskName $TaskName
    Write-Host "Started. Check: Get-ScheduledTask -TaskName $TaskName | Get-ScheduledTaskInfo"
} else {
    Write-Host "Start now with: Start-ScheduledTask -TaskName $TaskName"
}
