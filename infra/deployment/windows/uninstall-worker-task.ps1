<#
.SYNOPSIS
    Stop and remove the PC worker Scheduled Task registered by install-worker-task.ps1.

.PARAMETER TaskName
    Scheduled Task name. Default: AssistantWorker.

.EXAMPLE
    .\uninstall-worker-task.ps1
#>
[CmdletBinding()]
param(
    [string]$TaskName = "AssistantWorker"
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($null -eq $task) {
    Write-Host "Scheduled Task '$TaskName' is not registered; nothing to do."
    exit 0
}

if ($task.State -eq "Running") {
    # Ending the task ends cmd.exe and the python it started (same job object).
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Write-Host "Stopped running task '$TaskName'"
}

Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
Write-Host "Removed Scheduled Task '$TaskName' (logs under services\pc-worker\var\logs are kept)"
