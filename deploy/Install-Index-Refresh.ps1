<#
    SDI LIVE - NIGHTLY ESTIMATES INDEX REFRESH, CHECKED BEFORE IT GOES LIVE.   (29 November 2026, proposal 3)

    Adds ONE scheduled task, "SDI Live Estimates Refresh", 02:15 every night, as SYSTEM:
        C:\SDI_Automation\.venv-gpu\Scripts\python.exe C:\SDI_Automation\brief_lite\refresh_index.py --estimates
    It reads new and changed estimate sheets from K: (read only), builds the index beside the live one, checks it, and
    swaps it in only if the checks pass; otherwise the live index keeps serving. Its log:
        C:\SDI_Automation\logs\index_refresh.log
    The past-jobs index is copied from K: by the SameDay watch as before; it now runs the same checks first.

    Run ON THE SERVER, PowerShell "Run as administrator":
        powershell -ExecutionPolicy Bypass -File C:\Tools\Install-Index-Refresh.ps1
    Remove:  ... -File C:\Tools\Install-Index-Refresh.ps1 -Remove
#>
[CmdletBinding()]
param([string]$Live = "C:\SDI_Automation", [string]$At = "02:15", [switch]$Remove)
$ErrorActionPreference = "Stop"
$Task = "SDI Live Estimates Refresh"
if ($Remove) { Unregister-ScheduledTask -TaskName $Task -Confirm:$false -ErrorAction SilentlyContinue; Write-Host "Removed $Task"; exit 0 }
$py = Join-Path $Live ".venv-gpu\Scripts\python.exe"
$script = Join-Path $Live "brief_lite\refresh_index.py"
if (-not (Test-Path -LiteralPath $py)) { Write-Host "No Python at $py" -ForegroundColor Red; exit 1 }
if (-not (Test-Path -LiteralPath $script)) { Write-Host "No $script - deploy SDI Live first" -ForegroundColor Red; exit 1 }
$action = New-ScheduledTaskAction -Execute $py -Argument "`"$script`" --estimates" -WorkingDirectory (Join-Path $Live "brief_lite")
$trigger = New-ScheduledTaskTrigger -Daily -At $At
$principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Hours 3) -StartWhenAvailable
Register-ScheduledTask -TaskName $Task -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
Write-Host "  [ok]    '$Task' runs every night at $At. Try it now:  Start-ScheduledTask -TaskName '$Task'" -ForegroundColor Green
Write-Host "          then read $Live\logs\index_refresh.log" -ForegroundColor Gray
