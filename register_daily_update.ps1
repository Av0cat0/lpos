# Registers a daily Windows scheduled task that runs run_update.bat (build_data.py).
# Run once:  powershell -ExecutionPolicy Bypass -File register_daily_update.ps1 [-Time 03:00]
# Remove:    Unregister-ScheduledTask -TaskName "JobRadar daily data update" -Confirm:$false
param(
    [string]$Time = "03:00",
    [string]$TaskName = "JobRadar daily data update"
)

$dir = $PSScriptRoot
$py = (Get-Command python -ErrorAction Stop).Source

$action = New-ScheduledTaskAction -Execute "`"$dir\run_update.bat`"" -Argument "`"$py`"" -WorkingDirectory $dir
$trigger = New-ScheduledTaskTrigger -Daily -At $Time
# StartWhenAvailable: if the PC was off at $Time, run as soon as it's back on.
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 6)

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Description "Refreshes JobRadar data/companies.json from the Israeli Tech Map dataset." -Force | Out-Null
Write-Host "Registered '$TaskName' daily at $Time using $py. Log: $dir\data\update.log"
