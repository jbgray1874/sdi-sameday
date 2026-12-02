<#
    SDI LIVE REHEARSAL COPY - install it on the server, once.            (29 November 2026, proposal 2)

    A second copy of SDI Live, beside the live one, where every release is tried first:
        C:\SDI_Rehearsal                 its own folder: code, chats and settings copied from C:\SDI_Automation
        service SDISameDayRehearsal      port 5021, LocalSystem, restarted by NSSM if it stops
        one firewall rule                5021, from private (office and VPN) addresses only
    It uses the live install's Python packages (C:\SDI_Automation\.venv-gpu) and its own copies of the indexes.

    What a rehearsal can never do (set every time this runs):
        file client packs into the shared "Tested client packs" folder   (packs_folder = "")
        send WhatsApp messages                                            (no WhatsApp token)
        send work to the estimating runner, or run Estimate Lite          (both switched off)

    Safety (29 Nov 2026 review): the folder is checked before anything is copied or removed - never the live folder,
    never one inside it or holding it, never a drive root, never through a link (junction or symlink), and an existing
    folder only when it carries this script's marker file (.sdi-rehearsal). Chats are copied with SQLite's own backup,
    checked, and swapped in with the rehearsal service stopped - never as half-written files.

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
    [string]$Nssm = "C:\Tools\nssm.exe",
    [string[]]$AllowFrom = @("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"),
    [switch]$RefreshData,
    [switch]$Remove,
    [switch]$CheckOnly                    # only say whether -Target is a safe rehearsal folder (used by the tests)
)

#region safety
$Marker = ".sdi-rehearsal"
function Get-FullPath([string]$p) { return [IO.Path]::GetFullPath($p).TrimEnd('\', '/') }
function Test-Inside([string]$child, [string]$parent) {
    $sep = [IO.Path]::DirectorySeparatorChar
    return ((Get-FullPath $child) + $sep).StartsWith((Get-FullPath $parent) + $sep, [StringComparison]::OrdinalIgnoreCase)
}
function Get-RehearsalProblem([string]$Target, [string]$Live, [switch]$MustHaveMarker) {
    if (-not $Target) { return "no rehearsal folder was given" }
    $t = Get-FullPath $Target
    $l = Get-FullPath $Live
    $root = ([IO.Path]::GetPathRoot($t)).TrimEnd('\', '/')
    if (-not $t -or $t -eq $root) { return "$t is a drive root" }
    if ((Test-Inside $t $l) -or (Test-Inside $l $t)) { return "$t is, or overlaps, the live SDI Live at $l" }
    $p = $t
    while ($p) {
        if (Test-Path -LiteralPath $p) {
            $item = Get-Item -LiteralPath $p -Force
            if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { return "$p is a link to somewhere else" }
        }
        $up = Split-Path -Parent $p
        if (-not $up -or $up -eq $p) { break }
        $p = $up
    }
    if (Test-Path -LiteralPath $t) {
        $hasMarker = Test-Path -LiteralPath (Join-Path $t $Marker)
        $empty = -not (Get-ChildItem -LiteralPath $t -Force | Select-Object -First 1)
        if (-not $hasMarker -and ($MustHaveMarker -or -not $empty)) { return "$t exists and is not a rehearsal copy (no $Marker in it)" }
    } elseif ($MustHaveMarker) {
        return "$t doesn't exist"
    }
    return ""
}
#endregion

if ($CheckOnly) {
    $why = Get-RehearsalProblem $Target $Live -MustHaveMarker:($Remove -or $RefreshData)
    if ($why) { Write-Output "UNSAFE: $why"; exit 1 }
    Write-Output "SAFE"; exit 0
}

$ErrorActionPreference = "Stop"
$Name = "SDISameDayRehearsal"
$Rule = "SDI SameDay Rehearsal $Port"
$Python = Join-Path $Live ".venv-gpu\Scripts\python.exe"

function Head([string]$Text) { Write-Host ""; Write-Host "== $Text" -ForegroundColor Cyan }
function Yes([string]$Text) { Write-Host "  [ok]    $Text" -ForegroundColor Green }
function Stop-Here([string]$Text) { Write-Host "  [STOP]  $Text" -ForegroundColor Red; Write-Host "          Nothing live was changed." -ForegroundColor Red; exit 1 }
function Nssm([string[]]$Arguments) { & $Nssm @Arguments | Out-Null; if ($LASTEXITCODE -ne 0) { Stop-Here "nssm $($Arguments -join ' ') failed (exit $LASTEXITCODE)." } }
function Stop-RehearsalService {
    $service = Get-Service $Name -ErrorAction SilentlyContinue
    if ($service -and $service.Status -ne 'Stopped') {
        Nssm @("stop", $Name)
        try { $service.WaitForStatus([ServiceProcess.ServiceControllerStatus]::Stopped, [TimeSpan]::FromSeconds(30)) }
        catch { Stop-Here "Service $Name didn't stop within 30 seconds - its files were left alone." }
    }
}

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) { Stop-Here "Open PowerShell with 'Run as administrator' and run this again." }
if (-not (Test-Path -LiteralPath $Nssm)) { Stop-Here "No $Nssm - this is not the SDI Intelligence server." }

$why = Get-RehearsalProblem $Target $Live -MustHaveMarker:($Remove -or $RefreshData)
if ($why) { Stop-Here "Refused: $why." }
$Target = Get-FullPath $Target

if ($Remove) {
    Head "Removing the rehearsal copy at $Target"
    if (Get-Service $Name -ErrorAction SilentlyContinue) {
        Stop-RehearsalService
        Nssm @("remove", $Name, "confirm")
        Yes "Service $Name removed"
    }
    Get-NetFirewallRule -DisplayName $Rule -ErrorAction SilentlyContinue | Remove-NetFirewallRule
    Remove-Item -LiteralPath $Target -Recurse -Force
    Yes "$Target removed"
    exit 0
}

if (-not (Test-Path -LiteralPath "$Live\brief_lite\lite_app.py")) { Stop-Here "No live SDI Live at $Live." }
if (-not (Test-Path -LiteralPath $Python)) { Stop-Here "No Python at $Python - the live install's packages are needed." }

Stop-RehearsalService

Head "1. Copying SDI Live into $Target"
New-Item -ItemType Directory -Force -Path $Target | Out-Null
Set-Content -LiteralPath (Join-Path $Target $Marker) -Value "SDI Live rehearsal copy - made by Install-SameDay-Rehearsal.ps1 from $Live" -Encoding ASCII
# Code and settings as files; never the databases (copied below with SQLite's backup), logs, backups, renders or caches.
# 2 Dec 2026: past_work (the server's own build of the past-work index, from W:) is data too - the rehearsal reads live's
$skipDirs = @("logs", "backups", "out", "client_files", ".venv", ".venv-gpu", "venv", "__pycache__", "all_img_thumbs", "past_work")
$skipFiles = @("*.log", "*.npz", "*.db", "*.db-wal", "*.db-shm", "*.db-journal", "all_img_meta.json", "master_index.json",
               "pdf_fields_index.jsonl")
if ($RefreshData) { $skipFiles += @("*.py", "*.html", "*.js", "*.css") }      # a refresh brings data, not code
$robo = @($Live, $Target, "/E", "/R:1", "/W:1", "/NP", "/NFL", "/NDL", "/NJH", "/NJS", "/XD") + $skipDirs + @("/XF") + $skipFiles
& robocopy @robo | Out-Null
if ($LASTEXITCODE -ge 8) { Stop-Here "The copy failed (robocopy $LASTEXITCODE)." }
New-Item -ItemType Directory -Force -Path "$Target\logs", "$Target\brief_lite\out" | Out-Null
Yes "Code and settings copied (live SDI Live only read from)"

Head "2. Chats and indexes, copied with SQLite's own backup and checked"
$snap = Join-Path $Target "logs\snapshot_db.py"
@'
import os, sqlite3, sys
src, dst = sys.argv[1], sys.argv[2]
tmp = dst + ".new"
if os.path.exists(tmp):
    os.remove(tmp)
s = sqlite3.connect(src, timeout=60)
d = sqlite3.connect(tmp)
s.backup(d)
s.close()
ok = d.execute("PRAGMA integrity_check").fetchone()[0]
d.close()
if ok != "ok":
    os.remove(tmp)
    print("integrity check failed: " + ok)
    sys.exit(2)
for side in ("-wal", "-shm", "-journal"):
    if os.path.exists(dst + side):
        os.remove(dst + side)
os.replace(tmp, dst)
print("ok")
'@ | Set-Content -LiteralPath $snap -Encoding UTF8
$dbs = Get-ChildItem -LiteralPath $Live -Recurse -File -Filter *.db -ErrorAction SilentlyContinue |
    Where-Object { $_.FullName -notmatch '\\(backups|\.venv[^\\]*|venv|logs)\\' }
foreach ($db in $dbs) {
    $rel = $db.FullName.Substring($Live.TrimEnd('\').Length).TrimStart('\')
    $dst = Join-Path $Target $rel
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dst) | Out-Null
    $out = & $Python $snap $db.FullName $dst 2>&1
    if ($LASTEXITCODE -ne 0) { Stop-Here "Couldn't copy $rel safely: $out" }
    Yes "$rel"
}

Head "3. What a rehearsal may do"
$switch = Join-Path $Target "studio_data\ai_switch.json"
$cfg = if (Test-Path -LiteralPath $switch) { Get-Content -LiteralPath $switch -Raw | ConvertFrom-Json } else { [pscustomobject]@{} }
# The AI budget is left as live has it (brief_lite_daily_cap_usd in the copied ai_switch.json).
$cfg | Add-Member -NotePropertyName "estimate_lite_on" -NotePropertyValue $false -Force          # never the runner
$cfg | Add-Member -NotePropertyName "estimate_lite_engine_on" -NotePropertyValue $false -Force   # nor Estimate Lite
$cfg | Add-Member -NotePropertyName "packs_folder" -NotePropertyValue "" -Force                 # never the shared packs folder
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $switch) | Out-Null
[IO.File]::WriteAllText($switch, ($cfg | ConvertTo-Json -Depth 8), (New-Object Text.UTF8Encoding($false)))
Yes "No pack filing, no runner, no Estimate Lite, no WhatsApp (AI budget as live)"

Head "4. Service $Name on port $Port"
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
Nssm @("set", $Name, "AppEnvironmentExtra", "PYTHONUNBUFFERED=1", "PYTHONIOENCODING=utf-8", "BRIEF_LITE_PORT=$Port",
       "SDI_LIVE_RUNNER_ALLOCATED=no", "WA_ACCESS_TOKEN=", "WA_PHONE_ID=")
Nssm @("start", $Name)                                    # stopped above, before the copy
if (-not (Get-NetFirewallRule -DisplayName $Rule -ErrorAction SilentlyContinue)) {
    New-NetFirewallRule -DisplayName $Rule -Direction Inbound -Protocol TCP -LocalPort $Port -RemoteAddress $AllowFrom -Action Allow | Out-Null
}
Yes "Running on port $Port"

Head "5. Is it well?"
Start-Sleep -Seconds 20
try {
    $h = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/health" -TimeoutSec 20
    Yes "Health: ok=$($h.ok) version=$($h.version)"
    foreach ($p in @($h.problems)) { if ($p) { Write-Host "  [check] $p" -ForegroundColor Yellow } }
} catch { Write-Host "  [check] Not answering yet - look at $Target\logs\$Name.log" -ForegroundColor Yellow }
Write-Host ""
Write-Host "  Rehearsal copy: http://10.0.0.5:$Port/   (office or VPN)" -ForegroundColor White
