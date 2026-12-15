# Daily Operations, Security, Backup & Troubleshooting Guide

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

- **Stage A (Paper-Entry Eligible)** requires: observed option execution data (disclosed BSM proxies are automatically blocked from Stage A), chronological walk-forward folds (`>= 3`), out-of-sample trade sample (`>= 20`), positive net expectancy after realistic NSE brokerage/STT/GST/stamp/slippage, multiple-testing adjusted t-statistic, parameter sensitivity stability, max drawdown `< ₹5,000`, and positive untouched holdout performance.
- **Stage B (Paper-Qualified)** requires verified MegaBull forward paper trades (`>= 20`), positive realized net expectancy, profit factor `>= 1.15`, and controlled drawdown.

### Collect and inspect Stage A evidence

Start `.\scripts\Start-TradingApp.ps1` by 09:00 IST in the archive owner's Windows account. Verify the dashboard shows Shadow, a current FYERS quote and a fresh heartbeat. The FYERS data client uses verified Windows certificate roots when the operator has not configured a custom CA bundle. Check the contract master before open. Leave the process running through the 15:30 report and backup.

**Research Analytics** shows verified receipt minutes by date, including the minutes still ahead during an open session. For a regular day the 09:15 candle first becomes available at 09:16. The final required candle starts at 15:14 and its book must be observed during 15:15. Expect 360 verified minutes. The scheduler normally polls three seconds into the minute and can collect a fresh pair on one retry. A missing minute cannot be reconstructed from later history or raw chain files.

The dashboard schedules observed-only assessments at startup and after the square-off observation, with an end-of-day fallback. PostgreSQL stores assessment results. A holdout reservation survives interruption and a completed report freezes its strategy version. Review registry errors before acting on a missing report. The **Audit & Logs** panel shows measured provider outages and the subset overlapping the Paper entry window. The EOD JSON includes the intervals, observation gaps and hypothetical outcomes.

Use `.\.venv\Scripts\python.exe -m trading replay-paired-research` to inspect incomplete sessions without changing the registry. The replay restarts indicator history at gaps. Hypothetical selections are individual signal studies, can overlap, and carry gross price changes only when the same verified contract has continuous sufficient bid depth. A follow-up depth request can track one missing selected symbol per minute for exit evidence alone. Missing exit evidence leaves the result unresolved. Paper performance and Stage B use the broker ledger.

1. Run shadow continuously before open through close. The application captures the public FYERS derivatives master under `var/contracts` and paired observations under `var/live`. Keep both protected. The [FYERS history timestamp](https://support.fyers.in/portal/en/kb/articles/does-the-timestamp-in-the-history-api-for-each-candle-indicate-its-start-time) identifies a candle start. Only completed, consecutive session minutes enter the rolling history. Higher timeframes align to 09:15 IST. The archive records when both the book and index data were available.
2. Each required minute through 15:15 must have both indices and valid CE and PE bids, asks and quantities. When chain quantities are absent, the collector requests the nearest call and put depth per index. Coverage can be lost when strikes change. A held contract missing a usable bid invalidates qualification. A normal session needs 360 paired observations through square-off. Partial days, chain-only files, daily option prices and LTP snapshots cannot supply this evidence.
3. Use **Research Analytics** while the application owns the session. With the service stopped, run `.\.venv\Scripts\python.exe -m trading qualify-strategy mtf_momentum_v1` from the repository root. Review `coverage`, `failed_checks`, `criteria`, `walk_forward` and `missing_option_marks`. The optional BSM discovery comparison can never supply a Stage A report. Do not adjust strategy parameters to obtain a passing result.
4. The existing PostgreSQL `trading_audit.strategy_registry` stores each assessment by strategy ID and version. A completed holdout freezes the version's report. Startup checks the registry lifecycle, parameters, digest and observed replay before allowing paper consideration. Missing or unverifiable reports leave the strategy unqualified. A passing assessment still needs current checks, verified lot size and expiry, an exact [MegaBull instrument-list match](https://github.com/vikranth094/Megabull_Paper_Trading_API_INDIA#step-1--download-all-instruments), a reconciled account and the existing risk and liquidity screens. Never substitute a FYERS symbol or token for a paper instrument token.

### Market-session acceptance still required

Shadow records FYERS evidence independently of MegaBull. Switching to Paper schedules a fresh account reconciliation and instrument check on the next eligible session cycle. The dashboard shows current pre-market blockers above a collapsed warning history. A passed pre-market check still requires an eligible strategy and the per-entry checks.

Paper reads the instrument URL from the authenticated endpoint and downloads that exact file without credentials. Accepted filenames on the verified S3 host are `Instrument.csv`, `Instrument-prod.csv` and `Instrument-default.csv`. HTTP 503 and network interruptions get up to three attempts in the background. After exhaustion, use **Re-check Provider Connectivity** to start a fresh check. For API HTTP 401, verify the monthly key and restart the application after replacing it. An identity or duplicate-token error requires checking the indicated CSV record against the current FYERS derivatives master. [MegaBull OpenAPI](https://megabull.in/api/megabull-openapi.json)

Use shadow first. Check fresh heartbeats at open and through close, actual FYERS history and depth permissions, credential rotation, observation counts, duplicate-launch refusal, controls from both interfaces, zero submissions, EOD report status and a verified backup. Check the date and receipt times in IST. Confirm the day has no unresolved positions or orders in MegaBull. Keep paper disabled until qualification and operational requirements are met. Validate actual paper order acknowledgements, fills, cancellations, square-off and reconciliation separately when eligible.

## 6. Approved Risk Policy (Non-Overridable)

- Starting capital baseline: **₹50,000** (`BUY CE` / `BUY PE` long options only)
- Max planned risk per trade: **₹500** (including statutory charges & slippage)
- Daily maximum loss: **₹1,000** (halts new entries for the day)
- Maximum baseline drawdown: **₹5,000** (disables entries and requires explicit operator intervention)
- Max simultaneous open positions: **1**
- Max completed trades per day: **3**
- Minimum net reward-to-risk: **2:1**
- Overnight positions: **Prohibited** (mandatory intraday square-off window starting `15:15 IST`)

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
