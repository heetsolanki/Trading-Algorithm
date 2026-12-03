# Development status

**3 December 2026 · Stage 1 development in progress · Entries disabled**

The archive contains **two verified FYERS index history captures** for 9 March 2026. NIFTY and BANKNIFTY each passed the 375-minute coverage check. One genuine public FYERS contract-master snapshot contains **6,938** in-scope option listings. Verified historical option quotes and MegaBull paper executions: **0**. There is no performance or profitability estimate.

## Initial assessment

The starting checkout on `main` contained a two-line README and a Python .gitignore. There was no application, dependency manifest, database, provider adapter, credential template, strategy or dataset to migrate. Both original files were retained. The full development brief is preserved in [PROJECT_REQUIREMENTS.md](PROJECT_REQUIREMENTS.md).

| Inspected locally | Finding |
|---|---|
| Windows and CPU | Windows NT build 26300, x64 Python, Intel Core i7-14700HX, 28 logical processors visible |
| Memory and storage | 15.71 GiB usable physical RAM, 1.91 GiB available at inspection. Workspace volume had 58.83 GiB free of 97.66 GiB. |
| Narrow baseline benchmark | Single-thread SHA-256 over 256 MiB in memory, about 2,400 MiB/s. Research capacity and sustained disk throughput still need workload benchmarks. |
| Python | `python` runs CPython 3.15.2. Registered `py -3.14` and `py -3.12` interpreters failed to launch in this environment. |
| Storage dependencies | PyArrow 26.0.1 imported and produced readable Parquet. No PostgreSQL service or psql executable found in the checks, and psycopg and DuckDB were unavailable to the active interpreter. |
| Provider access | No environment variables named for FYERS or MegaBull were present. Account entitlements, actual date ranges, instrument coverage and runtime responses remain unverified. |

## Roadmap and acceptance gates

| Stage | Deliverable and evidence required to advance |
|---|---|
| 1 · Development | Python modular monolith. Finish source capture, calendar and contract validation, versioned Parquet, PostgreSQL state/audit and DuckDB replay. Then implement analytics, discovery, validation, qualification, opportunity selection, central risk and portfolio management, MegaBull reconciliation, dashboard, Windows operations and recovery. Require integrated tests and verified provider contracts. |
| 2 · Offline validation | Replay genuine versioned datasets chronologically. Verify cost, slippage, lot size, exits, all risk boundaries, walk-forward splits, holdout isolation and selection-bias controls. Document evidence by strategy version. |
| 3 · Shadow | Run against live inputs across controlled market sessions. Verify freshness, signal timing, calendar, diagnostics, crash/restart and zero order submissions. |
| 4 · Controlled paper | With Stage A eligible candidates only, verify MegaBull acknowledgements, fills, rejections, partial fills where supported, duplicate prevention, positions, costs, mandatory exits and daily reconciliation. |
| 5 · Full paper | Verify autonomous scheduling, strategy competition, forward qualification, suspension and user intervention on drawdown. Complete stability and backup/restore drills. |
| 6 · Final evaluation | Evaluate forward net returns, uncertainty, risk, execution quality and operational reliability. Complete the Windows handover and document any failed criteria. |

Research will consume versioned datasets and emit candidates. A separate portfolio and risk manager will authorize paper intents against reconciled PostgreSQL state. Only the paper adapter will possess execution credentials. Research, analytics and the risk engine are outstanding development work.

## First increment · Historical capture

- [x] Implemented `python -m trading fetch-history` for a single past date and either approved underlying. The fixed FYERS History GET route uses environment credentials, blocks credential forwarding on redirects and reports failures without provider error bodies or tokens. Single requests have a timeout and no automatic retry.
- [x] Preserved raw response bytes and timestamps. Validated JSON structure, provider status, minute grid, date bounds, ordering, duplicate timestamps, exact decimal OHLC bounds and integer volume. Recorded interior gaps; rejected batches retain their source evidence.
- [x] Added versioned capture directories, Parquet metadata, checksums, atomic publication, conflict detection and an offline coverage command. Parallel retries preserve separate receipts while reporting a single observation count.
- [x] Centralized the approved numerical risk policy and allowed entry types in frozen code. The CLI exposes no configuration override and has no order-submission path. Monetary sizing, portfolio-level enforcement and intervention latches remain to be implemented and tested.
- [x] Pinned the Stage 1 runtime dependency and documented local operation.

**Verification.** `python -m unittest discover -s tests -v` passed all 12 tests on Windows. The suite exercised both normal command entry points with a mocked HTTP transport and real filesystem/Parquet I/O, retries, conflicts, corruption, interrupted writes, credential failures, and policy values. The tests use isolated temporary directories and a published FYERS wire-format example solely as a test fixture. Tests also passed with optional pandas, NumPy and timezone packages hidden. The standalone status command returned `NO TRADE` and empty coverage. A standalone historical request without credentials stopped before sending a request. A clean-machine installation and authenticated end-to-end operation remain untested.

## Provider findings

- FYERS documents OHLCV, candle-start timestamps and a market-data permission. Standard-plan documentation lists one year of intraday access, five years of daily candles and data quotas of 5/second, 50/minute and 5,000/day. The collector makes one request per invocation. Account-wide quota coordination is pending. [History API](https://fyers.in/api-docs/v3/api/market-data/historical-data) · [Request route and authorization header](https://github.com/FyersDev/fyers-skills/blob/master/skills/fyers-trading/references/market-data.md) · [Plan limits](https://support.fyers.in/portal/en/kb/articles/what-are-the-fyers-api-rate-limits-for-standard-and-prime-plans)
- FYERS documents a separate expired F&O historical API and a Standard allowance of 10 expired intraday requests/day. Preserve null fields and verify exact contracts, fields, dates and entitlements with genuine responses. Historical bid/ask depth and historical chain snapshots remain unverified. [Expired F&O history](https://fyers.in/api-docs/v3/api/market-data/expired-fo-data/get-expired-fo-data/) · [Plan limits](https://support.fyers.in/portal/en/kb/articles/what-are-the-fyers-api-rate-limits-for-standard-and-prime-plans)
- MegaBull advertises a free virtual trading API. Its published reference documents profile-issued monthly API keys, instruments, paper order submission, order lists, cancellation and positions. The order and position reconciliation reads are `GET /api/order/my` and `GET /api/position/my`. Rate ceilings, partial-fill reporting, idempotency and account behavior still need verification. The internal capital baseline remains ₹50,000 irrespective of the simulator balance. [MegaBull](https://megabull.in/) · [API reference](https://github.com/vikranth094/Megabull_Paper_Trading_API_INDIA)

## Known limitations and remaining work

- Authenticated index history has been verified for one trading day. Historical option prices, executable spreads, date-specific contract lot sizes and the order lifecycle still require independent evidence.
- Calendar coverage is limited to five reviewed cash-market dates. Intraday halts, other special sessions, later amendments, derivatives session schedules and contract changes need independent sources. Calendar agreement verifies scheduled minute coverage only.
- Capture directories allow concurrent local writes and retain interrupted batches. Recovery of pending directories is manual. Integrity checks detect accidental changes to present captures. Detection of whole-directory deletion, externally anchored audit history, restricted deployment ACLs, automatic backup and restore testing are pending.
- Status reads the archive to verify hashes. Benchmark a PostgreSQL-backed catalog and incremental checks before large-scale collection. Long-running collection, token renewal, cross-process rate limiting and disk monitoring are pending.
- All later roadmap items remain open, including the actual risk engine, simulation, trading dashboard, installation automation, Windows launcher and market-session stability tests. No unresolved test failure in the delivered slice.

## Second increment · Calendar and data reconciliation

Imported five reviewed dates from NSE notices into a versioned offline calendar. The dates are explicit. Each result links the circular and any applicable normal hours. Calendar edits invalidate the pinned digest until reviewed. `verify-session` reconciles each existing capture's raw FYERS rows with Parquet and checks the expected minute grid. Missing edges, interior gaps, out-of-session observations, unknown dates, conflicting versions and incomplete writes prevent the two-index check from passing. Existing format-1 captures can be audited in place. [NSE March sessions](https://nsearchives.nseindia.com/content/circulars/MSD73126.pdf) · [Holiday list](https://nsearchives.nseindia.com/content/circulars/CMTR71775.pdf) · [Sunday budget session](https://nsearchives.nseindia.com/content/circulars/CMTR72349.pdf) · [Normal hours](https://betanseapi.nseindia.com/static/market-data/market-timings)

**Tests on 3 December 2026.** All 19 automated tests passed on Windows, including seven calendar/reconciliation tests. The local command `python -m trading verify-session 2026-03-09` returned exit 1 with both captures missing and an expected 375 minutes per index. This is the outstanding acceptance result. `status` returned exit 0 for an intact, empty archive and reported `NO TRADE`. Both FYERS environment variables were absent. The authenticated requests were paused before transmission. No provider session, execution or profitability result was inferred from test fixtures.

## Third increment · Public contract inventory

On 3 December 2026 the application downloaded the genuine public FYERS NSE derivatives CSV. The unmodified file is 15,790,524 bytes with 85,696 source rows. Scoped records carry provider update date 2 December. NIFTY had 2,112 CE and 2,128 PE across 18 expiries, with lot size 65. BANKNIFTY had 1,349 CE and 1,349 PE across 6 expiries, with lot size 30. These counts and lot sizes apply only to this snapshot. Strike, tick, lot, expiry, underlying, option type and identifier consistency were checked for the included contracts. The historical membership of either option chain remains unverified. [FYERS master format](https://fyers.in/api-docs/v3/api/market-information/symbol-master/symbol-master-file/)

- Capture ID `1fad2b918ce0ff0579fb1e0792387c03e3027ebd4fe520103dd68521af393c99`
- Original CSV SHA-256 `4a124eb4eeb6e8b14cc54faefe05c09501c83b27201e42d7573fa9fe0197dd5d`
- `fetch-contracts` and an independent offline `verify-contracts` invocation both returned exit 0. PowerShell's `Get-FileHash` reproduced the raw digest. All **23 tests passed** after adding the inventory regressions. Four unmodified rows from this public file support repeatable parser tests.
- The master is a reference file. It cannot establish past liquidity, available option history, quotes, actual intraday tradability, or fill quality. The source archive is local and currently requires manual backup.

## Exact next task

**Verify one documented expired option contract through FYERS.** From the authenticated PowerShell session, use the read-only expired-F&O API to check entitlement and record the actual fields, date coverage and missing values for that contract. The underlying-index session gate for 9 March 2026 has passed.

## FYERS authentication milestone · 3 December 2026

The existing app completed the FYERS v3 browser authorization and code exchange. A real GET request to the FYERS profile endpoint returned a successful provider response with the expected profile field. The sign-in window set the two process-scoped environment variables consumed by the collector. Only a non-sensitive completion marker was written to the ignored `var/auth` directory. Profile verification establishes token validity at the time of the request. Historical access, the nominated session and option-data entitlements remain separate open checks.

The first run stopped before sending the profile request because .NET's default header parser rejected the FYERS authorization syntax. The helper now validates header characters and preserves the provider's wire format. The second run passed the live check. The offline regression suite covers URL generation, callback matching, state and duplicate parameter rejection, and the read-only profile header.

### Follow-up on the NIFTY history request

The signed-in operator reported HTTP 403 for 9 March 2026. The original collector discarded the error body, so the exact FYERS application code for that request is unknown. The updated collector reads a bounded error response and reports the HTTP status and a numeric FYERS error code when available. It excludes raw messages and headers from the diagnostic. All 27 tests passed in the project virtual environment. The offline session check still returned exit 1 for two missing captures and reported `NO TRADE`. The next action is one retry in the signed-in PowerShell window to identify the provider code or capture valid data. The agent process has no FYERS token.

The signed-in retry returned an unclassified 403. A separate credential-free comparison request from the project interpreter to the same symbol, resolution and date at 08:45:06 UTC on 3 December 2026 returned HTTP 403, media type `text/plain`, and CF-Ray `a6414b18999eb155-BLR`. There was no JSON error code or Cloudflare challenge header on that comparison. Its Ray ID belongs solely to that request. The cause of the signed-in denial is still undetermined. The next action is provider investigation of this trace and the app's history access. Resume authenticated capture after FYERS identifies the correction.

The collector now includes the UTC time, bounded response classification and validated correlation metadata on unclassified denials. All 28 tests passed in the project virtual environment. The two-index session gate returned exit 1 and entries remain disabled.

**FYERS authentication retry, 3 December 2026.** Confirmed the workspace uses the FYERS-only collector and removed the two stale bytecode files from the temporary provider trial. All 28 project tests passed. A fresh Windows PowerShell 5.1 sign-in completed the code exchange and the real read-only profile check. The verified credentials are process-scoped to that sign-in window. Historical candle access remains an independent open gate following the earlier 403.

### FYERS SDK history collector, 3 December 2026

`fetch-history` now calls the official synchronous Python method `FyersModel.history(data=...)` using `fyers-apiv3==3.3.0`. A response hook preserves the original HTTP 200 body before SDK JSON parsing. The collector applies a 15-second network timeout, rejects redirects, bounds response size and retains the existing sanitized HTTP diagnostics. The SDK and its dependencies are pinned in `requirements.lock`. [FYERS historical data](https://fyers.in/api-docs/v3/api/market-data/historical-data)

All 31 automated tests passed in the project virtual environment, and `pip check` found no broken requirements. Offline tests used the installed SDK with fixtures at its network boundary and verified the prepared request, byte-for-byte archival, quarantine, interrupted reads, size limits, redirects and HTTP denials. The SDK's aiohttp dependency emitted a Python deprecation warning. The 9 March 2026 session check returned exit 1 because both index captures are missing. The workstation reported `NO TRADE`.

The next task is one NIFTY history request for 9 March 2026 from the authenticated PowerShell window. This development process lacked the required credential pair for a live SDK request. If the request succeeds, inspect the minute check before fetching BANKNIFTY and verifying the session. If it returns another unclassified 403, give FYERS support the sanitized diagnostic from that specific request.

### First verified two-index session, 3 December 2026

An independent `verify-session 2026-03-09` run under the capture owner's Windows account exited 0. Each capture contains 375 minute starts from 09:15 through 15:29 IST. Every raw OHLCV row matched its Parquet row, with zero missing or unexpected minutes and zero archive issues.

| Underlying | Verified capture ID |
|---|---|
| NIFTY | `1abd4816fe2cefadad7a99813158baa61b9400dc4f3116cde28a62faba851906` |
| BANKNIFTY | `d425d92b7d45bf0fedc1819bf2e8f06dc18e7e4b796c3ce988110867508ce42d` |

All 31 regression tests passed. The SDK dependency emitted its previously recorded deprecation warning. Stage 1 continues with expired-option data verification. Entries remain disabled.
