# Trading-Algorithm
Data-driven automated trading system

This Windows project is in Stage 1 development. It archives the public FYERS option contract master and can request one prior Indian civil date of FYERS one-minute **underlying index** candles for NIFTY or BANKNIFTY. The workstation reports `NO TRADE`. Options research, strategy qualification and paper execution are pending.

## Run locally

From the repository root, use the working 64-bit CPython 3.15 interpreter. An isolated environment can be set up in PowerShell with the following commands.

```powershell
python -m venv .venv
$env:AIOHTTP_NO_EXTENSIONS = '1'
.\.venv\Scripts\python.exe -m pip install -r requirements.lock
.\.venv\Scripts\python.exe -m trading status
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

The status command audits the archive offline. From the repository root, run the sign-in helper in a private Windows PowerShell 5.1 or PowerShell 7 window. Enter the App ID, App Secret and exact registered Redirect URL of your existing FYERS Non-Trading App at the masked prompts. The helper also accepts those inputs from process variables `FYERS_APP_ID`, `FYERS_APP_SECRET` and `FYERS_REDIRECT_URL`. [FYERS individual-app login flow](https://fyers.in/api-docs/v3/api/authentication/individual-app/authentication-flow)

```powershell
.\scripts\Connect-Fyers.ps1
```

Complete authorization in the browser, then copy the full redirected address into the helper's hidden prompt. The helper checks the callback destination and one-time state, exchanges the code for a token and verifies it with a read-only profile request. Clear the copied address from your clipboard after pasting. A successful run sets `FYERS_APP_ID` and `FYERS_ACCESS_TOKEN` in that PowerShell process. Run the following commands in the same window while the token is valid. A fresh shell needs a new sign-in or an inherited environment. [Token exchange](https://fyers.in/api-docs/v3/api/authentication/individual-app/validate-auth-code/) · [Profile check](https://fyers.in/api-docs/v3/api/account/profile)

```powershell
.\.venv\Scripts\python.exe -m trading fetch-history NIFTY 2026-03-09
.\.venv\Scripts\python.exe -m trading fetch-history BANKNIFTY 2026-03-09
.\.venv\Scripts\python.exe -m trading verify-session 2026-03-09
.\.venv\Scripts\python.exe -m trading status
```

## Read the result

The first verified session is 9 March 2026. Both NIFTY and BANKNIFTY have all 375 scheduled one-minute candles in the local archive. To reproduce the check without contacting FYERS, run `.\.venv\Scripts\python.exe -m trading verify-session 2026-03-09` from the repository root as the Windows user who captured the data. The expected result is `both_indices_complete: true` and an empty `archive_issues` list.

`fetch-history` uses the official FYERS v3 Python SDK’s synchronous `FyersModel.history(data=...)` method. The SDK sends one GET to `https://api-t1.fyers.in/data/history`. The collector preserves the original response body for validation and hashing. The install setting above builds the SDK’s pinned aiohttp dependency in pure Python on Windows CPython 3.15. [FYERS historical data](https://fyers.in/api-docs/v3/api/market-data/historical-data)

If `fetch-history` returns HTTP 403, use the numeric FYERS application code in the updated error line. With code `-403`, check **Market Data / Historical Data** for the existing Non-Trading App in the FYERS API dashboard. After updating permissions, run `.\scripts\Connect-Fyers.ps1` and retry from that shell. Token error codes `-8`, `-15`, `-16` and `-17` indicate that a new sign-in is appropriate. A 403 without a recognized provider code leaves the specific cause undetermined. Share only the CLI diagnostic when troubleshooting. [FYERS History API permissions](https://fyers.in/api-docs/v3/api/market-data/historical-data) · [FYERS troubleshooting](https://fyers.in/api-docs/v3/getting-started/guides/troubleshooting-guide/)

For a repeated 403 without a provider code, contact FYERS with the UTC time, endpoint and diagnostic from the failed request. The collector includes the response format and a validated Cloudflare Ray ID when available. The Ray ID helps support locate the request in its logs. Credentials, response text and cookies are excluded. [FYERS support](https://fyers.in/contact-us) · [Cloudflare Ray ID](https://developers.cloudflare.com/fundamentals/reference/http-headers/)

- The default archive is `var/history`, excluded from Git. To use another location, put `--archive PATH` before the command. Use the same archive for both fetch and status.
- Each completed capture has a SHA-256 ID. Its directory contains the request metadata, original HTTP 200 response body, quality manifest and, when rows pass structural validation, Parquet data. Receipts identify UTC ingestion time, source symbol, date, resolution and raw hash. Parquet times mark the start of each candle. A research replay must wait for candle completion before exposing its final values.
- `observed` means the returned rows passed structural checks. `verify-session` audits both indices for the requested date. It re-decodes each raw response, compares its values with Parquet, then checks every expected minute start. `minute_check` lists missing and unexpected half-open ranges in UTC epoch seconds, including opening and closing gaps. A clean two-index result requires exact minute coverage for both and zero archive integrity issues. It does not authorize trading.
- The bundled calendar is a reviewed transcription for the **cash normal-market session** on five dates. It covers 1 February 2026 (Sunday budget session), 3 March (Holi closure), and 5, 6 and 9 March (regular hours). Dates outside that set return an unknown calendar. Each audit identifies its calendar version and source URLs. Extend the dated CSV and review the circulars before updating the digest in `trading/calendar.py`. [Budget circular](https://nsearchives.nseindia.com/content/circulars/CMTR72349.pdf) · [Holiday circular](https://nsearchives.nseindia.com/content/circulars/CMTR71775.pdf) · [March schedule](https://nsearchives.nseindia.com/content/circulars/MSD73126.pdf) · [Normal-market hours](https://betanseapi.nseindia.com/static/market-data/market-timings)
- `rejected` captures retain the raw body for inspection. `empty` records zero rows. `conflict` identifies incompatible captures for a symbol and date. `review required` identifies a rejected capture in that group. Coverage withholds row totals for unresolved groups.
- `verify-session` returns 0 only for complete two-index coverage on a scheduled trading day. It returns 1 for missing captures, holidays, unreviewed dates, mismatches and integrity issues. `status` can return 0 for an empty archive or a consistent holiday capture. Code 2 indicates a command, configuration, access or I/O error. On an interrupted write, keep the `.pending-*` directory. Status flags it for inspection. After an HTTP 429, stop requests until the applicable provider limit resets.

## Verify the public contract inventory

Use `python -m trading fetch-contracts` to retrieve one public NSE equity derivatives master from FYERS. It needs no credentials. The command saves the original CSV and receipt in `var/contracts` and prints a capture ID, CE/PE counts, expiry dates, provider update dates and observed lot sizes for the two approved underlyings. It rejects duplicate target contracts and unsupported file layouts. The December capture can be reproduced from this workspace offline with the command below. [FYERS symbol-master reference](https://fyers.in/api-docs/v3/api/market-information/symbol-master/symbol-master-file/)

```powershell
python -m trading verify-contracts 1fad2b918ce0ff0579fb1e0792387c03e3027ebd4fe520103dd68521af393c99
```

The snapshot describes contracts listed in that particular file. Historical research requires evidence of which contracts existed on the historical date. The full CSV stays in the local ignored archive. On a fresh checkout, fetch a new snapshot and use the capture ID it returns.

See [development status and next task](DEVELOPMENT_STATUS.md) and the [full project requirements](PROJECT_REQUIREMENTS.md).
