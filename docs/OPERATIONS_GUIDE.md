# Daily Operations, Security, Backup & Troubleshooting Guide

For a manually closed position, disputed quantity or emergency latch, use the [December 18 incident and recovery procedure](INCIDENT_2026-12-18.md).


## 1. Installation (Windows)

From the repository root in PowerShell:

```powershell
.\scripts\Install-TradingApp.ps1
```

This creates `.venv`, installs pinned dependencies from `requirements.lock`, initializes the local PostgreSQL 18.7 cluster if needed, runs migrations, and executes `python -m trading doctor`.

## 2. Configuration & Credential Management

Copy `.env.example` to `.env` in the repository root and populate your local values. `.env` is ignored by Git and is loaded automatically on startup by both the Python application (`trading/__init__.py`) and the Windows PowerShell launchers (`scripts/Import-DotEnv.ps1`), regardless of your current working directory. The project FYERS pair overrides inherited values. Other explicit process settings retain precedence (for example, setting `$env:PGDATABASE = 'trading_catalog_test'` for PostgreSQL integration tests). **Never commit `.env` or real secrets to Git.**

- **FYERS (Market Data Only — Non-Trading App)**: Run `.\scripts\Connect-Fyers.ps1` in your private PowerShell session. It reads `FYERS_APP_ID`, `FYERS_APP_SECRET`, and `FYERS_REDIRECT_URL` from `.env` (or prompts if absent), completes browser OAuth, and writes the verified pair to the process and the ignored project .env via atomic replacement. Keep that file private. Removing either value disables file-based authentication. The running client checks for changes between polls and retains its existing quota counter.
- **MegaBull (Paper Trading Only)**: Generate a monthly API key in your MegaBull profile (`trade.megabull.in`) and store it in `.env` as `MEGABULL_API_KEY` (or set `$env:MEGABULL_API_KEY` in your PowerShell session).
- **Telegram Supervision Bot (Optional)**:
  1. Keep `TELEGRAM_BOT_TOKEN` private in `.env` (never paste it into AI chats or commit `.env` to Git).
  2. Send `/start` to your bot in a Telegram private chat, then run:
     ```powershell
     .\.venv\Scripts\python.exe -m trading telegram-setup
     ```
  3. Copy the returned `chat_id` into `TELEGRAM_CHAT_ID` and `allowed_user_id` into `TELEGRAM_ALLOWED_USER_ID` in `.env`, and set `TELEGRAM_ENABLED=true`.
  4. Verify connectivity safely (no open market required, zero trades, zero portfolio changes):
     ```powershell
     .\.venv\Scripts\python.exe -m trading telegram-test
     ```
  5. Launch normally via `.\scripts\Start-TradingApp.ps1` — Telegram long polling and alerts start and stop automatically with the application.
- **Credential Rotation**: FYERS access tokens expire daily; re-run `Connect-Fyers.ps1` before market open. MegaBull keys rotate monthly in the MegaBull profile portal.

## 2A. Telegram Commands, Alerts, Safeguards & Limitations

- **Supported Commands**: `/start`, `/status`, `/market`, `/strategy`, `/positions`, `/pnl`, `/trades`, `/risk`, `/research` (read-only), `/report` (read-only), `/pause`, `/resume`, `/emergency`, `/help`, plus `/confirm <CODE>` and `/cancel`.
- **Security & Safeguards**: Accepts commands only from the configured private `TELEGRAM_CHAT_ID` and `TELEGRAM_ALLOWED_USER_ID` (rejects groups/channels, duplicate `update_id`s, and commands older than 120s). `/pause`, `/resume`, and `/emergency` require single-use `/confirm <CODE>` within 60 seconds. `/emergency` disables new entries and requests cancellation of the tracked pending paper entry; it does **not** automatically liquidate an existing open position.
- **Automatic Notifications**: Startup, Market Opening/Closing transitions, deduplicated Strategy Conditions Met & Trade Rejections, Order Submitted / Rejected / Partial / Confirmed Entry & Confirmed Exit, FYERS/MegaBull Connection Lost & Restored, Risk/Critical Interventions, and the End-of-Day Report with `eod_evidence_<date>.json` and `eod_trades_<date>.csv` attachments (clearly labelled `[PROVISIONAL]` if reconciliation is incomplete).
- **Known Limitations**: Runs locally via HTTPS long polling; if the Windows laptop powers off or loses internet completely, no offline alert can be sent by the same machine. Telegram is strictly best-effort and never blocks trading or risk enforcement.

## 3. One-Click Daily Launch

Double-click `scripts\Launch-TradingApp.bat` or run:

```powershell
.\scripts\Start-TradingApp.ps1
```

The launcher starts local PostgreSQL (`127.0.0.1:55439`) if stopped, runs `python -m trading doctor`, launches the local browser dashboard on `http://127.0.0.1:8765/`, and opens it automatically.

The dashboard now owns the autonomous session. Leave the console open. Launch once from the repository root. Shadow mode is the default and sends no paper orders. The optional Telegram supervisor and browser control the same runtime. A second owner exits even on a different port. The OS releases the lock on termination. Leave the lock file in place.

To start the same service without opening a browser, use the following command in place of the launcher. Ensure the local PostgreSQL service and environment are configured first.

```powershell
.\.venv\Scripts\python.exe -m trading run-session --live --mode shadow
```

The live flag selects the read-only FYERS feed. The command runs until interrupted. Adding `--ticks 1` limits it to one scheduled cycle, including idle or closing work where applicable. `--day` uses an isolated shadow checkpoint for archived index replay. Never use a short bounded run to supervise open paper exposure.

### Session checks in IST

| Regular session | Expected behavior |
| --- | --- |
| Before 09:00 and non-trading days | Heartbeat and provider monitoring, no strategy polling |
| 09:00 to 09:15 | Check disk, connectivity, prior state, contract master and paper reconciliation where configured. Intraday starts run the same checks. |
| 09:15 to 15:00 | Monitor existing risk first. Fetch completed one-minute history for both indices and current option books. The first completed minute becomes available after 09:16. |
| 15:00 to 15:15 | Block new entries and monitor existing exposure. |
| 15:15 to 15:30 | Cancel a tracked pending entry and request mandatory square-off of a confirmed open long. Verify the broker result. |
| From 15:30 | Reconcile, back up archives and configured PostgreSQL tables, and save `var/daily_report_YYYY-MM-DD.json`. Check the report status and backup digest. The loop stays up for the next session. |

The existing schedule handles reviewed holidays, special sessions and `var/config/nse_holidays.json`. Verify the schedule before new calendar years or exceptional sessions. Orders and fills are never guaranteed. Treat a missing or stale heartbeat (over 120 seconds), missing paper confirmations, an unresolved exit, a provisional report or a failed backup as an operational issue. Check MegaBull directly before clearing uncertainty. If the computer is offline, no local safety loop can run.

The overview and Telegram `/status` show the latest heartbeat and pre-market state. An active session means polling is scheduled. Entry permission requires separate checks. Pause and emergency stop block entries while position monitoring remains active. Resume cannot clear emergency or crash latches. Mode changes require a flat local account and invalidate preflight. Verify the paper account before clearing an intervention. Restarting with unexplained exposure requires manual reconciliation. The runtime never reconstructs an order from a symbol alone.

## 4. Operating Modes & Dashboard Sections

The local dashboard (`http://127.0.0.1:8765/`) exposes all 9 control & visibility panels:
1. **System Overview**: Operating mode (`offline`, `shadow`, `paper`), connectivity, policy summary, warnings.
2. **Market Intelligence**: NIFTY & BANKNIFTY 1/3/5/15/30m indicators, regimes, shock alerts, cross-index divergence.
3. **Strategy Laboratory**: Built-in strategies, parameters, Stage A/B qualification status.
4. **Paper Trading**: Active MegaBull position, submitted intents, completed trade history.
5. **Portfolio & Risk**: ₹50,000 capital baseline, daily P&L, drawdown, 3-trade daily limit, stop/intervention latches.
6. **Research Analytics**: Trigger offline discovery, backtesting, and Stage A checks against archived sessions.
7. **Data Centre**: Archive completeness, disk space health, FYERS & MegaBull connectivity.
8. **Audit & Logs**: Full decision explainability records, rejection reasons, daily reports, errors.
9. **Controls**: Switch between Shadow and Paper modes, Pause, Resume, Clear Crash/Intervention Latch, Emergency Shutdown.

## 5. Strategy Qualification & Anti-Overfitting Methodology

- **Stage A** requires full observed sessions, complete held-contract marks, at least 3 chronological folds and 20 out-of-sample trades, net expectancy of at least ₹15 per trade, at least half the folds profitable, and a t-statistic at least `1.65 + 0.5 × sqrt(2 × ln(trials))`. The current eleven trials include four option-confirmed variants and the optional ML challenger. Development profit factor must reach 1.15, drawdown must stay below ₹5,000 without a baseline breach, and parameter sensitivity must pass. The reserved final quarter must contain a trade and finish net positive. A completed holdout freezes the version even when it fails. Leave interrupted reservations locked for review.
- **Stage B** requires Stage A and at least 20 verified closed forward MegaBull trades for that strategy version, realized net expectancy of at least ₹10, profit factor at least 1.15, t-statistic at least 1.65 and drawdown below ₹5,000. The runtime derives this status from the reconciled journal and ledger on restart, after closes and before entry. A failed assessment suspends further entries. The immutable Stage A report in the registry remains separate.

### Reading the controls

The launcher starts in Shadow. Run one instance and use its dashboard at `http://127.0.0.1:8765/`. Keep Shadow selected for collection. Reopening the dashboard in a browser does not change the mode of an existing process. Avoid restarting during a session. Confirm flat paper orders and positions before stopping. A crash involving an open or pending position requires operator reconciliation.

The Strategy Lab shows session research counts and the last persisted experiment separately. Expand the metrics for per-check results, criteria, rejection counts, forward results and current entry barriers. Each signal can have multiple rejected contract alternatives. A hypothetical selection cannot count as a simulated qualification trade or a broker fill. Compare the current coverage in Research with the sessions used by the experiment. Readiness remains blocked while startup verification is pending. `doctor` reports core launch health separately from qualification storage and degraded components.

FYERS history is requested from the open on each poll. It can recover completed underlying candles after an interruption. Only a fresh verified book within the same minute can complete a missing option receipt. A successful quote with missing current evidence is shown as degraded or stale. Renew invalid FYERS credentials through `scripts/Connect-Fyers.ps1`. A renewed MegaBull key requires a controlled restart after confirming account state. Never paste credentials into incident reports.

MegaBull health reads retry transient transport and server failures up to three attempts. HTTP 429 imposes a read cooldown. Temporary mapping failure schedules a recheck after two minutes. Schema, identity and host failures require inspection and an explicit recheck. The application never retries an ambiguous order submission. Review `provider_operations.events` in the audit API or daily report for operation, error category, available status code, attempts and recovery time. Durations measure the interval between probes. They cannot establish the exact start and end of a provider outage.

PostgreSQL downtime leaves decisions queued in the local checkpoint until a successful tick commits them. Keep the checkpoint and database together. Backups now include local risk state and existing daily reports. Restore into a separate empty directory and an isolated database. Verify all evidence and broker state before considering any mode change.

### Collect and inspect Stage A evidence

Start `.\scripts\Start-TradingApp.ps1` by 09:00 IST in the archive owner's Windows account. Verify the dashboard shows Shadow, a current FYERS quote and a fresh heartbeat. The FYERS data client uses verified Windows certificate roots when the operator has not configured a custom CA bundle. Check the contract master before open. Leave the process running through the 15:30 report and backup.

**Research Analytics** shows verified receipt minutes by date, including the minutes still ahead during an open session. For a regular day the 09:15 candle first becomes available at 09:16. The final required candle starts at 15:14 and its book must be observed during 15:15. Expect 360 verified minutes. The scheduler normally polls three seconds into the minute and can collect a fresh pair on one retry. A missing minute cannot be reconstructed from later history or raw chain files.

The dashboard schedules observed-only assessments at startup and after the square-off observation, with an end-of-day fallback. PostgreSQL stores assessment results. A holdout reservation survives interruption and a completed report freezes its strategy version. Review registry errors before acting on a missing report. The **Audit & Logs** panel shows measured provider outages and the subset overlapping the Paper entry window. The EOD JSON includes the intervals, observation gaps and hypothetical outcomes.

Use `.\.venv\Scripts\python.exe -m trading replay-paired-research` to inspect incomplete sessions without changing the registry. The replay restarts indicator history at gaps. Hypothetical selections are individual signal studies, can overlap, and carry gross price changes only when the same verified contract has continuous sufficient bid depth. Follow-up depth can track up to six unique missing symbols per polling pass after exit and candidate reads, subject to time and remaining FYERS quota. Missing exit evidence leaves the result unresolved. Paper performance and Stage B use the broker ledger.

1. Run shadow continuously before open through close. The application captures the public FYERS derivatives master under `var/contracts` and paired observations under `var/live`. Keep both protected. The [FYERS history timestamp](https://support.fyers.in/portal/en/kb/articles/does-the-timestamp-in-the-history-api-for-each-candle-indicate-its-start-time) identifies a candle start. Only completed, consecutive session minutes enter the rolling history. Higher timeframes align to 09:15 IST. The archive records when both the book and index data were available.
2. Each required minute through 15:15 must have both indices and valid CE and PE bids, asks and quantities. When chain quantities are absent, the collector requests the nearest call and put depth per index. Coverage can be lost when strikes change. A held contract missing a usable bid invalidates qualification. A normal session needs 360 paired observations through square-off. Partial days, chain-only files, daily option prices and LTP snapshots cannot supply this evidence.
3. Use **Research Analytics** while the application owns the session. With the service stopped, run `.\.venv\Scripts\python.exe -m trading qualify-strategy mtf_momentum_v1` from the repository root. Review `coverage`, `failed_checks`, `criteria`, `walk_forward` and `missing_option_marks`. The optional BSM discovery comparison can never supply a Stage A report. Do not adjust strategy parameters to obtain a passing result.
4. The existing PostgreSQL `trading_audit.strategy_registry` stores each assessment by strategy ID and version. A completed holdout freezes the version's report. Startup verifies registry lifecycle, parameters, policy and evidence. A formal Stage A pass also requires a matching observed replay. Missing or unverifiable reports leave the strategy unqualified. A passing assessment still needs current checks, verified lot size and expiry, an exact [MegaBull instrument-list match](https://github.com/vikranth094/Megabull_Paper_Trading_API_INDIA#step-1--download-all-instruments), a reconciled account and the existing risk and liquidity screens. Never substitute a FYERS symbol or token for a paper instrument token.

### Market-session acceptance still required

Shadow records FYERS evidence independently of MegaBull. Switching to Paper schedules a fresh account reconciliation and instrument check on the next eligible session cycle. The dashboard shows current pre-market blockers above a collapsed warning history. A passed pre-market check still requires an eligible strategy and the per-entry checks.

Read the current pre-market status and its timestamp before consulting historical warnings. During startup, the FYERS master may still be loading. Check the session date in IST and the verified contract count. An unavailable master prevents verified option books. Paper then checks MegaBull orders, positions, reconciliation and mapping. An overdue read or failed verification keeps entries blocked. Recent transitions and the reason for rechecking are in the local runtime checkpoint. The database control snapshot updates on decision ticks. Restarting requires fresh verification.

Paper reads the instrument URL from the authenticated endpoint and downloads that exact file without credentials. Accepted filenames on the verified S3 host are `Instrument.csv`, `Instrument-prod.csv` and `Instrument-default.csv`. HTTP 503 and network interruptions get up to three attempts in the background. Exhausted transient mapping reads automatically recheck after a two-minute cooldown on an eligible cycle. Account and master failures retry on subsequent eligible cycles. A recovered connectivity probe alone cannot restore Paper readiness. **Re-check Provider Connectivity** explicitly discards the cached mapping and requests fresh verification. Its response reports provider status separately from pre-market verification. For API HTTP 401, verify the monthly key and restart the application after replacing it. An identity or duplicate-token error requires checking the indicated CSV record against the current FYERS derivatives master before rechecking. Never clear uncertainty without reconciling the account. [MegaBull OpenAPI](https://megabull.in/api/megabull-openapi.json)

Use shadow first. Check fresh heartbeats at open and through close, actual FYERS history and depth permissions, credential rotation, observation counts, duplicate-launch refusal, controls from both interfaces, zero submissions, EOD report status and a verified backup. Check the date and receipt times in IST. Confirm the day has no unresolved positions or orders in MegaBull. Select Paper to test operationally verified candidates. Stage A determines which subsequent entries count toward Stage B. Validate actual paper order acknowledgements, fills, cancellations, square-off and reconciliation separately when eligible.

## 6. Approved Risk Policy (Non-Overridable)

- Starting capital baseline: **₹50,000** (`BUY CE` / `BUY PE` long options only)
- Maximum planned risk per trade is **₹1,500 (3%)** including brokerage, taxes and slippage
- Aggregate open risk is capped at **₹1,500**
- Daily maximum loss is **₹3,000 (6%)** (halts new entries for the day)
- Maximum operating drawdown from baseline is **₹7,500 (15%)** (disables entries and requires explicit operator intervention)
- Max simultaneous open positions: **1**
- Max completed trades per day: **3**
- Minimum net reward-to-risk: **2:1**
- Overnight positions: **Prohibited** (mandatory intraday square-off window starting `15:15 IST`)

The selector buys at most one whole contract lot. A ₹1,500 planned loss needs ₹3,000 net potential reward. A ₹600 planned loss needs ₹1,200. Losses, costs, cash, exposure, liquidity and drawdown may restrict the available budget further. Gaps and failed exits can exceed a planned loss. Keep the strategy-specific gross targets at 2.2× or 2.5×.

The operating drawdown ceiling of ₹7,500 is separate from the unchanged Stage A and B performance tests, which require drawdown strictly below ₹5,000. With no other constraints, daily net losses of ₹1,500, ₹2,000 and ₹2,500 leave room for at most ₹1,500, ₹1,000 and ₹500 of planned risk respectively. Once the daily stop is triggered, it stays latched for that IST session. A baseline intervention survives rollover.

### Explicit Paper selection

Start one process in Shadow. Open `http://127.0.0.1:8765/`, select **9. Controls** and click **Set Paper Mode** while flat. Verify Paper on the overview and inspect the new pre-market checks. A mode change invalidates any old authorization to use the previous preflight. A successful control response alone cannot permit entry.

Paper mode automatically considers verified experimental candidates. A Stage A pass assigns future entries to the qualified forward cohort. Check the registry status and operating checks separately. After an uncertain restart with a tracked paper position, select Paper to resume reconciliation and exit monitoring. The crash latch continues to block entries. At 15:30 IST, check reconciliation, the report, the backup and the closing assessment supplement in Audit & Logs. Shadow remains the default launch mode.

### Reading qualification progress

Use **Strategy Lab**, Telegram `/research` or `.\.venv\Scripts\python.exe -m trading research-status` while the local dashboard runs on port 8765. Each reads the same session decisions, verified archive inventory and read-only registry and ledger snapshot. No command starts a new assessment. The inventory shows its scan time. A changed minute, archive directory or trading date invalidates the cache, with a 60-second maximum between scans on request. An unavailable archive or registry cannot establish progress. The hypothetical selection count is independent of the count of forward trades. The mathematical grid uses verified lot sizes and the configured cost model. It makes no claim about actual liquidity or performance.

After updating, start in Shadow. The next scheduled assessment refreshes unfrozen candidates. A previous-policy assessment is stale. A reserved or completed holdout remains locked. Investigate any conflicting digest or missing input before considering Paper. Earlier candidate reports are preserved under `var/qualification_history` and included in backups. See [the comparison and next-session checks](FINAL_RISK_2026-12-16.md).

## 7. Backup, Recovery, Updates & Rollback

- **Create full verified backup** (market archives + PostgreSQL state):
  ```powershell
  .\.venv\Scripts\python.exe -m trading backup-system var\backups\manual_backup_01
  ```
- **Verify and restore a backup**:
  ```powershell
  .\.venv\Scripts\python.exe -m trading restore-system var\backups\manual_backup_01 <backup_sha256> var\restored_var
  ```
- **Safe Update & Rollback**:
  ```powershell
  .\scripts\Update-Rollback.ps1 -Action backup -Tag v1
  .\scripts\Update-Rollback.ps1 -Action rollback -Tag v1
  ```
- **Crash Recovery**: If the application closes unexpectedly while a paper position or pending intent exists, `TradingRuntime` sets `crash_uncertain = True` on restart and blocks new entries. Reconcile MegaBull orders/positions and clear the latch from the dashboard Controls tab (or `clear_crash_and_intervention`) only after confirming account state.

## 8. Troubleshooting

- Run `.\.venv\Scripts\python.exe -m trading doctor` to pinpoint missing dependencies, PostgreSQL issues, disk space warnings, or archive integrity errors.
- If FYERS returns HTTP 403 (`-8`, `-15`, `-16`, `-17`), re-authenticate via `.\scripts\Connect-Fyers.ps1`.
- If `python -m trading discover-strategies --allow-bsm-proxy` or `qualify-strategy` reports `INSUFFICIENT DATA` or `REJECTED`, this is expected behavior whenever archived history lacks verified executable option quotes or sufficient statistical evidence.
