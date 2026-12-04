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

## Verify historical data for one expired option

In the signed-in PowerShell window, run the probe once. It uses the official SDK's `fno_historical_data` method to request one-minute candles, open interest, implied volatility and Greeks for `NSE:NIFTY25MAR23000CE` on 26 March 2025. FYERS documents this contract and date. Each invocation consumes at most one intraday request. [FYERS expired F&O data](https://fyers.in/api-docs/v3/api/market-data/expired-fo-data/get-expired-fo-data/)

```powershell
.\.venv\Scripts\python.exe -m trading probe-expired-option
```

The receipt reports returned columns, null counts, first and last candle starts in UTC epoch seconds, and missing or unexpected minutes against the 09:15–15:30 IST equity derivatives session. The dated check uses the 2025 F&O holiday list and normal hours. [NSE F&O 2025 trading holidays](https://nsearchives.nseindia.com/content/circulars/FAOP65588.pdf) · [NSE equity derivatives hours](https://betanseapi.nseindia.com/static/market-data/market-timings)

Each HTTP 200 response and its manifest go into a new capture directory under `var/expired-options`. To repeat the checks offline, substitute the receipt's `capture_id` below. Exit 0 means the sample contains all scheduled minutes and at least one observed value in every requested field. Inspect `null_counts` for individual missing observations. Exit 1 means the archived response has missing coverage, empty data, a provider error or a rejected schema. Exit 2 indicates an access, transport, configuration or integrity failure. Historical bid/ask quotes, market depth, executable spreads and trading eligibility remain open.

```powershell
.\.venv\Scripts\python.exe -m trading verify-expired-option b03a2ad352eaadedd0844b56a8426b60c283cead3d34846a1e7537d5cce74bb7
```

The ID above replays the first verified option capture. It contains 375 candles for the selected day, with every requested field present on every row. FYERS reported `greeks_at=candle_close`. Replay may first expose those Greeks at the end of each minute.

To reproduce its versioned Parquet projection, run the following offline command as the capture owner. It publishes under `var/expired-options/projections/v1/<capture_id>/`. Each invocation rechecks the original capture, file checksum, column types, provenance and every row. `start_utc` labels the minute and `available_at_utc` marks its close, the earliest modeled availability for replay. Actual provider delivery latency is unknown.

```powershell
.\.venv\Scripts\python.exe -m trading project-expired-option b03a2ad352eaadedd0844b56a8426b60c283cead3d34846a1e7537d5cce74bb7
```

## Verify the public contract inventory

Use `python -m trading fetch-contracts` to retrieve one public NSE equity derivatives master from FYERS. It needs no credentials. The command saves the original CSV and receipt in `var/contracts` and prints a capture ID, CE/PE counts, expiry dates, provider update dates and observed lot sizes for the two approved underlyings. It rejects duplicate target contracts and unsupported file layouts. The December capture can be reproduced from this workspace offline with the command below. [FYERS symbol-master reference](https://fyers.in/api-docs/v3/api/market-information/symbol-master/symbol-master-file/)

```powershell
python -m trading verify-contracts 1fad2b918ce0ff0579fb1e0792387c03e3027ebd4fe520103dd68521af393c99
```

The snapshot describes contracts listed in that particular file. Historical research requires evidence of which contracts existed on the historical date. The full CSV stays in the local ignored archive. On a fresh checkout, fetch a new snapshot and use the capture ID it returns.

## Reproduce the 9 March 2026 option listings

The following commands run offline in the Windows account that owns the captures. The first checks both dated NSE files, the second publishes or verifies all 3,166 session records in Parquet, and the third reproduces the two sampled FYERS contract matches.

```powershell
.\.venv\Scripts\python.exe -m trading verify-nse-listings
.\.venv\Scripts\python.exe -m trading project-nse-listings
.\.venv\Scripts\python.exe -m trading verify-listed-options 4defbc35c59fb4b1eb23c6a709744b57162db0856119bd8b22af12a266464def
```

The raw files live under `var/listings/2026-03-09`. To reproduce the exchange check on a new checkout, download the two compressed files to that directory under their original names. The verifier checks both SHA-256 hashes. The Parquet records the exchange symbol, instrument ID, expiry, strike, option side, lot size and daily transaction count. Membership and transaction counts are **end-of-day evidence**. Same-day replay must avoid using them for intraday contract selection. [NSE dated contract master](https://nsearchives.nseindia.com/content/fo/NSE_FO_contract_09032026.csv.gz) · [NSE final F&O bhavcopy](https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_20260309_F_0000.csv.zip)

For a fresh FYERS receipt, run `capture-listed-options` once in a signed-in shell. It uses up to four read-only SDK calls to check the expiry and exact contract symbol of one traded call per index. Each response has its own file, hash and request parameters. Interrupted captures remain in `.pending-*` for inspection. The expiry-wide FYERS counts include some contracts absent from the NSE session report. [FYERS expiry dates](https://fyers.in/api-docs/v3/api/market-data/expired-fo-data/get-expiry-dates/) · [FYERS expired contracts](https://fyers.in/api-docs/v3/api/market-data/expired-fo-data/get-expired-contracts/)

See [development status and next task](DEVELOPMENT_STATUS.md) and the [full project requirements](PROJECT_REQUIREMENTS.md).

## Align the March 9 option and index candles

Run the first command in the signed-in PowerShell window. It verifies the archived discovery receipt and both index histories before requesting the two selected calls. A completed option response is reused on subsequent invocations. The second command works offline as the Windows capture owner.

```powershell
.\.venv\Scripts\python.exe -m trading capture-option-session
.\.venv\Scripts\python.exe -m trading verify-option-session
```

The report gives the two source capture IDs, nullable field counts, matched minutes and any one-sided UTC minute ranges. A partial or invalid response is retained for review. Complete pairs get separate option and paired Parquet files under `var/expired-options/listed/<listing-capture-id>/`. Each paired row contains the option and index values for the same minute, labeled by UTC start and earliest modeled candle-close availability. Readback checks the values, types and provenance against the original captures. The contracts were selected retrospectively using end-of-day evidence.

Exit 0 requires both pairs to pass. Exit 1 means evidence is missing or incomplete, and exit 2 indicates an access, configuration or integrity failure. If a process dies during capture, inspect the corresponding `.capturing-*` marker and any pending receipt before retrying. The derivatives minute grid is specific to this March session. [NSE dated schedule](https://nsearchives.nseindia.com/content/circulars/MSD73126.pdf) · [NSE F&O holiday calendar](https://nsearchives.nseindia.com/content/circulars/FAOP71777.pdf)

Both archived calls have 375 matched minutes. To check provider agreement independently, run `.\.venv\Scripts\python.exe -m trading verify-option-day` offline. It compares the FYERS open, high, low, last traded price, summed minute volume and final minute open interest with the dated NSE bhavcopy. It multiplies the exchange's traded contracts by the dated lot size and reports the official closing price separately. For this session the command exits 1. All four price checks pass for both calls, while traded quantity and open interest differ. The original values are preserved. Volume- and open-interest-dependent backtests remain on hold. [FYERS candle field definitions](https://fyers.in/api-docs/v3/api/market-data/expired-fo-data/get-expired-fo-data/) · [NSE final F&O report](https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_20260309_F_0000.csv.zip)

The FYERS daily candles for both contracts have also been captured. The following command reproduces the three-source comparison locally.

```powershell
.\.venv\Scripts\python.exe -m trading verify-daily-options
```

For 9 March, expect `both_daily_observed=true`, `comparable_fields_agree=false` and exit 1. Daily FYERS volume and OI match NSE final values. The minute sums and final minute OI differ. The daily candle close matches the NSE official close, while the final minute close matches the NSE last trade. These comparisons use separate fields. Daily values are end-of-day evidence and must never be used to fill historical minutes. On a checkout with the prerequisite archives and missing daily files, `capture-daily-options` uses the signed-in session to obtain one `1D` candle with OI for each contract. Its original bytes, parameters and hashes are retained under `var/expired-options/daily`.

To locate the affected minutes, run `.\.venv\Scripts\python.exe -m trading inspect-option-minutes` offline as the archive owner. It lists the original FYERS volume, IST candle start and remainder after division by the dated market lot. It also compares opening OI with the previous session's final OI and measures the intervals between observed OI changes. These times label historical candles; publication and receipt times are unknown. Exit 1 records the unresolved March 9 differences.

The additional input on a fresh checkout is `BhavCopy_NSE_FO_0_0_0_20260306_F_0000.csv.zip` in `var/listings/2026-03-09`. The command checks its SHA-256, contract identity, lot size and the March 9 change in OI before using the prior-session values. [NSE 6 March F&O report](https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_20260306_F_0000.csv.zip)

## Replay verified index prices offline

From the Windows account that owns the index archive, supply the session date and an inclusive cutoff with an explicit UTC offset. DuckDB returns chronological index OHLC events with exact decimal prices. This example returns the first completed five-minute candle for each index.

```powershell
.\.venv\Scripts\python.exe -m trading replay-index-prices 2026-03-09 --as-of 2026-03-09T09:20:00+05:30 --bar-minutes 5
```

The default timeframe is one minute. The 3-, 5-, 15- and 30-minute bars are derived from complete, consecutive one-minute candles starting at the session open. Each bar becomes visible at its modeled close. A short interval at the end of a session is omitted for a timeframe it cannot complete. Actual historical delivery latency is unknown.

The command audits both index captures against the session calendar, original response and Parquet. Output identifies the selected capture IDs, file hashes and calendar version. Full-session checks determine sample eligibility retrospectively. The events contain only timestamps, index identity and OHLC. FYERS has been contacted about option volume and OI; this replay uses neither field. The workstation stays in `NO TRADE`.
