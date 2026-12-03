# Register scheduled tasks for ashare-news local sync
# Usage: .\setup_tasks.ps1       to install
#        .\setup_tasks.ps1 -Remove   to uninstall

param([switch]$Remove)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Sync = Join-Path $Root 'run_sync.bat'
$Report = Join-Path $Root 'run_report.bat'
$TaskSync = 'AshareNews-Sync'
$TaskReport = 'AshareNews-Report'

if ($Remove) {
    foreach ($t in @($TaskSync, $TaskReport)) {
        if (Get-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue) {
            Unregister-ScheduledTask -TaskName $t -Confirm:$false
            Write-Host "Removed: $t"
        }
    }
    exit 0
}

# Task 1: every 10 minutes during 09:00-11:50 and 13:00-15:50
# One Daily trigger per time point so Windows computes NextRunTime correctly.
$triggers = @()
foreach ($hour in @(9, 13)) {
    for ($minute = 0; $minute -le 50; $minute += 10) {
        $time = '{0:D2}:{1:D2}' -f $hour, $minute
        $triggers += New-ScheduledTaskTrigger -Daily -At $time
    }
}

$action = New-ScheduledTaskAction -Execute $Sync
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 5) -StartWhenAvailable -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $TaskSync -Action $action -Trigger $triggers -Settings $settings -Force | Out-Null
Write-Host "Registered: $TaskSync (every 10 min in trading hours)"

# Task 2: daily report at 16:00
$reportTrigger = New-ScheduledTaskTrigger -Daily -At '16:00'
$reportAction = New-ScheduledTaskAction -Execute $Report
$reportSettings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 30) -StartWhenAvailable -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $TaskReport -Action $reportAction -Trigger $reportTrigger -Settings $reportSettings -Force | Out-Null
Write-Host "Registered: $TaskReport (daily 16:00)"

Write-Host ''
Write-Host 'Current tasks:'
Get-ScheduledTask -TaskName 'AshareNews-*' | ForEach-Object {
    $info = $_ | Get-ScheduledTaskInfo
    '{0}: {1}, next {2}' -f $_.TaskName, $_.State, $info.NextRunTime
}
