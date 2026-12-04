<#
.SYNOPSIS
    Register the PC worker (python -m worker.main) as a Windows Scheduled Task that starts
    at logon of the current user and restarts on failure (BUILD_SPEC §14, "Start on boot").

.DESCRIPTION
    No third-party service wrapper. The task runs as the user who registers it, with the
    working directory set to services/pc-worker so the worker finds its .env (or the OS
    credential store with WORKER_SECRETS_BACKEND=keyring). stdout/stderr are appended to
    services/pc-worker/var/logs/worker.log via cmd.exe redirection (the Task Scheduler has
    no console of its own). Re-running the script replaces the task (idempotent).

.PARAMETER RepoPath
    Repository root. Default: three levels above this script.
.PARAMETER PythonPath
    Interpreter to run the worker with. Default: services/pc-worker/.venv/Scripts/python.exe
    when it exists, otherwise the first `python` on PATH.
.PARAMETER TaskName
    Scheduled Task name. Default: AssistantWorker.
.PARAMETER StartNow
    Also start the task right away (otherwise it starts at the next logon).

.EXAMPLE
    .\install-worker-task.ps1
    .\install-worker-task.ps1 -RepoPath C:\code\assistant -PythonPath C:\Python312\python.exe -StartNow
#>
[CmdletBinding()]
param(
    [string]$RepoPath = "",
    [string]$PythonPath = "",
    [string]$TaskName = "AssistantWorker",
    [switch]$StartNow
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if (-not $RepoPath) {
    $RepoPath = Join-Path $PSScriptRoot "..\..\.."
}
$RepoPath = (Resolve-Path $RepoPath).Path
$serviceDir = Join-Path $RepoPath "services\pc-worker"
if (-not (Test-Path (Join-Path $serviceDir "worker\main.py"))) {
    throw "worker\main.py not found under $serviceDir; pass -RepoPath <repo root>"
}

if (-not $PythonPath) {
    $venvPython = Join-Path $serviceDir ".venv\Scripts\python.exe"
    if (Test-Path $venvPython) {
        $PythonPath = $venvPython
    } else {
        $found = Get-Command python -ErrorAction SilentlyContinue
        if ($null -eq $found) {
            throw "no python found: create services\pc-worker\.venv or pass -PythonPath"
        }
        $PythonPath = $found.Source
    }
}
$PythonPath = (Resolve-Path $PythonPath).Path

$logDir = Join-Path $serviceDir "var\logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$logFile = Join-Path $logDir "worker.log"

# cmd.exe /s strips the outer quotes and runs the rest verbatim, so paths with spaces work.
$argument = '/d /s /c ""' + $PythonPath + '" -m worker.main >> "' + $logFile + '" 2>&1"'
$action = New-ScheduledTaskAction -Execute $env:ComSpec -Argument $argument -WorkingDirectory $serviceDir

$user = "$env:USERDOMAIN\$env:USERNAME"
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user

# Restart on failure 3x (1 min apart); never kill a long-running worker (no time limit);
# one instance at a time; keep running on battery.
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

$description = "Personal AI Assistant PC worker (outbound-only). Logs: $logFile"
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Settings $settings -Principal $principal -Description $description -Force | Out-Null

Write-Host "Registered Scheduled Task '$TaskName'"
Write-Host "  runs   : $PythonPath -m worker.main"
Write-Host "  cwd    : $serviceDir"
Write-Host "  log    : $logFile"
Write-Host "  trigger: at logon of $user, restart on failure 3x"

if ($StartNow) {
    Start-ScheduledTask -TaskName $TaskName
    Write-Host "Started. Check: Get-ScheduledTask -TaskName $TaskName | Get-ScheduledTaskInfo"
} else {
    Write-Host "Start now with: Start-ScheduledTask -TaskName $TaskName"
}
