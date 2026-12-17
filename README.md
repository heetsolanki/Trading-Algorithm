# Trading-Algorithm

## Experimental MegaBull paper execution

Start the application from the repository root with `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Start-TradingApp.ps1`. Select **Controls → Set Paper Mode** for the session. The shared account considers eight registered strategies. Each entry records experimental or qualified authorization. Strategy Lab and Research Analytics distinguish independent simulations from fills on the shared account. [Research protocol and verification](docs/EXPERIMENTAL_PAPER.md)

This Windows application archives FYERS observations and replays verified NIFTY and BANKNIFTY sessions. Real-money trading remains disabled. Experimental paper results cannot establish Stage B eligibility.

The approved per-trade cap is ₹1,500 including friction. Daily loss is capped at ₹3,000, aggregate planned risk at ₹1,500 and operating drawdown at ₹7,500. Paper requires verified registration, a matching risk policy and fresh operational checks. Stage A is required for formal forward validation. The default remains Shadow. Use Telegram `/research` or `python -m trading research-status` with the dashboard running for read-only progress. See [risk verification](docs/FINAL_RISK_2026-12-16.md) and [operations](docs/OPERATIONS_GUIDE.md).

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

Complete authorization in the browser, then copy the full redirected address into the helper's hidden prompt. The helper checks the callback destination and one-time state, exchanges the code for a token and verifies it with a read-only profile request. Clear the copied address from your clipboard after pasting. Successful sign-in updates the process and the private project .env. Restart sign-in when FYERS rejects the token. [Token exchange](https://fyers.in/api-docs/v3/api/authentication/individual-app/validate-auth-code/) · [Profile check](https://fyers.in/api-docs/v3/api/account/profile)

```powershell
.\.venv\Scripts\python.exe -m trading fetch-history NIFTY 2026-03-09
.\.venv\Scripts\python.exe -m trading fetch-history BANKNIFTY 2026-03-09
.\.venv\Scripts\python.exe -m trading verify-session 2026-03-09
.\.venv\Scripts\python.exe -m trading status
```

## Read the result

The verified index sessions are 5, 6 and 9–13 March 2026. Each contains all 375 scheduled one-minute candles for both NIFTY and BANKNIFTY. To check a session offline as the archive owner, run `.\.venv\Scripts\python.exe -m trading verify-session 2026-03-13` with the desired date. All seven returned `both_indices_complete: true` and an empty `archive_issues` list.

`fetch-history` uses the official FYERS v3 Python SDK’s synchronous `FyersModel.history(data=...)` method. The SDK sends one GET to `https://api-t1.fyers.in/data/history`. The collector preserves the original response body for validation and hashing. The install setting above builds the SDK’s pinned aiohttp dependency in pure Python on Windows CPython 3.15. [FYERS historical data](https://fyers.in/api-docs/v3/api/market-data/historical-data)

If `fetch-history` returns HTTP 403, use the numeric FYERS application code in the updated error line. With code `-403`, check **Market Data / Historical Data** for the existing Non-Trading App in the FYERS API dashboard. After updating permissions, run `.\scripts\Connect-Fyers.ps1` and retry from that shell. Token error codes `-8`, `-15`, `-16` and `-17` indicate that a new sign-in is appropriate. A 403 without a recognized provider code leaves the specific cause undetermined. Share only the CLI diagnostic when troubleshooting. [FYERS History API permissions](https://fyers.in/api-docs/v3/api/market-data/historical-data) · [FYERS troubleshooting](https://fyers.in/api-docs/v3/getting-started/guides/troubleshooting-guide/)

For a repeated 403 without a provider code, contact FYERS with the UTC time, endpoint and diagnostic from the failed request. The collector includes the response format and a validated Cloudflare Ray ID when available. The Ray ID helps support locate the request in its logs. Credentials, response text and cookies are excluded. [FYERS support](https://fyers.in/contact-us) · [Cloudflare Ray ID](https://developers.cloudflare.com/fundamentals/reference/http-headers/)

- The default archive is `var/history`, excluded from Git. To use another location, put `--archive PATH` before the command. Use the same archive for both fetch and status.
- Each completed capture has a SHA-256 ID. Its directory contains the request metadata, original HTTP 200 response body, quality manifest and, when rows pass structural validation, Parquet data. Receipts identify UTC ingestion time, source symbol, date, resolution and raw hash. Parquet times mark the start of each candle. A research replay must wait for candle completion before exposing its final values.
- `observed` means the returned rows passed structural checks. `verify-session` audits both indices for the requested date. It re-decodes each raw response, compares its values with Parquet, then checks every expected minute start. `minute_check` lists missing and unexpected half-open ranges in UTC epoch seconds, including opening and closing gaps. A clean two-index result requires exact minute coverage for both and zero archive integrity issues. It does not authorize trading.
- The bundled calendar covers nine **cash normal-market** dates in 2026. February 1 was the Sunday budget session, March 3 was the Holi closure, and March 5, 6 and 9–13 have regular hours. Other dates return an unknown calendar. Each audit identifies its calendar version and sources. Preserve reviewed CSVs when extending the calendar so stored replay IDs remain reproducible. [Budget circular](https://nsearchives.nseindia.com/content/circulars/CMTR72349.pdf) · [Holiday circular](https://nsearchives.nseindia.com/content/circulars/CMTR71775.pdf) · [March 5–9 schedule](https://nsearchives.nseindia.com/content/circulars/MSD73126.pdf) · [March trade dates](https://nsearchives.nseindia.com/content/circulars/CMPT72632.pdf) · [Equity market hours](https://www.nseindia.com/static/market-data/market-timings)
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

The report's `volume_basis` compares the FYERS minute sum separately with NSE executed trades, traded contracts and contracts multiplied by lot size. For the two original March 9 calls all three comparisons are false. FYERS support described event-driven OI updates. Historical candle cutoff times and corrections remain unverified.

## Replay verified index prices offline

From the Windows account that owns the index archive, supply the session date and an inclusive cutoff with an explicit UTC offset. DuckDB returns chronological index OHLC events with exact decimal prices. This example returns the first completed five-minute candle for each index.

```powershell
.\.venv\Scripts\python.exe -m trading replay-index-prices 2026-03-09 --as-of 2026-03-09T09:20:00+05:30 --bar-minutes 5
```

The default timeframe is one minute. The 3-, 5-, 15- and 30-minute bars are derived from complete, consecutive one-minute candles starting at the session open. Each bar becomes visible at its modeled close. A short interval at the end of a session is omitted for a timeframe it cannot complete. Actual historical delivery latency is unknown.

The command audits both index captures against the session calendar, original response and Parquet. Output identifies the selected capture IDs, file hashes and calendar version. Full-session checks determine sample eligibility retrospectively. The events contain only timestamps, index identity and OHLC. FYERS has been contacted about option volume and OI; this replay uses neither field. The workstation stays in `NO TRADE`.

## Register and verify an index replay in PostgreSQL

The local development cluster uses PostgreSQL 18.7 on `127.0.0.1:55439` and authenticates the archive owner's Windows account through SSPI. From the repository root on this workstation, start the instance if it is stopped, then use the existing `trading_catalog` database. FYERS sign-in is unnecessary for these commands. [PostgreSQL Windows binaries](https://www.enterprisedb.com/download-postgresql-binaries) · [PostgreSQL Windows authentication](https://www.postgresql.org/docs/18/sspi-auth.html)

```powershell
$pgCtl = '.\var\postgresql-18.7\pgsql\bin\pg_ctl.exe'
& $pgCtl -D var/catalog-pgdata status
if ($LASTEXITCODE -eq 3) { & $pgCtl -D var/catalog-pgdata -l var/catalog-pgdata/server.log -w start }
$env:PGPORT = '55439'
$env:PGUSER = $env:USERNAME
$env:PGDATABASE = 'trading_catalog'
.\.venv\Scripts\python.exe -m trading catalog-index-replay 2026-03-09 --as-of 2026-03-09T15:30:00+05:30
.\.venv\Scripts\python.exe -m trading verify-catalog-replay 1efdb6b060ab1f28ba71cff0a6972a81af16a6c1eedcab625c7fbe56610150a6
```

On a fresh machine, provision a local PostgreSQL database and a role permitted to create the `trading_audit` schema. Set `PGPORT`, `PGDATABASE` and `PGUSER` for that instance. Where password authentication is required, supply an owner-restricted libpq password file using `PGPASSFILE`. The first import installs the schema transactionally. Repeating the same inputs checks the stored receipt. Verification reads the pinned raw and Parquet evidence again and checks the ordered event digest.

To include the database integration tests in the full suite, use the dedicated local `trading_catalog_test` database with a role allowed to create disposable test databases. Each case creates and removes its own databases.

```powershell
$env:PGDATABASE = 'trading_catalog_test'
$env:TRADING_TEST_POSTGRES = '1'
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
Remove-Item Env:TRADING_TEST_POSTGRES
$env:PGDATABASE = 'trading_catalog'
& $pgCtl -D var/catalog-pgdata -m fast -w stop
```

## Recover a cataloged index replay

**No setup or action is pending on this workstation.** The March 9 drill recovered the replay into a separate PostgreSQL database and archive. The following commands are for repeating the procedure. They assume the project server is running and the Windows account and port are set as above.

1. Select the source database. Supply the replay ID and a new backup directory under an existing parent. Keep the returned `backup_sha256` separately so recovery can check the backup against the original receipt.

   ```powershell
   $env:PGDATABASE = 'trading_catalog'
   $replayId = '1efdb6b060ab1f28ba71cff0a6972a81af16a6c1eedcab625c7fbe56610150a6'
   .\.venv\Scripts\python.exe -m trading backup-index-replay $replayId var/my-index-backup
   ```

2. To repeat verification using the **existing March 9 backup and recovery database**, use their recorded values below. For a fresh drill, select an empty local database, a new archive directory, and the trusted checksum for the chosen backup.

   ```powershell
   $env:PGDATABASE = 'trading_recovery_20260309_ddcaf3172b'
   $checksum = '7e6bb37c29fa799a5932c49aac97cf8c618f4be3f476a784bbc9a350a4152151'
   .\.venv\Scripts\python.exe -m trading restore-index-replay var/index-replay-backup-20260309 $checksum var/index-replay-restored-20260309
   ```

The scoped backup contains the catalog parameters and receipt, plus the manifest, request metadata, original response and Parquet for each pinned index. Restore checks file membership and hashes, reconstructs the catalog transactionally, then reads it back and replays prices from the restored archive. Success returns exit 0 and the reproduced event digest. Missing or changed evidence returns exit 2. Retrying verifies an identical existing restore. Recovery requires the compatible application, pinned calendar and runtime. The drill used same-disk storage and covers one replay.

## Reconcile the full index archive

All 16 FYERS index receipts matched PostgreSQL. March 9 has three equivalent NIFTY receipts and one BANKNIFTY receipt. Each other date has one receipt per index. The first three dates have pinned replays for all five supported bar widths. March 10–13 have one-minute pins. Each one-minute replay contains 750 OHLC events.

With the local catalog running, the following read-only commands reproduce the March 6 and March 9 receipts respectively.

```powershell
.\.venv\Scripts\python.exe -m trading verify-catalog-replay da9e2761837b7557e0f8250765548fd9609bef4dca81877be4edd7d10cd3c32f
.\.venv\Scripts\python.exe -m trading verify-catalog-replay 1efdb6b060ab1f28ba71cff0a6972a81af16a6c1eedcab625c7fbe56610150a6
```

To reproduce the check with the local server running and the catalog connection settings above, use `.\.venv\Scripts\python.exe -m trading reconcile-index-archive` with `PGDATABASE=trading_catalog`. The command reads a PostgreSQL snapshot and scans every entry in `var/history`. It compares capture IDs, provider, symbol, session date, and raw and Parquet hashes. Within each capture it also checks the request, manifest, Parquet provenance and original candle values.

Exit 0 means the inventories match. Exit 1 returns discrepancies, including intact uncataloged receipts, missing or unreadable evidence and unfinished captures. Exit 2 means the check could not finish, for example because PostgreSQL was unavailable. `equivalent_receipts` groups matching observations for the same symbol and date while preserving each receipt ID. Use `verify-session` for calendar completeness and `verify-catalog-replay` for the ordered replay digest. A capture published during the scan may require a second run after collection finishes.

To register a specific receipt, use `register-index-capture` with its capture ID and the same local connection settings. For example, repeating the following command on the current catalog returns `created=false` for one of the verified NIFTY receipts.

```powershell
.\.venv\Scripts\python.exe -m trading register-index-capture d08ccd38f8ec3dfbe2e0a2813bb741ad1f146ca6a43fa2f450eb4c231bd89e6f
```

Registration rechecks the local archive and the selected symbol's scheduled minutes. The selected capture must be complete and observed. All receipts for that symbol and date must agree on candle values, and previously cataloged receipts for the same session must be present with matching hashes. A successful first registration reports `created=true`. A retry verifies the existing row. The read-only reconciliation command remains available separately.

## Measure archive storage

Run `.\.venv\Scripts\python.exe -m trading storage-report` to sample file sizes and free space offline. It scans `var/history`, `var/contracts`, `var/expired-options` and the entire `var/listings` tree. The existing archive path options can select other disjoint roots. The measurement covers market evidence and its projections. Backups, restored copies, PostgreSQL files, logs, credentials and software caches under other roots fall outside that footprint.

Each root reports its regular-file count, the sum of file lengths in bytes, bytes in pending captures, and free and total space on its volume. Pending bytes are included in the file total. Free space on a shared volume appears under each root and must be counted once. Filesystem allocation, compression, directory overhead and the rate of future collection can affect physical storage needs.

Exit 0 indicates a completed measurement with no reported structural issues. Exit 1 includes partial measurements and identifies inaccessible paths, active or interrupted captures, or unavailable required files. Exit 2 indicates a configuration or command error. The report skips links and reports them. Use the archive verification commands for checksums and candle completeness.

On 4 December the four roots held **48 files totaling 21,187,524 bytes (20.21 MiB)**. The volume had **56.63 GiB free** at measurement time. The totals were cross-checked under two Windows identities with different directory access. A run under either identity alone returns a partial report. No operator action is needed for this milestone.

## Reproduce the March 9 index benchmark

From the repository root, use the archive owner's Windows account with the local PostgreSQL server running and the `trading_catalog` connection settings above. The benchmark uses the normal read-only reconciliation and replay commands. It takes the pinned replay ID and an independently recorded SHA-256 for the ordered events.

```powershell
.\.venv\Scripts\python.exe scripts/benchmark_index.py 1efdb6b060ab1f28ba71cff0a6972a81af16a6c1eedcab625c7fbe56610150a6 1bfe71ec44390cd3e92c827529f8b9c252f26bcd1438448b1838999e2ac81c40
```

Each pair runs reconciliation first, then replay. Each command starts a new Python process. The timer covers process startup through exit, including archive verification, database access and JSON output. The runner checks each command's canonical JSON digest and compares each replay's ordered event digest to the supplied value. It returns a timing report only after every pair passes. The default is one initial pair and five additional pairs. Use `--repeats` to change the latter.

For four verified receipts totaling 166,298 bytes, repeated medians were 358.248 ms for reconciliation and 469.384 ms for replay. All six pairs reproduced the same results, including 750 ordered events. The measurement describes one session on this workstation with normal cache behavior.

## Replay the Friday close through the Monday open

With the local catalog running and the archive owner's connection settings above, select the two pinned sessions and an inclusive cutoff. This example displays the event count at Monday's first completed minute.

```powershell
$friday = 'da9e2761837b7557e0f8250765548fd9609bef4dca81877be4edd7d10cd3c32f'
$monday = '1efdb6b060ab1f28ba71cff0a6972a81af16a6c1eedcab625c7fbe56610150a6'
$result = .\.venv\Scripts\python.exe -m trading replay-catalog-sessions $friday $monday --as-of 2026-03-09T09:16:00+05:30
if ($LASTEXITCODE -eq 0) { ($result | ConvertFrom-Json).event_count }
```

The expected count is 752, including one newly available candle per index. At 09:15:59.999999 IST the count is 750. At Monday's close it is 1,500. The result includes ordered OHLC events, their SHA-256, and a count and digest for each session's visible events.

Supply one replay ID per selected date, all with the same bar duration. The command verifies the selected receipts in a read-only PostgreSQL snapshot and returns events in session order. Each event must satisfy both its receipt's original cutoff and the requested cutoff. Session selection is explicit and retrospective. Candle close is the modeled availability time. Actual FYERS publication latency remains unverified.

## Descriptive index price features

With the same catalog settings and pinned IDs, run `index-returns $friday $monday --as-of 2026-03-09T15:30:00+05:30` through `python -m trading`. Each row contains a simple return in fractional units, calculated as the close change divided by the prior close for that index within that session. The first value per index and session is null. Results use decimal arithmetic and round half-even to 12 places. The input event digest, replay IDs, cutoff and feature row digest accompany each result.

Use `index-relationships` with the same arguments and `--window-bars 15` to measure the BANKNIFTY minus NIFTY one-bar return, each index's trailing sample standard deviation, and their Pearson correlation. Each pair shares the same candle start and availability. The window counts consecutive pairs of observed returns within one session. The standard deviations are in fractional return units per bar. Correlation is null during warm-up and when either variance is zero. The window is a descriptive input and carries no fitted trading weight.

Run `index-realized-volatility $friday $monday --as-of 2026-03-09T15:30:00+05:30` through the same CLI for intraday realized volatility. Each row covers one index and session through its latest completed bar and reports both endpoints and the number of observations. Starting at the first bar's open, sum squared log returns to successive closes and take the square root. Output is in fractional units without annualization. A cutoff before the first bar closes yields no row for that session. The result depends on the bar width and excludes overnight movements and any unfinished bar.

The verified March 6 and 9 receipt IDs for 1-, 3-, 5-, 15- and 30-minute bars are in `TIMEFRAME_PINS` in `tests/test_observed_features.py`. Use the two IDs for the desired bar width. At 30 minutes, the last complete interval ends at 15:15 IST. To repeat the raw-close and window checks from the archive owner's shell, connect to the local `trading_catalog` as above, set `$env:TRADING_TEST_OBSERVED='1'`, then run `.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_observed_features.py -v`.

## Replay the March 9 option prices

Run `.\.venv\Scripts\python.exe -m trading option-price-moves --as-of 2026-03-09T12:00:00+05:30` as the archive owner. It works offline and uses the March 9 NIFTY 24,000 call and BANKNIFTY 56,000 call. Each row pairs a completed option close with its underlying close and shows each one's simple return since its previous minute close. The first return for each instrument is null. Noon yields 330 paired rows and the full day yields 750.

The contract sample and daily price checks are retrospective. Prices come from FYERS. The dated NSE file independently checks each option's daily open, high, low and last trade. The report records the raw capture IDs, aligned file checksums and exchange file checksum. It makes no use of traded quantity or open interest in calculating returns. Executable quotes and actual publication latency remain unverified.

Run `.\.venv\Scripts\python.exe -m trading audit-option-pricing-inputs` to check the evidence for an independent IV and Greeks comparison. The offline report includes contract terms, receipt IDs and retrieval times, modeled close times, and the number of minutes with all five FYERS estimates. Exit 0 means the evidence audit succeeded. For the March 9 samples, both calls have 375 complete estimate rows and the model status is `INSUFFICIENT DATA`. Dated discount and carry inputs and the provider valuation conventions remain open.

The audit also reports the number of calendar days and scheduled F&O trade dates after March 9 through each contract's actual expiry. The settlement field is the scheduled settlement date for trades on the expiry date. The March schedule was public before the session. [March F&O settlement schedule](https://nsearchives.nseindia.com/content/circulars/CMPT72614.pdf) · [NSE expiry revision](https://nsearchives.nseindia.com/content/circulars/FAOP71876.pdf)

### Capture the BANKNIFTY futures price reference

From the existing FYERS-authenticated PowerShell session, run the first command to request March 9 minute candles for the BANKNIFTY March 30 future. Use the second command to recheck the receipt offline. Both commands first verify the dated contract and its matching call.

```powershell
.\.venv\Scripts\python.exe -m trading capture-banknifty-future
.\.venv\Scripts\python.exe -m trading verify-banknifty-future
```

The request uses the six core price/volume columns with OI and Greeks disabled. A saved observation is reused. After a provider denial, rerunning the capture command can request a new receipt. Exit 0 requires the complete 375-minute grid and agreement with the NSE daily open, high, low and last trade. On success, `aligned_parquet` identifies the verified minute closes for the future, index and call. Exit 1 reports missing or insufficient evidence, including individual daily price mismatches. Exit 2 reports an access or integrity error. A verified futures last price is a research reference. Its relationship to the provider's IV inputs remains unverified. [FYERS expired F&O endpoint](https://fyers.in/api-docs/v3/api/market-data/expired-fo-data/get-expired-fo-data/)

To replay the March 9 futures premium offline, run `.\.venv\Scripts\python.exe -m trading banknifty-futures-premium --as-of 2026-03-09T12:00:00+05:30`. Each row subtracts the BANKNIFTY index close from the March 30 futures close in index points. The cutoff includes the minute ending at the specified time, giving 165 completed minutes at noon IST. The two closes share a minute interval. Their within-minute timing and the spread available for execution are unknown.

### Capture the NIFTY weekly reference pairs

From the signed-in shell, run `.\.venv\Scripts\python.exe -m trading capture-nifty-weekly-references`. The command requests March 9 candles for the 23,950 and 24,050 calls and puts expiring on March 10. It checks all four identities before the first request, reuses saved observations, and stops new requests after a provider denial. Each contract uses the existing expired-option receipt format. Only the four closing-price series enter the resulting projection.

Run `.\.venv\Scripts\python.exe -m trading verify-nifty-weekly-references` offline. Exit 0 requires all four complete minute grids to match the target call's grid and all 16 daily price comparisons to pass. Exit 1 reports the individual missing or unqualified series. Exit 2 indicates an access or integrity error. The sample excludes both legs at the target strike of 24,000. A shared minute timestamp leaves the within-minute trade times unknown.

The four saved March 9 receipts produce exit 1. Each contains 375 minutes and each disagrees with NSE on the last trade. Open, high and low pass. A retry reuses these receipts and produces the same findings.

To investigate those four differences, run `.\.venv\Scripts\python.exe -m trading capture-nifty-closing-minute` in the authenticated shell. This requests five-second OHLCV from FYERS for 15:29:00 through 15:29:59 IST for each contract. The command reuses saved observations and stops further requests on a provider denial or rejected response. Run `inspect-nifty-closing-minute` through the same CLI to repeat the comparison offline. Each contract needs all twelve five-second bars to reconstruct its closing minute. Exit 0 means all four comparisons could be made, even if prices differ. Exit 1 means evidence is missing or incomplete. The original option-price gate is reported separately as `prices_verified`. [FYERS five-second historical candles](https://fyers.in/api-docs/v3/api/market-data/expired-fo-data/get-expired-fo-data/)

## Reproduce realized index outcomes

With the local catalog and pins above, run `index-outcomes $friday $monday --horizon-minutes 60 --as-of 2026-03-09T15:30:00+05:30` through `python -m trading`. The one-minute replay produces 1,260 historical outcomes. Each row compares the anchor close with the same index's close one hour later in that session. The row becomes available at the later close. Choose a horizon from 1 to 180 minutes that is a multiple of the replay bar width. Overlapping outcomes share observations. Their count does not measure independent forecast performance.

## Replay all three verified index sessions

Use the catalog connection settings and the `$friday` and `$monday` pins above. The March 5 captures are already registered. The following command runs offline.

```powershell
$thursday = '8eb230960d3ebb06158dcaa1028b0539c32b01ed823c7d36d2018044b23e4644'
$run = .\.venv\Scripts\python.exe -m trading replay-catalog-sessions $thursday $friday $monday --as-of 2026-03-09T15:30:00+05:30
if ($LASTEXITCODE -eq 0) { $run | ConvertFrom-Json | Select-Object event_count, events_sha256 }
```

Expect 2,250 events and SHA-256 `4840c166002a250d9bd2c7efe3d19e9b1902ffb06a712bc2ce4f632d2a226793`. At Saturday noon the count is 1,500. At the first Monday close it is 1,502. The protected-data tests use the `THREE_DAYS` pins in `tests/test_observed_features.py` to verify the boundaries, index returns, paired windows and matured outcomes from the archived responses.

To repeat the end-to-end three-session timing, run the following from the same catalog shell. The program checks the returned event list against the expected digest on every run. On this workstation the median of five repeated invocations was 1.593 seconds.

```powershell
$expected = '4840c166002a250d9bd2c7efe3d19e9b1902ffb06a712bc2ce4f632d2a226793'
.\.venv\Scripts\python.exe scripts/benchmark_index.py $thursday $expected --also-replay $friday --also-replay $monday --as-of 2026-03-09T15:30:00+05:30
```

## Reproduce the index research rows

With the same three replay IDs and catalog connection, run the following command in the archive owner's shell.

```powershell
.\.venv\Scripts\python.exe -m trading index-research-rows $thursday $friday $monday --window-bars 15 --horizon-minutes 60 --as-of 2026-03-09T15:30:00+05:30
```

Each row binds the features at a completed anchor bar to the same index's realized return at the outcome close. The inclusive cutoff applies to outcome maturity. Session-opening warm-up removes 90 of 1,890 mature outcomes at these settings. The result includes both timestamps, replay IDs and the ordered row digest. All three dates are development data.

## Score the index return references

```powershell
.\.venv\Scripts\python.exe -m trading index-baseline $thursday $friday $monday --window-bars 15 --horizon-minutes 60 --as-of 2026-03-09T15:30:00+05:30
```

For each index, the forecast is the mean eligible horizon return across earlier selected sessions, rounded half-even to 12 decimal places. It stays fixed throughout the evaluation session. The first session provides training history. Each later session reports the mean absolute error of that forecast and of a fixed zero return on the same matured rows. Values use fractional index returns. A null error means that either training history or a mature evaluation outcome is missing. The input and fold digests support offline reproduction. The March development dates share overlapping outcomes and provide no independent holdout or execution evidence.

## Reproduce the March 10 development check

The receipts are already registered. Run the following offline using the previous three pins and the local catalog settings above.

```powershell
$tuesday = 'a0cf6dfc3b8542461ebe703dd1aa44e84965ebfabe033747567c46a6853bb74d'
.\.venv\Scripts\python.exe -m trading index-baseline $thursday $friday $monday $tuesday --window-bars 15 --horizon-minutes 60 --as-of 2026-03-10T15:30:00+05:30
```

The March 10 fold uses 900 earlier observations and scores 300 outcomes per index. The earlier three folds reproduce the March 9 checksum.

## Reproduce the March 11–13 development results

The March 11–13 captures are complete. To repeat the forecast check offline in the catalog shell, use the earlier four pins and append the three session-close pins.

```powershell
$week = @($thursday, $friday, $monday, $tuesday,
    'd4b0e9759a0faaa9f7f5cb813d58d7b895b4347f9b8a53a14bf7ce9f64310a20',
    'e1bd006a92b77ec81bb82d21f695757c684c9361a166df18ff0b2eb8d1e59c79',
    '669992bac68bddf3d91d5de31836ec503f9c62ffe794b015b860aa3fcaf4d171')
.\.venv\Scripts\python.exe -m trading index-baseline @week --window-bars 15 --horizon-minutes 60 --as-of 2026-03-13T15:30:00+05:30
```

Append `--non-overlapping` to score only the first eligible anchor in each session and subsequent anchors at or after the preceding outcome close. This yields five hourly windows per index per evaluation session. The forecast still uses every eligible training row on earlier dates. The output includes selected counts and a timestamp-pair digest per index.

### Repeat the capture batch

From the repository root in the same private PowerShell window used for March 10, run:

```powershell
.\scripts\Capture-IndexSessions.ps1 -Days '2026-03-11','2026-03-12','2026-03-13'
```

The helper checks existing receipts before each session, signs in through the existing FYERS helper if the process lacks credentials, and requests each missing index once. It stops on a provider error or an archive inconsistency. An expired token requires a fresh `Connect-Fyers.ps1` sign-in. Repeating the batch skips completed captures and verifies the two-index minute grid. On success the final line reads `2026-03-13 verified.` or `2026-03-13 already verified.`

## Registered index feature experiment

Run `.\.venv\Scripts\python.exe -m trading index-experiment-plan` offline to see the fixed rule, seven replay IDs, six chronological training/evaluation splits and specification digest. The experiment uses the original 16-receipt development archive. If the collection archive grows, use the global `--archive` option with an intact copy of that development snapshot. Preserve the full collection archive. Keep future holdout receipts separately.

With the archive owner's read-only catalog settings, run `.\.venv\Scripts\python.exe -m trading index-experiment`. For each index and evaluation date, the report gives the earlier dates used for training, the number of rows and fitted forecast per sign, the count of fallback predictions, and the mean absolute errors of all three forecasts. Each sampling rule has a digest of the ordered anchor times, maturity times and predictions. Errors and forecasts are fractional index returns. Multiply by 10,000 for basis points.

On a writable local connection, `index-experiment --record` saves the exact specification before the evaluation reads development data. A successful run links the attempt and completed report in one transaction. Each retry has a distinct attempt ID. Reproducing the same result reuses its report digest. A failure records its phase. An interrupted process can leave an attempt in the started state.

Use `experiment-attempts` on a read-only connection to see the recorded history and reports without a linked attempt. Earlier reports retain their original identity. Runs without `--record` are read-only reproductions and do not enter this inventory. Attempt counts alone cannot establish the number of independent hypotheses tested.

The `research_inventory` section groups candidate versions by their declared research-row digest. Each version lists started, failed and completed attempts, distinct report digests, and the number of completed attempts that reproduced an already linked result. Missing row digests appear in a separate group. The shared-session list shows which specifications cite the same dated replay, including versions that derive different rows from that replay. These counts describe recorded research exposure. Unrecorded trials, statistical independence and the effective number of tests require separate evidence.

### Reproduce the parameter-sensitivity fixture

Run `index-sensitivity-fixture --plan` to inspect the frozen thresholds and fixture digest. Run `index-sensitivity-fixture` to score the full family offline. Both are subcommands of `.\.venv\Scripts\python.exe -m trading`. The scorer reads the versioned software fixture in `tests/fixtures`. It requires no archive or database connection.

The threshold is the number of earlier-session outcomes required for a return sign to use its own mean. Below it, the forecast uses that index's earlier-session mean. Threshold 1 reproduces the registered rule. Thresholds 3 and 5 vary only the sample requirement. The report retains every forecast group, fallback count, prediction digest and error against both references. The regression compares all 24 index, fold, threshold and sampling combinations to `tests/fixtures/index_sensitivity_scores_v1.csv`.

Use `index-sensitivity-fixture --by-regime` to inspect those forecasts by the volatility visible at each anchor. The offline decision rule compares two adjacent 15-return windows for the same index and session. Groups are expanding, contracting, unchanged and insufficient history. Disjoint anchors are selected before grouping, so their original schedule is preserved. A group with zero outcomes has null errors. The result includes the digest of the original family report.

Use `index-sensitivity-fixture --comparison-plan` to inspect the paired-session protocol without reading fixture closes. Use `--compare-sessions` to reproduce its comparisons. Each date pairs the two index errors with equal weight. Dates also receive equal weight. Negative candidate-minus-reference error favors the candidate on that comparison. The report keeps both references and sampling rules separate and labels the evidence insufficient for statistical qualification.

## Offline research decisions

### Inspect a candidate's qualification evidence

With the local catalog running, use the registered experiment ID on a read-only connection:

```powershell
.\.venv\Scripts\python.exe -m trading strategy-qualification 0dad6f271eaef8f92593db469038ab6f3acc289ac0acb7035d1a652ed27ac689
```

The report checks the experiment and input digests, compares both sampling rules with the two reference forecasts, and verifies the recorded training and evaluation sessions for the registered return-sign plan. It lists missing Stage A and Stage B evidence separately. Exit 0 means the assessment ran successfully. The eligibility flags determine the reported qualification status. An invalid ID, missing experiment or inconsistent report returns exit 2.

Add `--record` on a writable local connection to preserve the full assessment against the source experiment. Repeated recording of the same assessment reuses its digest. Add `--history` on a read-only connection to retrieve the saved assessments in recording order, with their timestamps and unmet gates. An empty history means no assessment has been saved for that experiment.

### Final holdout declarations

Run `.\.venv\Scripts\python.exe -m trading holdout-status` with the local catalog settings to list declarations, candidate versions and access history. It works on a read-only connection and on catalogs that predate migration 006. No genuine holdout has been assigned.

When an untouched dataset and evaluation protocol have been selected, `declare-holdout <manifest.json>` registers their metadata on a writable connection. Version 1 accepts these JSON fields:

| Field | Meaning |
|---|---|
| `format_version` | Integer 1 |
| `first_session`, `last_session` | Inclusive ISO dates bounding the entire holdout period |
| `dataset_sha256` | SHA-256 of the exact sealed input bytes, obtained without research inspection |
| `experiments` | Nonempty list of registered experiment digests, one per frozen candidate version |
| `protocol` | Object with nonempty text fields `metric`, `reference` and `acceptance_rule` |

Declare all candidates that will share the period together. The registry rejects overlapping declarations, duplicate datasets, reuse of a candidate version and overlap with recorded development dates. The internal evaluation interface commits one access for the entire cohort before loading any bytes. Digest failures, evaluator errors and interrupted processes consume that access. Only a complete result covering every declared version can finish the run. Completion records the evaluation and its digest. Qualification and entry authorization remain separate.

Keep the sealed input outside all development archive roots. The registry can check cataloged dates and known dataset identifiers. Prior inspection outside the application requires independent provenance.

The internal index scorer accepts only sealed software fixtures and a separate calendar covering every declared date. It uses the fitted sign groups and prior mean from the last registered development fold and a zero-return reference. All forecasts stay fixed across the entire evaluation. For each index and session it records mean absolute error on all mature anchors and on disjoint horizons. Fixture scores carry no qualification weight. Genuine evaluation still requires independently verified input provenance, reviewed cash-session coverage and a predeclared statistical acceptance rule.

### Replay an offline decision

With the existing catalog running and the archive owner's PostgreSQL settings, run:

```powershell
.\.venv\Scripts\python.exe -m trading offline-decision --as-of 2026-03-09T12:00:00+05:30
```

For the two reviewed March 9 calls, add `--inspect-lot NSE:NIFTY2631024000CE` or `--inspect-lot NSE:BANKNIFTY26MAR56000CE`. This includes a version 2 one-lot evidence report in the decision digest. The inspection checks the pinned March 6 NSE final file in the listing archive. Its contract identity and lot size are prior-session reference fields. The March 9 end-of-day file cannot establish what the decision knew at noon.

The archived replay currently reports missing decision-time terms, executable quotes and a costed exit plan. The internal screen uses the ask and available quantity for one long lot, planned stop and target exit bids, and separate whole-lot charges and incremental slippage for each leg. Each leg needs evidence available by the plan timestamp. With no verified quote lifetime, the screen requires a snapshot observed at the decision cutoff. Source adapters must establish historical availability before supplying these inputs. The inspection computes no fill or expected return and grants no entry authorization.

The cutoff must include a UTC offset and fall on a registered development date. The report uses the most recent completed bar. For each index it compares sample return volatility in the last two disjoint 15-minute windows and reports the direction of the most recent window. This descriptive comparison needs 31 closes. The separate 60-minute return forecast uses the existing return-sign experiment fitted only on earlier dates. The report gives a reason when the forecast lacks training or warm-up data, or when its horizon would extend beyond the session.

The report records both indices, replay IDs, training cutoff, candidate version, data restrictions, opportunity assessment and risk decision. Expected net option reward is absent when pricing and cost evidence is unavailable. Add `--record` using a writable local audit connection to store the report under its digest. Repeating the same run verifies the existing record. The regular command is read-only and works on the existing version-one catalog. The replay backup command still covers individual index replay receipts. Offline decision records can also be reproduced from their pinned inputs and code version.

## Portfolio risk ledger

Run `.\.venv\Scripts\python.exe -m trading portfolio-risk-status` with the existing local catalog settings. Use `--initialize` once on a writable connection to install migration 003. A fresh ledger reports `latest_snapshot: null`, `uncertain: true` and `NO TRADE`. Account evidence must come from reconciliation. The CLI can inspect state and install the tables. It has no facility to enter balances or place orders.

The internal ledger checks whole-lot quantities using the total costs and slippage for that size. It serializes reservations across strategies and symbols, records rejected proposals, and keeps the original decision for idempotent retries. The separate `currently_reserved` field indicates whether that intent still holds the slot. A restarted reconciler needs a newer account observation, and an outstanding reservation survives a restart. A failed reconciliation restricts new proposals. Drawdown intervention persists even after equity recovers. The portfolio report shows the latest stored evidence and any active reservation. Position management and the user intervention workflow are still in development.

Run `.\.venv\Scripts\python.exe -m trading portfolio-close-report 2026-03-09` to read the ledger's close observations for an IST session. Exit 0 requires a flat observation at or after the scheduled close with no outstanding review. Exit 1 reports missing evidence, unresolved exposure or a latched review. Exit 2 reports an input or database error. The March schedule applies only to March 2026. The report neither submits an exit nor infers a fill from elapsed time. [NSE March F&O dates](https://nsearchives.nseindia.com/content/circulars/CMPT72614.pdf) · [Dated F&O standard hours](https://nsearchives.nseindia.com/content/circulars/FAOP72352.pdf)

## Check MegaBull paper orders and positions

From the repository root, use a private PowerShell window. If `MEGABULL_API_KEY` is already set there, run the final command. Otherwise enter the key issued in your MegaBull profile at the masked prompt. [MegaBull API reference](https://github.com/vikranth094/Megabull_Paper_Trading_API_INDIA)

```powershell
$paperKey = Read-Host 'MegaBull paper API key' -AsSecureString
$env:MEGABULL_API_KEY = [System.Net.NetworkCredential]::new('', $paperKey).Password
.\.venv\Scripts\python.exe -m trading megabull-readonly
```

The probe reads today's orders and the position list using two sequential requests. Original successful responses are private account records under the ignored `var/megabull` tree. Keep that directory in the archive owner's restricted workspace. The summary prints the receipt ID, timestamps and counts. Run `.\.venv\Scripts\python.exe -m trading megabull-readonly --verify RECEIPT` to recheck the saved evidence without a key. An HTTP 401 indicates an authentication problem. A 402 indicates an account access restriction and stops the probe. Even two valid replies leave costs, marks, trade attribution and the fixed ₹50,000 portfolio reconciliation outstanding. [MegaBull API documentation](https://megabull.in/paper-trading-api-india.html)

## Autonomous Operation, Dashboard & Windows Launcher

See [Architecture Overview](docs/ARCHITECTURE.md) and [Operations & Handover Guide](docs/OPERATIONS_GUIDE.md) for complete setup, daily operation, `.env` configuration, credential rotation, backup/restore, and troubleshooting instructions.

Configuration is loaded automatically from the project-root `.env` file (created from `.env.example`, ignored by Git) before any CLI command or PowerShell launcher runs. The project FYERS app ID and access token take precedence over inherited values. Other explicit process settings retain precedence.

Quick commands:

```powershell
# Automated installation and diagnostic check
.\scripts\Install-TradingApp.ps1
.\.venv\Scripts\python.exe -m trading doctor

# One-click autonomous shadow session and local dashboard (http://127.0.0.1:8765/) — auto-starts Telegram bot if TELEGRAM_ENABLED=true
.\scripts\Start-TradingApp.ps1

# Optional Telegram setup & safe connectivity test
.\.venv\Scripts\python.exe -m trading telegram-setup
.\.venv\Scripts\python.exe -m trading telegram-test

# Research, Market Intelligence & Shadow Session Replay on archived data
.\.venv\Scripts\python.exe -m trading market-intelligence --as-of 2026-03-09T12:00:00+05:30
.\.venv\Scripts\python.exe -m trading discover-strategies --allow-bsm-proxy
.\.venv\Scripts\python.exe -m trading qualify-strategy mtf_momentum_v1
.\.venv\Scripts\python.exe -m trading run-session --mode shadow --day 2026-03-09
```
