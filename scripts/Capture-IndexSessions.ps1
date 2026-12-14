#requires -Version 5.1
[CmdletBinding()]
param([Parameter(Mandatory)][string[]] $Days)

$ErrorActionPreference = 'Stop'
# verify-session uses exit 1 for missing captures. Inspect its JSON before acting.
$PSNativeCommandUseErrorActionPreference = $false
Push-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
try {
    . "$PSScriptRoot\Import-DotEnv.ps1"
    Import-ProjectDotEnv
    $python = '.\.venv\Scripts\python.exe'
    $underlyings = @{ 'NSE:NIFTY50-INDEX' = 'NIFTY'; 'NSE:NIFTYBANK-INDEX' = 'BANKNIFTY' }
    foreach ($day in $Days) {
        $json = & $python -B -m trading verify-session $day
        if ($LASTEXITCODE -notin 0, 1) { throw "Cannot verify $day." }
        $audit = $json | ConvertFrom-Json
        if ($audit.both_indices_complete) {
            Write-Host "$day already verified."
            continue
        }
        if ($audit.archive_issues.Count -or $audit.sessions.Count -ne 2) {
            throw "Inspect the archive with verify-session $day before collecting."
        }
        foreach ($session in $audit.sessions) {
            if (-not $underlyings.ContainsKey($session.symbol) -or
                $session.calendar.kind -notin 'regular', 'special' -or
                ($session.quality -ne 'no capture' -and $session.minute_check.status -ne 'complete')) {
                throw "Inspect the schedule and evidence with verify-session $day before collecting."
            }
        }
        foreach ($session in $audit.sessions) {
            if ($session.quality -ne 'no capture') { continue }
            if (-not ($env:FYERS_APP_ID -and $env:FYERS_ACCESS_TOKEN)) {
                & "$PSScriptRoot\Connect-Fyers.ps1"
            }
            $underlying = $underlyings[$session.symbol]
            & $python -B -m trading fetch-history $underlying $day
            if ($LASTEXITCODE -ne 0) { throw "Capture stopped on $day for $underlying." }
        }
        & $python -B -m trading verify-session $day
        if ($LASTEXITCODE -ne 0) { throw "Incomplete session after capture on $day." }
        Write-Host "$day verified."
    }
} finally {
    Pop-Location
}
