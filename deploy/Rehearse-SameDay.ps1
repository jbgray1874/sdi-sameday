<#
    SDI LIVE - TRY A RELEASE ON THE REHEARSAL COPY FIRST.                 (29 November 2026, proposal 2)

    From the laptop, exactly like Update-SameDay.ps1, but it updates the rehearsal copy (C:\SDI_Rehearsal, port 5021)
    and never the live SDI Live:
        & .\Rehearse-SameDay.ps1 -Branch claude/inspiring-planck-8juriz -Commit 419818b
    It fetches that exact commit, copies the code (never the rehearsal's chats, settings or keys), restarts
    SDISameDayRehearsal, waits until it reports that commit, then reads its health page.
    Only when it says REHEARSAL OK is the same -Commit given to Update-SameDay.ps1 for the live server.

    Needs Install-SameDay-Rehearsal.ps1 to have been run once on the server.
#>
[CmdletBinding()]
param(
    [string]$Branch = "claude/inspiring-planck-8juriz",
    [string]$Commit = "",
    [string]$HealthFile = "",            # tests only: judge a saved /api/health answer, change nothing
    [string]$Server = "10.0.0.5",
    [string]$Repo = "https://jbgray1874@github.com/jbgray1874/sdi-sameday.git",
    [string]$Code = "C:\SameDayRehearsalCode",
    [int]$Port = 5021
)
$ErrorActionPreference = "Continue"
$Target = "\\$Server\c$\SDI_Rehearsal"
$Name = "SDISameDayRehearsal"

function Head([string]$Text) { Write-Host ""; Write-Host "== $Text" -ForegroundColor Cyan }
function Yes([string]$Text) { Write-Host "  [ok]    $Text" -ForegroundColor Green }
function Stop-Here([string]$Text) { Write-Host "  [STOP]  $Text" -ForegroundColor Red; Write-Host "          The live SDI Live was not touched." -ForegroundColor Red; exit 1 }
function RunGit([string[]]$Arguments) { & git.exe -C $Code @Arguments | Out-Host; return $LASTEXITCODE }
function State { $q = (& sc.exe "\\$Server" query $Name 2>&1) -join " "; if ($q -match "STATE\s*:\s*\d+\s+(\w+)") { return $Matches[1] }; if ($q -match "1060") { return "MISSING" }; return "UNKNOWN" }

function Show-Verdict($h, [string]$short) {
    foreach ($p in @($h.problems)) { if ($p) { Write-Host "  [check] $p" -ForegroundColor Yellow } }
    Write-Host ""
    if ($h.ok) {
        Write-Host "  REHEARSAL OK - $short. Try it at http://${Server}:$Port/ , then release it:" -ForegroundColor Green
        Write-Host "  & `"`$env:TEMP\sdilive-21nov\Update-SameDay.ps1`" -Branch $Branch -Commit $short" -ForegroundColor White
        exit 0
    }
    Write-Host "  REHEARSAL NOT OK - fix the problems above before releasing $short." -ForegroundColor Yellow
    exit 1                                                # 29 Nov 2026 review: automation must see the failure
}
if ($HealthFile) { Show-Verdict (Get-Content -LiteralPath $HealthFile -Raw | ConvertFrom-Json) "test" }

Head "1. Checks"
if ($Commit -notmatch '^[0-9a-fA-F]{7,40}$') { Stop-Here "-Commit should be a commit number such as 419818b." }
if (-not (Test-Path -LiteralPath "$Target\.sdi-rehearsal")) { Stop-Here "$Target has no .sdi-rehearsal marker - it isn't a rehearsal copy made by Install-SameDay-Rehearsal.ps1." }
if (-not (Test-Path -LiteralPath "$Target\brief_lite\lite_app.py")) { Stop-Here "No rehearsal copy at $Target - run Install-SameDay-Rehearsal.ps1 on the server first." }
if ((State) -eq "MISSING") { Stop-Here "No $Name service on $Server - run Install-SameDay-Rehearsal.ps1 on the server first." }
Yes "Rehearsal copy and its service are there"

Head "2. Fetching $Commit"
if (Test-Path -LiteralPath "$Code\.git") { if ((RunGit @("fetch", "-q", "origin", $Branch)) -ne 0) { Stop-Here "Could not fetch $Branch." } }
else { & git.exe clone -q --branch $Branch $Repo $Code | Out-Host; if ($LASTEXITCODE -ne 0) { Stop-Here "Could not clone sdi-sameday." } }
if ((RunGit @("cat-file", "-e", "$Commit^{commit}")) -ne 0) { Stop-Here "Commit $Commit wasn't found on $Branch." }
if ((RunGit @("checkout", "-q", "--detach", $Commit)) -ne 0) { Stop-Here "Could not check out $Commit." }
$short = ((& git.exe -C $Code rev-parse --short HEAD) -join "").Trim()
Yes "At $short"

Head "3. Copying the code to the rehearsal copy"
$skipDirs = @(".git", "backups", ".venv", ".venv-gpu", "venv", "__pycache__", "out", "client_files", "studio_data", "logs", "all_img_thumbs")
$skipFiles = @(".env", "*.db", "*.db-wal", "*.db-shm", "*.npz", "*.pyc", "*.log", "client_profiles.json")
$robo = @("$Code\SDI_Automation", $Target, "/E", "/R:2", "/W:5", "/NP", "/NFL", "/NDL", "/NJH", "/NJS", "/XD") + $skipDirs + @("/XF") + $skipFiles
& robocopy @robo | Out-Null
if ($LASTEXITCODE -ge 8) { Stop-Here "The copy failed (robocopy $LASTEXITCODE)." }
$want = "rehearsal $Branch $short"
[IO.File]::WriteAllLines("$Target\brief_lite\VERSION.txt", [string[]]@($want), (New-Object Text.ASCIIEncoding))
Yes "Copied"

Head "4. Restarting the rehearsal copy and checking it"
& sc.exe "\\$Server" stop $Name 2>&1 | Out-Null; Start-Sleep -Seconds 6
& sc.exe "\\$Server" start $Name 2>&1 | Out-Null
$now = ""; $deadline = (Get-Date).AddSeconds(150)
while ((Get-Date) -lt $deadline) {
    try { $now = [string](Invoke-RestMethod -Uri "http://${Server}:$Port/api/version" -TimeoutSec 5).version } catch { $now = "" }
    if ($now -eq $want) { break }; Start-Sleep -Seconds 5
}
if ($now -ne $want) { Stop-Here "The rehearsal copy is not answering with $short (it says '$now'). See \\$Server\c$\SDI_Rehearsal\logs\$Name.log" }
Yes "Running $short"
# The health page needs the team access code from another computer (29 Nov 2026): asked for here, never shown or kept.
$plain = $env:SDI_LIVE_CODE
if (-not $plain) {
    $sec = Read-Host "Team access code, to read the health page (not shown)" -AsSecureString
    $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec))
}
if (-not $plain) {
    # 2 Dec 2026 (James doesn't use the old team code): Enter skips it - the update is done; health is read on the server
    Write-Host "  [ok]    Rehearsal updated to $short. Health not read from here (no access code) - on the server run:" -ForegroundColor Green
    Write-Host "          Invoke-RestMethod http://127.0.0.1:$Port/api/health" -ForegroundColor Green
    exit 0
}
$web = New-Object Microsoft.PowerShell.Commands.WebRequestSession
$web.Cookies.Add((New-Object System.Net.Cookie("lite_access", $plain, "/", $Server)))
try { $h = Invoke-RestMethod -Uri "http://${Server}:$Port/api/health" -TimeoutSec 20 -WebSession $web }
catch {
    $status = try { [int]$_.Exception.Response.StatusCode } catch { 0 }
    if ($status -eq 401) { Stop-Here "The health page refused the access code - check it and run this again." }
    Stop-Here "The health page did not answer."
}
finally { $plain = $null; $sec = $null }
Show-Verdict $h $short
