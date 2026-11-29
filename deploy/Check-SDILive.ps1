[CmdletBinding()]
param([string]$BaseUrl = "http://10.0.0.5:5020")
$ErrorActionPreference = "Stop"
$status = Invoke-RestMethod -Uri ($BaseUrl.TrimEnd("/") + "/api/version") -TimeoutSec 10
[pscustomobject]@{
    Version = $status.version
    PastJobs = $status.past_work.jobs
    HistoricalEstimates = $status.past_work.estimates
    PictureMatching = $status.past_work.pictures
    IndexStatus = $status.past_work.why
    DriveRead = $status.can_read
} | ConvertTo-Json -Depth 3
