#requires -Version 5.1
[CmdletBinding()]
param([guid] $RunId = [guid]::Empty)

if ($PSVersionTable.PSEdition -eq 'Desktop') {
    Add-Type -AssemblyName System.Net.Http,System.Web -ErrorAction Stop
}

function Get-LocalInput([string] $Name, [string] $Prompt) {
    $value = [Environment]::GetEnvironmentVariable($Name, 'Process')
    if ([string]::IsNullOrWhiteSpace($value)) {
        $inputSecret = Read-Host $Prompt -AsSecureString
        try {
            $value = [Net.NetworkCredential]::new('', $inputSecret).Password
        } finally {
            $inputSecret.Dispose()
        }
    }
    return $value
}

function Get-Redirect([string] $Text) {
    $uri = $null
    if (-not [uri]::TryCreate($Text, [UriKind]::Absolute, [ref]$uri) -or
        $uri.UserInfo -or $uri.Fragment -or
        ($uri.Scheme -ne 'https' -and -not ($uri.Scheme -eq 'http' -and $uri.IsLoopback))) {
        throw 'Invalid redirect URL.'
    }
    return $uri
}

function Get-LoginUri([string] $AppId, [string] $RedirectText, [string] $State) {
    $redirect = Get-Redirect $RedirectText
    $registered = [Web.HttpUtility]::ParseQueryString($redirect.Query)
    foreach ($key in 'state','auth_code','s','code','error') {
        if ($registered.AllKeys -contains $key) { throw 'Reserved parameter in redirect URL.' }
    }
    $query = [Web.HttpUtility]::ParseQueryString('')
    $query['client_id'] = $AppId
    $query['redirect_uri'] = $RedirectText
    $query['response_type'] = 'code'
    $query['state'] = $State
    return 'https://api-t1.fyers.in/api/v3/generate-authcode?' + $query.ToString()
}

function Get-CallbackCode([uri] $Registered, [string] $CallbackText, [string] $State) {
    $callback = Get-Redirect $CallbackText
    if ($callback.GetLeftPart([UriPartial]::Path) -cne $Registered.GetLeftPart([UriPartial]::Path)) {
        throw 'Callback destination mismatch.'
    }
    $query = [Web.HttpUtility]::ParseQueryString($callback.Query)
    $fixed = [Web.HttpUtility]::ParseQueryString($Registered.Query)
    foreach ($key in $fixed.AllKeys) {
        if (-not $key -or $fixed.GetValues($key).Length -ne 1 -or
            $query.GetValues($key).Length -ne 1 -or $fixed[$key] -cne $query[$key]) {
            throw 'Callback parameter mismatch.'
        }
    }
    if ($query.GetValues('state').Length -ne 1 -or $query['state'] -cne $State -or
        $query.GetValues('auth_code').Length -ne 1 -or $query['auth_code'] -notmatch '^[!-~]+$' -or
        ($query.AllKeys -contains 's' -and $query['s'] -cne 'ok') -or
        $query.AllKeys -contains 'error') {
        throw 'Invalid authorization callback.'
    }
    return $query['auth_code']
}

function New-ProfileRequest([string] $AppId, [string] $Token) {
    if ($AppId -cnotmatch '\A[A-Za-z0-9_-]+\z' -or $Token -cnotmatch '\A[!-~]+\z') {
        throw 'Invalid authorization header characters.'
    }
    $request = [Net.Http.HttpRequestMessage]::new('GET','https://api-t1.fyers.in/api/v3/profile')
    if (-not $request.Headers.TryAddWithoutValidation('Authorization', "${AppId}:$Token")) {
        throw 'Unable to construct FYERS authorization header.'
    }
    return $request
}

function Invoke-FyersJson([Net.Http.HttpClient] $Client, [Net.Http.HttpRequestMessage] $Request) {
    try {
        $response = $Client.SendAsync($Request).GetAwaiter().GetResult()
        if ($response.StatusCode -ne 200) {
            throw "HTTP $([int]$response.StatusCode)"
        }
        $body = $response.Content.ReadAsStringAsync().GetAwaiter().GetResult() | ConvertFrom-Json
        if ($body.s -cne 'ok' -or $body.code -ne 200) { throw 'Provider rejected request.' }
        return $body
    } finally {
        if ($response) { $response.Dispose() }
        $Request.Dispose()
    }
}

function Connect-Fyers {
    $ErrorActionPreference = 'Stop'
    . "$PSScriptRoot\Import-DotEnv.ps1"
    Import-ProjectDotEnv
    $step = 'local inputs'
    $statusPath = $null
    try {
        if ($RunId -ne [guid]::Empty) {
            $dir = [IO.Directory]::CreateDirectory((Join-Path $PSScriptRoot '../var/auth'))
            $statusPath = Join-Path $dir.FullName "$RunId.status"
            [IO.File]::WriteAllText($statusPath, 'waiting for local app settings')
        }
        $appId = Get-LocalInput 'FYERS_APP_ID' 'Existing FYERS Non-Trading App ID'
        $appSecret = Get-LocalInput 'FYERS_APP_SECRET' 'Existing FYERS App Secret (hidden)'
        $redirectText = Get-LocalInput 'FYERS_REDIRECT_URL' 'Exact registered Redirect URL'
        if ($appId -notmatch '^[A-Za-z0-9_-]+$' -or [string]::IsNullOrWhiteSpace($appSecret)) {
            throw 'Missing or invalid app settings.'
        }
        $sha = [Security.Cryptography.SHA256]::Create()
        try {
            $hash = $sha.ComputeHash([Text.Encoding]::UTF8.GetBytes("${appId}:$appSecret"))
        } finally {
            $sha.Dispose()
        }
        $appSecret = $null
        $random = [Security.Cryptography.RandomNumberGenerator]::Create()
        try {
            $nonce = [byte[]]::new(32)
            $random.GetBytes($nonce)
            $state = [BitConverter]::ToString($nonce).Replace('-', '')
        } finally {
            $random.Dispose()
        }
        $url = Get-LoginUri $appId $redirectText $state
        $step = 'browser authorization'
        Start-Process -FilePath $url
        if ($statusPath) { [IO.File]::WriteAllText($statusPath, 'waiting for FYERS browser authorization') }
        Write-Host 'After FYERS redirects, copy the complete address from your browser into the hidden prompt here.'
        $hidden = Read-Host 'Full redirected URL (hidden)' -AsSecureString
        try {
            $code = Get-CallbackCode ([uri]$redirectText) ([Net.NetworkCredential]::new('', $hidden).Password) $state
        } finally {
            $hidden.Dispose()
        }
        $step = 'token exchange'
        $handler = [Net.Http.HttpClientHandler]::new()
        $handler.AllowAutoRedirect = $false
        $client = [Net.Http.HttpClient]::new($handler)
        $client.Timeout = [TimeSpan]::FromSeconds(20)
        $client.MaxResponseContentBufferSize = 65536
        $exchange = [Net.Http.HttpRequestMessage]::new('POST','https://api-t1.fyers.in/api/v3/validate-authcode')
        $body = @{grant_type='authorization_code'; appIdHash=[BitConverter]::ToString($hash).Replace('-', '').ToLowerInvariant(); code=$code}
        $exchange.Content = [Net.Http.StringContent]::new(($body | ConvertTo-Json -Compress), [Text.Encoding]::UTF8, 'application/json')
        $token = (Invoke-FyersJson $client $exchange).access_token
        if ($token -isnot [string] -or $token -notmatch '^[!-~]+$') { throw 'Invalid token response.' }
        $step = 'profile verification'
        $profile = New-ProfileRequest $appId $token
        $result = Invoke-FyersJson $client $profile
        if ([string]::IsNullOrWhiteSpace($result.data.fy_id)) { throw 'Missing profile confirmation.' }
        $env:FYERS_APP_ID = $appId
        $env:FYERS_ACCESS_TOKEN = $token
        $step = 'saving verified credentials'
        Push-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)
        try {
            # Importing trading loads the previous .env. Copy the verified pair first.
            & '.\.venv\Scripts\python.exe' -B -c "import os; pair = os.environ['FYERS_APP_ID'], os.environ['FYERS_ACCESS_TOKEN']; from trading.config import save_verified_pair, DEFAULT_ENV_PATH; save_verified_pair(DEFAULT_ENV_PATH, *pair)" 2>$null
            if ($LASTEXITCODE -ne 0) { throw 'Credential update failed.' }
        } finally {
            Pop-Location
        }
        if ($statusPath) { [IO.File]::WriteAllText($statusPath, 'verified') }
        Write-Host 'FYERS profile verification succeeded. The verified pair was saved to the private project .env.'
    } catch {
        $failure = "FYERS sign-in stopped during $step."
        if ($statusPath) { [IO.File]::WriteAllText($statusPath, $failure) }
        Write-Host $failure
        throw 'FYERS authentication did not complete.'
    } finally {
        if ($client) { $client.Dispose() }
    }
}

if ($MyInvocation.InvocationName -ne '.') { Connect-Fyers }
