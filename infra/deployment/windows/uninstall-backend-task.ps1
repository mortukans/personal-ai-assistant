<#
.SYNOPSIS
    Stop and remove the backend Scheduled Task registered by install-backend-task.ps1.

.PARAMETER TaskName
    Scheduled Task name. Default: AssistantBackend.

.EXAMPLE
    .\uninstall-backend-task.ps1
#>
[CmdletBinding()]
param(
    [string]$TaskName = "AssistantBackend"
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
Write-Host "Removed Scheduled Task '$TaskName' (the database, blobs and logs under services\backend\var are kept)"
