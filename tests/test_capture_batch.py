"""Offline orchestration checks. Only CLI statuses and calls are simulated."""

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class CaptureBatchTests(unittest.TestCase):
    def test_stop_on_provider_failure_and_resume_only_missing_receipts(self):
        script = r"""
$ErrorActionPreference = 'Stop'
$env:FYERS_APP_ID = 'fixture'
$env:FYERS_ACCESS_TOKEN = 'fixture'
$receipts = @{}
$requests = [Collections.Generic.List[string]]::new()
$denied = '2026-03-11 BANKNIFTY'
function Invoke-TestCli {
    $global:LASTEXITCODE = 0
    if ($args[0..2] -join ' ' -ne '-B -m trading') { throw 'Unexpected CLI invocation' }
    switch ($args[3]) {
        'fetch-history' {
            $key = "$($args[5]) $($args[4])"
            $requests.Add($key)
            if ($key -eq $denied) { $global:LASTEXITCODE = 2; return }
            $receipts[$key] = $true
        }
        'verify-session' {
            $day = $args[4]
            $sessions = foreach ($name in 'NIFTY','BANKNIFTY') {
                $present = $receipts.ContainsKey("$day $name")
                @{
                    symbol = @{NIFTY='NSE:NIFTY50-INDEX'; BANKNIFTY='NSE:NIFTYBANK-INDEX'}[$name]
                    quality = if ($present) { 'observed' } else { 'no capture' }
                    calendar = @{kind='regular'}
                    minute_check = @{status=if ($present) { 'complete' } else { 'unverified' }}
                }
            }
            $complete = ($sessions.quality -notcontains 'no capture')
            if (-not $complete) { $global:LASTEXITCODE = 1 }
            @{sessions=$sessions; both_indices_complete=$complete; archive_issues=@()} | ConvertTo-Json -Depth 5
        }
        default { throw 'Unknown CLI command' }
    }
}
Set-Alias -Name '.\.venv\Scripts\python.exe' -Value Invoke-TestCli
$days = @('2026-03-11','2026-03-12')
try {
    & .\scripts\Capture-IndexSessions.ps1 -Days $days
    throw 'Continued after a provider failure'
} catch {
    if ($_.Exception.Message -ne 'Capture stopped on 2026-03-11 for BANKNIFTY.') { throw }
}
if (($requests -join ',') -ne '2026-03-11 NIFTY,2026-03-11 BANKNIFTY') { throw 'Unexpected first requests' }
$denied = ''
$requests.Clear()
& .\scripts\Capture-IndexSessions.ps1 -Days $days
if (($requests -join ',') -ne '2026-03-11 BANKNIFTY,2026-03-12 NIFTY,2026-03-12 BANKNIFTY') {
    throw 'Retry did not resume from the missing receipt'
}
$requests.Clear()
& .\scripts\Capture-IndexSessions.ps1 -Days $days
if ($requests.Count) { throw 'Repeated a completed capture' }
"""
        with tempfile.TemporaryDirectory() as tmp:
            scripts = Path(tmp) / "scripts"
            scripts.mkdir()
            shutil.copyfile(ROOT / "scripts/Capture-IndexSessions.ps1", scripts / "Capture-IndexSessions.ps1")
            shutil.copyfile(ROOT / "scripts/Import-DotEnv.ps1", scripts / "Import-DotEnv.ps1")
            result = subprocess.run(["pwsh", "-NoProfile", "-NonInteractive", "-Command", script],
                                    cwd=tmp, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
