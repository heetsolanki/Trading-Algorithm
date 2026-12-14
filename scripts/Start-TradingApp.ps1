#requires -Version 5.1
[CmdletBinding()]
param(
    [int] $Port = 8765,
    [switch] $NoBrowser
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
. "$PSScriptRoot\Import-DotEnv.ps1"
Import-ProjectDotEnv
Push-Location -LiteralPath $root
try {
    $pgCtl = '.\var\postgresql-18.7\pgsql\bin\pg_ctl.exe'
    if (Test-Path $pgCtl) {
        & $pgCtl -D var\catalog-pgdata status | Out-Null
        if ($LASTEXITCODE -eq 3) {
            Write-Host 'Starting local PostgreSQL server...'
            & $pgCtl -D var\catalog-pgdata -l var\catalog-pgdata\server.log -w start
        }
    }
    if (-not $env:PGPORT) { $env:PGPORT = '55439' }
    if (-not $env:PGUSER) { $env:PGUSER = $env:USERNAME }
    if (-not $env:PGDATABASE) { $env:PGDATABASE = 'trading_catalog' }

    Write-Host 'Running pre-launch diagnostics...'
    .\.venv\Scripts\python.exe -m trading doctor
    if ($LASTEXITCODE -ne 0) {
        throw 'Pre-launch diagnostics failed. Resolve issues before launching.'
    }

    $argsList = @('-m', 'trading', 'dashboard', '--host', '127.0.0.1', '--port', "$Port")
    if ($NoBrowser) { $argsList += '--no-browser' }
    Write-Host "Launching autonomous shadow session and local dashboard on http://127.0.0.1:$Port ..."
    & '.\.venv\Scripts\python.exe' @argsList
    if ($LASTEXITCODE -ne 0) { throw "Trading application stopped with exit code $LASTEXITCODE." }
} finally {
    Pop-Location
}
