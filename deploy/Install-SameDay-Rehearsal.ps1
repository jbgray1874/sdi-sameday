<#
    SDI LIVE REHEARSAL COPY - install it on the server, once.            (29 November 2026, proposal 2)

    A second copy of SDI Live, beside the live one, where every release is tried first:
        C:\SDI_Rehearsal                 its own folder: code, chats and settings copied from C:\SDI_Automation
        service SDISameDayRehearsal      port 5021, LocalSystem, restarted by NSSM if it stops
        one firewall rule                5021, from private (office and VPN) addresses only
    It uses the live install's Python packages (C:\SDI_Automation\.venv-gpu) and reads the same past-jobs index,
    read-only. Its own AI budget is small (-CapUsd, default $3 a day) so a rehearsal can't run up the live bill.

    It NEVER touches the SDISameDay, SDICraft or SDIIntelligence services, C:\SDI_Automation (only read from), or
    C:\ClaudeVision.

    Run ON THE SERVER (10.0.0.5), in PowerShell opened with "Run as administrator":
        powershell -ExecutionPolicy Bypass -File C:\Tools\Install-SameDay-Rehearsal.ps1
    Copy the live chats and settings across again later (code is updated by Rehearse-SameDay.ps1):
        powershell -ExecutionPolicy Bypass -File C:\Tools\Install-SameDay-Rehearsal.ps1 -RefreshData
    Remove it completely:
        powershell -ExecutionPolicy Bypass -File C:\Tools\Install-SameDay-Rehearsal.ps1 -Remove
#>
[CmdletBinding()]
param(
    [string]$Live = "C:\SDI_Automation",
    [string]$Target = "C:\SDI_Rehearsal",
    [int]$Port = 5021,
    [double]$CapUsd = 3,
    [string]$Nssm = "C:\Tools\nssm.exe",
    [string[]]$AllowFrom = @("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"),
    [switch]$RefreshData,
    [switch]$Remove
)
$ErrorActionPreference = "Stop"
$Name = "SDISameDayRehearsal"
$Rule = "SDI SameDay Rehearsal $Port"
$Python = Join-Path $Live ".venv-gpu\Scripts\python.exe"

function Head([string]$Text) { Write-Host ""; Write-Host "== $Text" -ForegroundColor Cyan }
function Yes([string]$Text) { Write-Host "  [ok]    $Text" -ForegroundColor Green }
function Stop-Here([string]$Text) { Write-Host "  [STOP]  $Text" -ForegroundColor Red; Write-Host "          Nothing live was changed." -ForegroundColor Red; exit 1 }
function Nssm([string[]]$Arguments) { & $Nssm @Arguments | Out-Null; if ($LASTEXITCODE -ne 0) { Stop-Here "nssm $($Arguments -join ' ') failed (exit $LASTEXITCODE)." } }

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) { Stop-Here "Open PowerShell with 'Run as administrator' and run this again." }
if (-not (Test-Path -LiteralPath $Nssm)) { Stop-Here "No $Nssm - this is not the SDI Intelligence server." }

if ($Remove) {
    Head "Removing the rehearsal copy"
    if (Get-Service $Name -ErrorAction SilentlyContinue) { & $Nssm stop $Name | Out-Null; & $Nssm remove $Name confirm | Out-Null; Yes "Service $Name removed" }
    Get-NetFirewallRule -DisplayName $Rule -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    if (Test-Path -LiteralPath $Target) { Remove-Item -LiteralPath $Target -Recurse -Force; Yes "$Target removed" }
    exit 0
}

if (-not (Test-Path -LiteralPath "$Live\brief_lite\lite_app.py")) { Stop-Here "No live SDI Live at $Live." }
if (-not (Test-Path -LiteralPath $Python)) { Stop-Here "No Python at $Python - the live install's packages are needed." }

Head "1. Copying SDI Live into $Target"
# Code, chats (lite.db), settings (studio_data) and keys (.env) - not the logs, backups, renders or the picture cache.
$skipDirs = @("logs", "backups", "out", "client_files", ".venv", ".venv-gpu", "venv", "__pycache__", "all_img_thumbs")
$robo = @($Live, $Target, "/E", "/R:1", "/W:1", "/NP", "/NFL", "/NDL", "/NJH", "/NJS", "/XD") + $skipDirs + @("/XF", "*.log", "*.npz")
if ($RefreshData) { $robo = @($Live, $Target, "/E", "/R:1", "/W:1", "/NP", "/NFL", "/NDL", "/NJH", "/NJS", "/XD") + $skipDirs + @("/XF", "*.log", "*.npz", "*.py", "*.html") }
& robocopy @robo | Out-Null
if ($LASTEXITCODE -ge 8) { Stop-Here "The copy failed (robocopy $LASTEXITCODE)." }
New-Item -ItemType Directory -Force -Path "$Target\logs", "$Target\brief_lite\out" | Out-Null
Yes "Copied (live SDI Live only read from)"

Head "2. Its own small AI budget: `$$CapUsd a day"
$switch = Join-Path $Target "studio_data\ai_switch.json"
$cfg = if (Test-Path -LiteralPath $switch) { Get-Content -LiteralPath $switch -Raw | ConvertFrom-Json } else { [pscustomobject]@{} }
$cfg | Add-Member -NotePropertyName "brief_lite_daily_cap_usd" -NotePropertyValue $CapUsd -Force
$cfg | Add-Member -NotePropertyName "estimate_lite_on" -NotePropertyValue $false -Force     # never the runner from here
[IO.File]::WriteAllText($switch, ($cfg | ConvertTo-Json -Depth 8), (New-Object Text.UTF8Encoding($false)))
Yes "Rehearsal budget set; it can never send jobs to the estimating runner"

if ($RefreshData) {
    if (Get-Service $Name -ErrorAction SilentlyContinue) { & $Nssm restart $Name | Out-Null; Yes "Restarted $Name with the fresh data" }
    exit 0
}

Head "3. Service $Name on port $Port"
if (-not (Get-Service $Name -ErrorAction SilentlyContinue)) {
    Nssm @("install", $Name, $Python, "`"$Target\brief_lite\lite_app.py`"")
}
Nssm @("set", $Name, "DisplayName", "SDI Live - rehearsal copy (port $Port)")
Nssm @("set", $Name, "Description", "Rehearsal copy of SDI Live: every release is tried here first. Installed by Install-SameDay-Rehearsal.ps1.")
Nssm @("set", $Name, "AppDirectory", $Target)
Nssm @("set", $Name, "ObjectName", "LocalSystem")
Nssm @("set", $Name, "Start", "SERVICE_AUTO_START")
Nssm @("set", $Name, "AppExit", "Default", "Restart")
Nssm @("set", $Name, "AppStdout", "$Target\logs\$Name.log")
Nssm @("set", $Name, "AppStderr", "$Target\logs\$Name.log")
Nssm @("set", $Name, "AppEnvironmentExtra", "PYTHONUNBUFFERED=1", "PYTHONIOENCODING=utf-8", "BRIEF_LITE_PORT=$Port", "SDI_LIVE_RUNNER_ALLOCATED=no")
Nssm @("restart", $Name)
if (-not (Get-NetFirewallRule -DisplayName $Rule -ErrorAction SilentlyContinue)) {
    New-NetFirewallRule -DisplayName $Rule -Direction Inbound -Protocol TCP -LocalPort $Port -RemoteAddress $AllowFrom -Action Allow | Out-Null
}
Yes "Running on port $Port"

Head "4. Is it well?"
Start-Sleep -Seconds 20
try { $h = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/health" -TimeoutSec 20; Yes "Health: ok=$($h.ok) version=$($h.version)"; if ($h.problems) { $h.problems | ForEach-Object { Write-Host "  [check] $_" -ForegroundColor Yellow } } }
catch { Write-Host "  [check] Not answering yet - look at $Target\logs\$Name.log" -ForegroundColor Yellow }
Write-Host ""
Write-Host "  Rehearsal copy: http://10.0.0.5:$Port/   (office or VPN)" -ForegroundColor White
