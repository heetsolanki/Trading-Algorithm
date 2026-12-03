"""Offline checks on the PowerShell sign-in helper. No broker requests."""

from pathlib import Path
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]


class AuthTests(unittest.TestCase):
    def check_script(self, body):
        result = subprocess.run(
            ["pwsh", "-NoProfile", "-NonInteractive", "-Command",
             "$ErrorActionPreference='Stop'\n. ./scripts/Connect-Fyers.ps1\n" + body],
            cwd=ROOT, capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")
        self.assertEqual(result.stderr, b"")

    def test_authorization_url_roundtrip(self):
        self.check_script("""
            $registered = 'https://example.invalid/cb?app=sample'
            $login = [uri](Get-LoginUri 'sample-id' $registered 'opaque-state')
            $q = [Web.HttpUtility]::ParseQueryString($login.Query)
            if ($login.GetLeftPart([UriPartial]::Path) -cne 'https://api-t1.fyers.in/api/v3/generate-authcode' -or
                $q['redirect_uri'] -cne $registered -or $q['response_type'] -cne 'code' -or
                $q['state'] -cne 'opaque-state' -or $q['client_id'] -cne 'sample-id') { exit 1 }
            $code = Get-CallbackCode $registered ($registered + '&s=ok&auth_code=example&state=opaque-state') 'opaque-state'
            if ($code -cne 'example') { exit 1 }
        """)

    def test_invalid_callback_is_rejected(self):
        self.check_script("""
            $registered = 'https://example.invalid/cb?app=sample'
            foreach ($url in @(
                'https://other.invalid/cb?app=sample&state=s&auth_code=x',
                'https://example.invalid/other?app=sample&state=s&auth_code=x',
                'https://example.invalid/cb?app=wrong&state=s&auth_code=x',
                'https://example.invalid/cb?app=sample&state=S&auth_code=x',
                'https://example.invalid/cb?app=sample&state=s&state=s&auth_code=x',
                'https://example.invalid/cb?app=sample&state=s&auth_code=x&auth_code=y',
                'https://example.invalid/cb?app=sample&state=s&s=error&auth_code=x',
                'https://example.invalid/cb?app=sample&state=s'
            )) {
                try { $null = Get-CallbackCode $registered $url 's' } catch { continue }
                exit 1
            }
            exit 0
        """)

    def test_profile_request_preserves_fyers_wire_format(self):
        self.check_script("""
            $request = New-ProfileRequest 'sample-id' 'example'
            if ($request.Method.Method -ne 'GET' -or
                $request.RequestUri.AbsoluteUri -ne 'https://api-t1.fyers.in/api/v3/profile' -or
                $request.Headers.NonValidated['Authorization'].ToString() -cne 'sample-id:example') { exit 1 }
            $request.Dispose()
            try { $null = New-ProfileRequest 'sample-id' "example`r`n" } catch { exit 0 }
            exit 1
        """)
