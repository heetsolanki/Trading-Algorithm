# Daily Operations, Security, Backup & Troubleshooting Guide

## 1. Installation (Windows)

From the repository root in PowerShell:

```powershell
.\scripts\Install-TradingApp.ps1
```

This creates `.venv`, installs pinned dependencies from `requirements.lock`, initializes the local PostgreSQL 18.7 cluster if needed, runs migrations, and executes `python -m trading doctor`.

## 2. Configuration & Credential Management

Copy `.env.example` to `.env` in the repository root and populate your local values. `.env` is ignored by Git and is loaded automatically on startup by both the Python application (`trading/__init__.py`) and the Windows PowerShell launchers (`scripts/Import-DotEnv.ps1`), regardless of your current working directory. **Explicit process environment variables always take precedence over `.env` values** (for example, setting `$env:PGDATABASE = 'trading_catalog_test'` for PostgreSQL integration tests). **Never commit `.env` or real secrets to Git.**

- **FYERS (Market Data Only — Non-Trading App)**: Run `.\scripts\Connect-Fyers.ps1` in your private PowerShell session. It reads `FYERS_APP_ID`, `FYERS_APP_SECRET`, and `FYERS_REDIRECT_URL` from `.env` (or prompts if absent), completes browser OAuth, and sets process-scoped `FYERS_ACCESS_TOKEN`.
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
- **Credential Rotation**: FYERS access tokens expire daily; re-run `Connect-Fyers.ps1` (and update `FYERS_ACCESS_TOKEN` in `.env` if persisted) before market open. MegaBull keys rotate monthly in the MegaBull profile portal.

## 2A. Telegram Commands, Alerts, Safeguards & Limitations

- **Supported Commands**: `/start`, `/status`, `/market`, `/strategy`, `/positions`, `/pnl`, `/trades`, `/risk`, `/research` (read-only), `/report` (read-only), `/pause`, `/resume`, `/emergency`, `/help`, plus `/confirm <CODE>` and `/cancel`.
- **Security & Safeguards**: Accepts commands only from the configured private `TELEGRAM_CHAT_ID` and `TELEGRAM_ALLOWED_USER_ID` (rejects groups/channels, duplicate `update_id`s, and commands older than 120s). `/pause`, `/resume`, and `/emergency` require single-use `/confirm <CODE>` within 60 seconds. `/emergency` disables new entries and cancels pending orders; it does **not** automatically liquidate an existing open position.
- **Automatic Notifications**: Startup, Market Opening/Closing transitions, deduplicated Strategy Conditions Met & Trade Rejections, Order Submitted / Rejected / Partial / Confirmed Entry & Confirmed Exit, FYERS/MegaBull Connection Lost & Restored, Risk/Critical Interventions, and the End-of-Day Report with `eod_evidence_<date>.json` and `eod_trades_<date>.csv` attachments (clearly labelled `[PROVISIONAL]` if reconciliation is incomplete).
- **Known Limitations**: Runs locally via HTTPS long polling; if the Windows laptop powers off or loses internet completely, no offline alert can be sent by the same machine. Telegram is strictly best-effort and never blocks trading or risk enforcement.

## 3. One-Click Daily Launch

Double-click `scripts\Launch-TradingApp.bat` or run:

```powershell
.\scripts\Start-TradingApp.ps1
```

The launcher starts local PostgreSQL (`127.0.0.1:55439`) if stopped, runs `python -m trading doctor`, launches the local browser dashboard on `http://127.0.0.1:8765/`, and opens it automatically.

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
