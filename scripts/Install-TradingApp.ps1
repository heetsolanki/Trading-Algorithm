#requires -Version 5.1
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
. "$PSScriptRoot\Import-DotEnv.ps1"
Import-ProjectDotEnv
Push-Location -LiteralPath $root
try {
    if (-not (Test-Path '.venv\Scripts\python.exe')) {
        Write-Host 'Creating Python virtual environment (.venv)...'
        python -m venv .venv
    }
    $env:AIOHTTP_NO_EXTENSIONS = '1'
    Write-Host 'Installing locked dependencies...'
    .\.venv\Scripts\python.exe -m pip install -r requirements.lock

    $pgCtl = '.\var\postgresql-18.7\pgsql\bin\pg_ctl.exe'
    $initDb = '.\var\postgresql-18.7\pgsql\bin\initdb.exe'
    if ((Test-Path $initDb) -and -not (Test-Path 'var\catalog-pgdata\PG_VERSION')) {
        Write-Host 'Initializing local PostgreSQL cluster...'
        & $initDb -D var\catalog-pgdata -A sspi -E UTF8 | Out-Null
    }
    if (Test-Path $pgCtl) {
        & $pgCtl -D var\catalog-pgdata status | Out-Null
        if ($LASTEXITCODE -eq 3) {
            & $pgCtl -D var\catalog-pgdata -l var\catalog-pgdata\server.log -w start
        }
        if (-not $env:PGPORT) { $env:PGPORT = '55439' }
        if (-not $env:PGUSER) { $env:PGUSER = $env:USERNAME }
        if (-not $env:PGDATABASE) { $env:PGDATABASE = 'trading_catalog' }
        .\.venv\Scripts\python.exe -m trading portfolio-risk-status --initialize | Out-Null
    }

    Write-Host 'Running diagnostic check (python -m trading doctor)...'
    .\.venv\Scripts\python.exe -m trading doctor
    Write-Host 'Installation and verification complete.'
} finally {
    Pop-Location
}
