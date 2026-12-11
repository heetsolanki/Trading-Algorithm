#requires -Version 5.1
[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [ValidateSet('backup', 'rollback')]
    [string] $Action,
    [string] $Tag = 'pre-update'
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Push-Location -LiteralPath $root
try {
    if ($Action -eq 'backup') {
        $stamp = Get-Date -Format 'yyyyMMdd_HHmmss'
        $dest = "var\backups\snapshot_${Tag}_${stamp}"
        .\.venv\Scripts\python.exe -m trading backup-system $dest
        git tag -f "rollback-$Tag"
        Write-Host "Snapshot and git rollback tag 'rollback-$Tag' created."
    } elseif ($Action -eq 'rollback') {
        Write-Host "Restoring code to tag 'rollback-$Tag' (preserving var\ market archives)..."
        git checkout "rollback-$Tag" -- trading scripts tests requirements.lock
        .\.venv\Scripts\python.exe -m unittest discover -s tests -q
        Write-Host 'Rollback verification passed.'
    }
} finally {
    Pop-Location
}
