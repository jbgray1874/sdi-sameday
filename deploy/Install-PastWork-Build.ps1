<#
    SDI LIVE - THE PAST-WORK INDEX, BUILT ON THE SERVER FROM W: EVERY NIGHT.          (2 December 2026)

    Replaces Muhammad's laptop build (its K: folder is gone). Adds ONE scheduled task, "SDI Live Past Work Build",
    20:00 every night, as SYSTEM, at low priority, stopping by 06:00:
        C:\SDI_Automation\.venv-gpu\Scripts\python.exe C:\SDI_Automation\brief_lite\rebuild_past_work.py --all --hours 10
    It reads W: (read only), makes thumbnails and the picture index on C:, builds the past-jobs list beside the live one,
    checks it, and swaps it in only if the checks pass. The first build takes a few nights; then only what's new.
    Log: C:\SDI_Automation\logs\index_refresh.log     Progress: ...rebuild_past_work.py --status

    Run ON THE SERVER, PowerShell "Run as administrator":
        powershell -ExecutionPolicy Bypass -File C:\Tools\Install-PastWork-Build.ps1
    Remove:  ... -File C:\Tools\Install-PastWork-Build.ps1 -Remove
#>
[CmdletBinding()]
param([string]$Live = "C:\SDI_Automation", [string]$At = "20:00", [double]$Hours = 10, [switch]$Remove)
$ErrorActionPreference = "Stop"
$Task = "SDI Live Past Work Build"
if ($Remove) { Unregister-ScheduledTask -TaskName $Task -Confirm:$false -ErrorAction SilentlyContinue; Write-Host "Removed $Task"; exit 0 }
$py = Join-Path $Live ".venv-gpu\Scripts\python.exe"
$script = Join-Path $Live "brief_lite\rebuild_past_work.py"
if (-not (Test-Path -LiteralPath $py)) { Write-Host "No Python at $py" -ForegroundColor Red; exit 1 }
if (-not (Test-Path -LiteralPath $script)) { Write-Host "No $script - deploy SDI Live first" -ForegroundColor Red; exit 1 }
$action = New-ScheduledTaskAction -Execute $py -Argument "`"$script`" --all --hours $Hours" -WorkingDirectory (Join-Path $Live "brief_lite")
$trigger = New-ScheduledTaskTrigger -Daily -At $At
$principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Hours ($Hours + 1)) -StartWhenAvailable -Priority 7
Register-ScheduledTask -TaskName $Task -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
Write-Host "  [ok]    '$Task' runs every night at $At for up to $Hours hours." -ForegroundColor Green
Write-Host "          Start it now:  Start-ScheduledTask -TaskName '$Task'" -ForegroundColor Gray
Write-Host "          Progress:      & `"$py`" `"$script`" --status" -ForegroundColor Gray
