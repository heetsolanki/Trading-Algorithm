#requires -Version 5.1
# Load project-root .env into Process environment variables with project precedence for FYERS credentials.
function Import-ProjectDotEnv {
    param([string] $Path = (Join-Path (Split-Path -Parent $PSScriptRoot) '.env'))
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        return
    }
    foreach ($rawLine in [IO.File]::ReadAllLines($Path, [Text.Encoding]::UTF8)) {
        $line = $rawLine.Trim()
        if (-not $line -or $line.StartsWith('#')) { continue }
        if ($line.StartsWith('export ')) { $line = $line.Substring(7).TrimStart() }
        $idx = $line.IndexOf('=')
        if ($idx -le 0) { continue }
        $key = $line.Substring(0, $idx).Trim()
        if ($key -notmatch '^[A-Za-z_][A-Za-z0-9_]*$') { continue }
        $val = $line.Substring($idx + 1).Trim()
        if ($val.Length -ge 2 -and (
            ($val.StartsWith('"') -and $val.EndsWith('"')) -or
            ($val.StartsWith("'") -and $val.EndsWith("'"))
        )) {
            $val = $val.Substring(1, $val.Length - 2)
        }
        if ($key -in @('FYERS_APP_ID','FYERS_ACCESS_TOKEN')) {
            [Environment]::SetEnvironmentVariable($key, $val, 'Process')
            continue
        }
        if ([string]::IsNullOrEmpty($val)) { continue }
        $existing = [Environment]::GetEnvironmentVariable($key, 'Process')
        if ([string]::IsNullOrEmpty($existing)) {
            [Environment]::SetEnvironmentVariable($key, $val, 'Process')
        }
    }
}
