# Development status

## December 17, 2026 · Experimental paper execution

Paper authorization, the eight registered variants, independent simulation accounts and the revised qualification schedule are documented in [the experimental paper implementation report](docs/EXPERIMENTAL_PAPER.md). The December 16 and 17 sessions each supplied 360 verified paired minutes. Formal validation remains in progress. All 270 tests passed across the isolated and read-only archive runs. Broker responses for order submissions and fills were simulated. Market-hours paper acceptance is outstanding.


**14 December 2026 | Autonomous session integration verified offline | Market-session acceptance pending | No strategy authorized by this work**

The earlier Stage 1 completion statement below describes the previous module-level assessment. Inspection found eight integration gaps across startup, qualification retrieval, option evidence, scheduling, runtime ownership, credential refresh, market data and pre-market enforcement.

- The Windows launcher and continuous `run-session --live` now enter the same local dashboard service. A workspace lock excludes duplicate owners. The scheduler uses the existing IST calendar, startup checks, intraday polling, mandatory square-off, reconciliation, reporting and backup. Shadow is the default. Pause, resume and emergency controls share the session with Telegram. Replay uses a temporary checkpoint.
- Project FYERS credentials take precedence over inherited values. Successful browser sign-in updates the ignored .env. Refresh keeps the quota counter. The application never requests a FYERS trade.
- Completed one-minute history replaces LTP-derived bars. Warm-up uses the current session, up to the existing 240-minute window. Gaps, stale or incomplete observations, missing valid books and unverified paper instruments block entry. Higher timeframes align to the session open. The controller preserves risk counters and entry-minute protection on restart and requires reconciliation after uncertain execution.
- Paired observations link the index candles, executable book snapshots and the verified same-day FYERS contract master. Both qualification interfaces use this archive. The PostgreSQL strategy registry stores failed assessments as well as eligible ones. Startup verifies identity, version, parameters, lifecycle, checksums and observed replay. Proxy discovery results cannot authorize paper orders. Missing held-option marks fail the evidence gate. Development metrics and sensitivity exclude holdout dates.
- The fixed INR 50,000 baseline, strategy definitions, approved parameters and risk thresholds remain unchanged. Paper orders require a current verified strategy, preflight, a matching MegaBull instrument, liquidity, policy checks and broker reconciliation. The application has no real-money execution path.

**Evidence and verification**

- The inspected local feed contained six standalone option-chain files from one minute on 14 December. They had bid and ask prices without displayed quantities. The paired archive reader found zero complete eligible sessions. The historical March index sessions and isolated historical option prices cannot supply the missing books. No performance conclusion follows.
- The local PostgreSQL-enabled suite discovered 201 tests. 186 passed and 15 protected-data checks were skipped in that run. All 15 then passed separately against the read-only observed catalog. Tests included scheduler transitions, dashboard HTTP controls, Telegram confirmation, isolated order and credential fixtures, archive alignment and tamper rejection, registry persistence and EOD backup. No production orders, bot messages or credential changes were made.
- A read-only CLI replay of the genuine 9 March 2026 index session evaluated 375 minutes and completed zero trades. Its report remained provisional without paper-account reconciliation. Windows PowerShell parsed all four touched scripts and an isolated launcher probe verified credential precedence, diagnostics and dashboard invocation with the Python command mocked.

**Remaining acceptance work**

Run the [shadow acceptance checklist](docs/OPERATIONS_GUIDE.md) across actual sessions. Verify history freshness, live API permissions, quota use, depth availability, contract matching, Telegram delivery and controls, heartbeat continuity, closing reconciliation and backup restoration. Chain depth fallback samples the nearest CE and PE per index. A strike change can leave a previously held contract without a fresh mark. Receipt timestamps establish local availability. Exchange publication latency remains unverified. Refresh the holiday calendar before unsupported dates. Collect complete paired sessions and inspect failed checks before any Stage A decision. Genuine passing Stage A registration, paper fills, square-off and Stage B remain unverified in market conditions. Keep paper entries disabled until the required gates pass.

---

**12 December 2026 · Stage 1 software complete (including optional Telegram remote supervision) · Transitioning to Stage 2/3 practical validation · Paper entries gated on Stage A qualification**

### Telegram Bot Supervision & EOD Reporting Integration, 12 December 2026

Implemented optional local HTTPS long-polling Telegram supervision and machine-readable EOD reporting without altering core trading strategies, risk limits, qualification gates, or execution semantics:

- **Telegram Client & Secure Command Supervisor (`trading/telegram.py`)**: Long-polling `requests.Session()` integration (`TELEGRAM_ENABLED`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `TELEGRAM_ALLOWED_USER_ID`), strict private-chat/user authorization, duplicate `update_id` & stale-command rejection, 60-second two-step confirmation for `/pause`, `/resume`, and `/emergency`, all 14 approved commands (`/start`, `/status`, `/market`, `/strategy`, `/positions`, `/pnl`, `/trades`, `/risk`, `/research`, `/report`, `/pause`, `/resume`, `/emergency`, `/help`), bounded critical/routine notification queues with `429 Retry-After` and exponential backoff, credential redaction, and `telegram-setup` / `telegram-test` CLI commands.
- **Event Notifications & EOD Evidence (`trading/reporting.py`, `trading/runtime.py`, `trading/execution.py`, `trading/dashboard.py`)**: Startup, market open/close, deduplicated strategy conditions & rejections, confirmed entry/exit & pending/rejected/partial order alerts, FYERS/MegaBull connection loss/restoration, risk intervention alerts, and reconciled-aware EOD reports (`[FINAL RECONCILED]` vs `[PROVISIONAL]`) with `eod_evidence_<date>.json` and `eod_trades_<date>.csv` attachments. Starts and stops automatically with `.\scripts\Start-TradingApp.ps1`.
- **Limitation**: Live Telegram bot polling against a real BotFather token requires the operator's local `.env` configuration (`telegram-setup` + `telegram-test`); automated tests verified the full workflow against mocked Telegram Bot API responses.

---

### End-to-End Integration & Safety Review, 11 December 2026

Completed a full audit of the codebase against [PROJECT_REQUIREMENTS.md](PROJECT_REQUIREMENTS.md) and Codex's existing foundation:

- **Completed Software Development (Stage 1 Delivered)**: All 20 logical architecture components are implemented and integrated: FYERS historical/live read-only adapters (`history.py`, `live_data.py`), NSE calendar & schedule validation (`calendar.py`, `schedule.py`), Parquet/DuckDB/PostgreSQL storage (`archive.py`, `replay.py`, `catalog.py`, migrations 001–008), Market Intelligence & BSM Options Analytics (`indicators.py`, `options_analytics.py`), NSE statutory cost model (`costs.py`), long-option strategies & chronological ML challenger (`strategies.py`, `discovery.py`), chronological backtester & Stage A/B validation (`backtester.py`, `validation.py`, `holdout.py`, `qualification.py`), opportunity scoring & decision explainability (`opportunity.py`), ₹50,000/₹1,500 risk policy & ledger (`policy.py`, `portfolio.py`), isolated MegaBull paper execution & reconciliation (`megabull.py`, `execution.py`), autonomous session controller (`runtime.py`), full backup/restore & diagnostics (`backup.py`, `recovery.py`, `doctor.py`), 9-section local browser dashboard (`dashboard.py`, `static/index.html`), Windows installation/launch/rollback scripts (`scripts/`), and handover documentation (`docs/`).
- **Safeguards Verified & Hardened**:
  - `TradingRuntime(mode="paper")` strictly blocks all paper orders (`no_stage_a_eligible_strategies`) unless a strategy has an explicit `stage_a_eligible=True` report backed by `observed_option_data=True` (`register_qualified_strategy` rejects `DISCLOSED_BSM_ESTIMATE_NOT_OBSERVED` and proxy option chains).
  - `backtester.py` never silently substitutes BSM prices when an observed `option_series` has missing bars, and `opportunity.py` rejects `is_proxy=True` option chains.
  - `execution.py` checks `filledQty` before marking fills `COMPLETE`, enforces idempotent `intent_id` duplicate-order prevention, prohibits short positions, and routes strictly to `api.megabull.in` (no live brokerage endpoints exist).
- **Distinction Between Software Readiness and Trading Qualification**:
  - **Software complete**: Every module, CLI command, dashboard route, risk check, and PostgreSQL migration runs and passes automated tests.
  - **Strategy qualification & live trading readiness**: All strategies currently remain `candidate` (`stage_a_eligible: false`, `INSUFFICIENT DATA`). The 7 archived March 2026 index sessions provide index prices only; historical executable bid/ask option depth is unavailable in the archive, and zero live MegaBull executions have been recorded.

### Remaining Blockers & Exact User Steps to Begin Practical Validation

The system is ready to transition from software development to **Stage 2/3 Practical Validation (Live Shadow Mode & Option-Chain Data Collection)**. Because FYERS and MegaBull credentials and live market sessions are external to this environment, your action is required for the following steps:

1. **Authenticate FYERS (Read-Only Market Data) in PowerShell**:
   ```powershell
   .\scripts\Connect-Fyers.ps1
   ```
   Sign in via browser with your existing FYERS Non-Trading App and paste the redirected URL at the masked prompt to set `FYERS_APP_ID` and `FYERS_ACCESS_TOKEN`.
2. **Set MegaBull Paper API Key (Read-Only Check First, Then Paper Execution)**:
   ```powershell
   $paperKey = Read-Host 'MegaBull paper API key' -AsSecureString
   $env:MEGABULL_API_KEY = [System.Net.NetworkCredential]::new('', $paperKey).Password
   .\.venv\Scripts\python.exe -m trading megabull-readonly
   ```
3. **Verify System Health & Launch Local Dashboard**:
   ```powershell
   .\scripts\Start-TradingApp.ps1
   ```
   Confirm `python -m trading doctor` passes with PostgreSQL running (`127.0.0.1:55439`, `PGDATABASE=trading_catalog`) and inspect the dashboard at `http://127.0.0.1:8765/`.
4. **Run Stage 3 Controlled Shadow Sessions (Zero Orders Placed)**:
   During live NSE hours (`09:15–15:30 IST`), run shadow-mode polling to verify live FYERS quotes, option-chain snapshots, freshness, shock gating, and explainable signals without submitting orders:
   ```powershell
   .\.venv\Scripts\python.exe -m trading run-session --mode shadow --live --ticks 30 --interval-seconds 60
   ```
   Archived snapshots in `var/live/` and `var/history/` accumulate genuine observed option chains and index sessions needed for genuine **Stage A** backtesting and statistical qualification.
5. **Advance to Stage 4 Controlled Paper Only After Genuine Stage A Pass**:
   Once sufficient observed option-chain sessions are archived and a strategy passes `qualify-strategy` with `stage_a_eligible: true` (real observed option data, walk-forward + holdout pass), register it and run `run-session --mode paper --live` to verify MegaBull fills, costs, exits, and daily reconciliation.

---

### Autonomous Platform Completion, 11 December 2026

Completed the remaining core software architecture, quantitative engines, paper execution pipeline, local dashboard, Windows deployment tooling, and documentation:

- **Schedule & Calendar (`trading/schedule.py`)**: General NSE F&O session schedule, 2025/2026 holiday calendar, special-session support, intraday entry cutoff (`15:00 IST`), and mandatory square-off window (`15:15 IST`), preserving `trading/calendar.py` pinned digests untouched.
- **Market Intelligence Engine (`trading/indicators.py`)**: Multi-timeframe aggregation (`1, 3, 5, 15, 30` min), EMA/SMA/RSI/ATR/Bollinger/realized volatility, market regime classifier (`trending_up`, `trending_down`, `range_bound`, `high_volatility`, `low_volatility`, `unstable_transitional`), NIFTY/BANKNIFTY cross-index correlation & divergence, timeframe agreement/uncertainty scoring, and shock/staleness/spread gating.
- **Options Analytics Engine (`trading/options_analytics.py`)**: Pure-Python Black-Scholes-Merton pricing, safeguarded implied-volatility inversion, analytical Greeks (`delta`, `gamma`, `theta`, `vega`), provider-vs-internal residual comparison, and full option-chain analytics (ATM straddle, implied move, PCR, OI change, IV skew, spread/depth liquidity screening).
- **Cost Model, Strategies, Backtester & Discovery (`trading/costs.py`, `trading/strategies.py`, `trading/backtester.py`, `trading/discovery.py`)**: Realistic NSE F&O statutory charges (brokerage, STT, exchange txn, SEBI, IPFT, stamp duty, 18% GST) + half-spread/conservative slippage; approved long-option strategies (`mtf_momentum_v1`, `vol_expansion_v1`, `mean_reversion_v1`, `cross_index_div_v1`, and chronological L2 `ml_logistic_v1` challenger); chronological event-driven backtester enforcing ₹50,000 capital, ₹1,500 planned risk, 1:2+ net R:R, max 1 position, max 3 trades/day, daily loss stop, baseline drawdown halt, and mandatory intraday square-off; strategy diversity matrix.
- **Statistical Validation & Qualification (`trading/validation.py`)**: Chronological walk-forward splits, untouched holdout gate, parameter sensitivity, multiple-testing t-stat adjustment, and honest Stage A / Stage B qualification (`INSUFFICIENT DATA` / `REJECTED` whenever observed option quotes or OOS sample sizes are lacking). Running `discover-strategies --allow-bsm-proxy` and `qualify-strategy mtf_momentum_v1 --allow-bsm-proxy` on the 7 March 2026 sessions demonstrated full pipeline execution while honestly retaining `stage_a_eligible: false` (`INSUFFICIENT DATA`) because historical executable option quotes are absent and OOS trade count (6) is below the predeclared minimum (20).
- **Opportunity Scoring & MegaBull Paper Execution (`trading/opportunity.py`, `trading/execution.py`)**: Cross-index opportunity scoring, risk-budgeted strike selection, full Section 20 decision explainability logs, isolated `api.megabull.in` REST client (`POST /api/order/buysell`, `PUT /api/order/buysell/{id}`, `PUT /api/order/bulk/cancel`, `GET /api/order/my`, `GET /api/position/my`, `GET /api/user/my`), idempotent `intent_id` duplicate-order prevention, exit manager, and post-trade review.
- **Live Data, Autonomous Runtime, Migration 008 & Backup/Recovery (`trading/live_data.py`, `trading/runtime.py`, `trading/migrations/008_autonomous_platform.sql`, `trading/backup.py`, `trading/doctor.py`)**: Read-only FYERS v3 live quotes/depth/option-chain client with 4/s & 45/min & 4500/day rate-limit guards, `TradingRuntime` pre-market/market-hours/post-market controller with crash-uncertainty detection, full archive + PostgreSQL backup/restore with SHA-256 verification, and `python -m trading doctor`.
- **Local Browser Dashboard, Windows Launcher & Handover Docs (`trading/dashboard.py`, `trading/static/index.html`, `scripts/Install-TradingApp.ps1`, `scripts/Start-TradingApp.ps1`, `scripts/Launch-TradingApp.bat`, `scripts/Update-Rollback.ps1`, `.env.example`, `docs/ARCHITECTURE.md`, `docs/OPERATIONS_GUIDE.md`)**: 9-section local web UI on `127.0.0.1:8765`, one-click Windows startup, update/rollback tooling, and full handover documentation.

### Remaining External Acceptance Gates (Requires User Credentials & Live Market Hours)

- Live FYERS credentials (`.\scripts\Connect-Fyers.ps1`) and MegaBull paper API key (`$env:MEGABULL_API_KEY`) are external user-supplied secrets unavailable to the offline agent environment.
- Advancing from Stage 1/2 software completion through **Stage 3 (Shadow)**, **Stage 4 (Controlled Paper)**, **Stage 5 (Full Paper)**, and **Stage 6 (Final Evaluation)** requires running live market sessions with authenticated FYERS & MegaBull sessions and collecting sufficient verified option-chain / paper-trade evidence to pass Stage A and Stage B qualification gates.

---

### Previous Milestone · Dated one-lot risk evidence, 11 December 2026

`offline-decision --inspect-lot` now links the two reviewed March 9 calls to their pinned March 6 NSE contract terms. It reports the earlier lot size and instrument identity separately from decision-time evidence. Ordinary index replays retain their version 1 output. Selecting a lot produces a version 2 decision that includes the evidence result in its digest.

The internal adapter accepts same-session contract terms, an executable ask with sufficient displayed quantity, planned stop and target bids, and whole-lot charges and incremental slippage for each leg. The quote, plan, contract and quantity must agree. Quotes must be observed at the cutoff because an executable lifetime has yet to be verified. Each cost receipt must apply to the session and be available by the time of the plan. Only complete evidence reaches the existing one-lot policy calculation. Fixtures exercised the ₹1,500 planned-loss boundary, the 2:1 net reward/risk minimum, missing and late costs, crossed or stale quotes, inadequate depth, contract expiry and session restrictions.

Both genuine noon inspections returned `INSUFFICIENT DATA` and `NO TRADE`. Their prior terms reproduced from the original March 6 file. The available archive establishes no decision-time executable option book, priced exit plan or supported leg costs. The positive sizing path has software-fixture evidence only. The ₹50,000 baseline remains in force.

All 166 distinct tests passed across 151 standard/PostgreSQL checks and 15 protected development-archive checks. The NIFTY noon decision digest was `c0c80b5cc490f048b0cbadf8fbe39062e1859d4ea3022738971169b9804082c3`. The dependency check passed.

### Overall progress estimate, 11 December 2026

Estimated implementation and verification progress across the full project is **about 33%**, with **about 67% remaining**. This planning estimate gives equal weight to the 13 final acceptance criteria in section 29 of `PROJECT_REQUIREMENTS.md` and assigns partial credit for demonstrated work. The master plan provides no effort weights. The percentage measures coverage of deliverables and does not predict calendar time or trading performance.

| Partial credit per criterion | Criteria and evidence |
|---|---|
| 75% each (2) | Historical data integration and risk-control testing. Pinned sessions reproduce from the archive and the risk ledger has regression coverage. Executable option data, broker reconciliation and verified exits remain open. |
| 50% each (4) | Module implementation, integration/testing, backup/recovery and documentation. The offline workflow is integrated and documented, and replay receipts have a restore path. Full-system integration, recovery drills and handover remain open. |
| 25% each (3) | MegaBull paper execution, backtesting and qualification. The read-only adapter, chronological scorer and qualification checks work on their supported inputs. Verified executions, cost-aware option backtests and independent strategy evidence remain open. |
| 0% each (4) | Windows launcher, local dashboard, controlled market-session testing and independent operation. Their acceptance demonstrations are outstanding. |

The partial credits total 4.25 out of 13. None of the six deployment stages has completed acceptance. The system remains in Stage 1 with the ₹50,000 baseline and trading entries disabled.

### Paired-session candidate-family comparison

Commit `2a115ff` fixed the protocol before running the new comparison on an already inspected software fixture. The protocol binds the family and its existing report digests. It preserves all three variants and both sampling rules. Each evaluation date contributes one paired NIFTY/BANKNIFTY difference against each reference. Both indices receive equal weight within a session, and the two sessions receive equal weight across dates regardless of row count. Missing or altered source results fail the digest check.

The report digest is `1ae5fe966b4a61229bbae94d659ac9c82e0cb4b0d2dc79e34b49897939abf018`. The two fixture dates provide no independent market evidence. The report records an unknown independent-session count and `INSUFFICIENT INDEPENDENT EVIDENCE`. No candidate was selected.

Verification passed 160 distinct tests across 146 standard/PostgreSQL checks and 14 read-only March archive regressions. Fraction arithmetic reproduced every session contrast and family mean from the retained scores. The dependency check passed, and the read-only catalog showed zero holdout declarations.

### Candidate versions and research exposure, 11 December 2026

The read-only `experiment-attempts` inventory groups recorded candidate versions by declared research-row digest and identifies shared dated replay IDs across versions. It lists failed and unfinished attempts, reports with no attempt, and completions that reproduced the same report. A missing row digest is visible as unknown. The inventory checks report integrity and that each completed attempt links to its own specification.

The owner catalog contains one recorded version of `index_return_sign_v1` on the March research rows and one report predating attempt tracking. It has zero recorded attempts and zero final holdout declarations. The sensitivity and regime fixtures did not add market experiments. Recorded versions alone cannot establish how many independent hypotheses were tried or whether unrecorded trials occurred.

During verification, Windows again denied a directory rename in a temporary index-capture test. Index capture now retries only publication of the same finished receipt for Windows access-denied and sharing/lock errors, with at most three waits totaling 350 milliseconds. Continued denial leaves the staged bytes and manifest intact and raises the error. The identity of the process responsible for the observed denial is unknown.

All 157 distinct tests passed across 143 standard/PostgreSQL tests and 14 read-only March archive checks. The 19 history tests also passed separately, including temporary denial, persistent denial and unrelated permission errors. The environment passed `pip check`.

### Forecast errors by anchor-time volatility, 11 December 2026

The offline decision rule labels each fixture anchor using adjacent windows of 15 completed returns for the same index. The regime report keeps the original fitted forecasts, both references and both sampling schedules. Each of the 24 comparisons retains all four groups, including empty groups with null errors. Prefix replay reproduced every label visible at the cutoff. The independent checks also reproduced the prediction digests in each group and reconciled their errors with the family report.

All eight eligible anchors per index in the first evaluation session lacked the 31 closes required to classify volatility. In the second, NIFTY had 35 expanding, 13 contracting and 15 warmup anchors. BANKNIFTY had 24 expanding, 24 contracting and 15 warmup anchors. Both had zero unchanged anchors. These are software-fixture counts. The regime report digest is `7482c7dac243de89fcc925e847d34c8a1f839040f553cebf273c96cc06aa3ab7`.

The owner's read-only catalog showed zero holdout declarations. The ₹50,000 capital policy and `NO TRADE` decision still apply. FYERS volume and OI discrepancies, execution-quality evidence, and authenticated MegaBull reconciliation remain open.

Verification passed all 154 distinct tests across 140 standard/PostgreSQL checks and 14 read-only archive regressions. The dependency check passed.

### Index return-sign parameter sensitivity, 11 December 2026

Commit `39843d2` froze the three minimum sign-group sample sizes (1, 3 and 5), parent rule, software input digest, and expanding-session evaluation before scoring. The experiment uses two indices across three fixture sessions, with the first session reserved for training. Every variant sees identical features, matured outcomes and references. The original March candidate still requires one earlier observation in a sign group.

The report digest is `2cf3a3202ccff10e8353e0326fba472d8fd78ca520e5a7696f1e75238e253e1e`. All 24 comparisons are retained in `tests/fixtures/index_sensitivity_scores_v1.csv`. Independent fraction arithmetic reproduced the fitted forecasts, cutoffs, fallback counts, and all three errors directly from the fixture closes. These comparisons test software behavior. They establish neither market performance nor a preferred parameter. The genuine holdout remains unopened.

All 152 distinct tests passed, including 138 standard/PostgreSQL checks and 14 read-only March archive regressions. The dependency check passed.

### Recorded development attempts, 11 December 2026

`index-experiment --record` commits the specification and attempt ID before evaluation can read the development archive. Migration 007 links a completed attempt and its report in one transaction. An unsuccessful run retains its phase and a retry receives a new ID. An interruption can leave the original attempt open. The holdout registry and the attempt registry check for overlapping dates in both directions, including dates from failed attempts.

The owner's read-only `experiment-attempts` check found one existing March report and zero linked attempts. Its original digest is preserved. Earlier or unrecorded research activity cannot be reconstructed from this inventory. Fixtures in disposable databases exercise completion, duplicate results, evaluation and recording failures, interruption, report rollback and holdout date conflicts.

The final verification passed 149 distinct tests, comprising 135 standard/PostgreSQL tests and 14 read-only checks against the inspected development archive. A previous test run hit Windows access denied while renaming a temporary alignment fixture. The full rerun passed without code changes. The dependency check passed.

### Chronological index holdout scorer, 11 December 2026

The single-use evaluator now has a fixture-tested scorer for the registered return-sign rule. It takes the sign-group forecasts and prior mean used in the final development fold. For the March candidate these were fitted through 12 March and evaluated on 13 March. All seven March dates remain development evidence. The scorer keeps the fit fixed across subsequent fixture sessions.

The scorer requires both index identities at every scheduled minute, checks the training and observation cutoffs, and derives features and mature 60-minute outcomes from closes. Per index and session it records the candidate, prior-mean and zero-return errors on overlapping and disjoint anchors. Fixture tests cover late price changes, missing or reordered bars, unknown calendar dates, early cutoffs, unseen signs and a session too short for a mature outcome. A disposable PostgreSQL catalog verified the completed result digest and rejected a second read.

The scorer accepts explicitly marked software fixtures. Genuine input provenance, independently reviewed cash-session coverage and a predeclared statistical acceptance rule remain outstanding. No genuine holdout was allocated or opened. Execution-quality evidence, Stage A eligibility and forward paper validation remain outstanding. The ₹50,000 baseline and entry restrictions apply.

All 147 distinct tests passed across 133 standard/PostgreSQL checks and 14 read-only development-archive checks. Both stored March reference-fold digests reproduced after sharing the reference-error calculation with the scorer. The environment passed `pip check`.

### Final holdout isolation and access, 10 December 2026

Migration 006 and the metadata-only declaration command freeze the candidate versions, their completed development experiments, one inclusive date interval, a sealed dataset digest, the metric, reference and acceptance rule. A group of candidates shares one declaration and one evaluation. The same candidate version cannot receive another final holdout. Development registration rejects reserved dates, and declarations reject inspected March dates, intersecting registered development dates and overlapping holdout intervals.

The evaluator interface commits the access record before calling the loader, verifies the sealed bytes against the declaration, and stores the result only when every candidate is represented. An ordinary error leaves a failed record. Interruption can leave a started record. Both prevent another attempt. These checks govern the application workflow. Unrecorded inspection outside the application, completeness of a genuine dataset and the statistical adequacy of the proposed rule require separate evidence.

The owner's read-only `holdout-status` returned zero declarations. Tests used metadata and sealed software fixtures in disposable databases. No genuine final holdout was selected, opened or scored. The existing candidate remains ineligible for paper entry.

All 141 distinct tests passed across 127 standard/PostgreSQL tests and 14 protected development-archive checks. Tests covered both directions of date conflicts, concurrent claims, partial results, a changed dataset, interruption and a modified candidate report. The last case prevented the data loader from running. The environment passed `pip check`.

### Qualification evidence review, 10 December 2026

The user added the read-only experiment lookup, development qualification assessment and safety tests. Review found the CLI routed qualification requests to the general status report and the walk-forward result described chronology without checking the recorded split. The command now dispatches directly, verifies the stored report and checks the six evaluation folds against the registered dates, replay IDs, prior training cutoffs, cumulative training counts and reference scores.

The March return-sign candidate beat both references in 0 of 12 index/session comparisons across 3,600 overlapping rows and 3 of 12 across 60 non-overlapping rows. The assessment digest is `979e55ebbd630dcddf7bbc9f6db7d32bac6144207b23bfafee470961ce308bf0`. Its status is `candidate`. Independent holdout, executable option costs and forward paper evidence remain missing. Both qualification flags are false.

All 136 distinct tests passed across 122 standard/PostgreSQL tests and 14 protected-archive checks. The CLI assessment matched a fresh replay of the seven registered development sessions. The tests also rejected altered split dates, replay IDs, training cutoffs and malformed scores. The environment passed `pip check`.

Migration 005 preserves each versioned development assessment and its unmet gates under the source experiment ID. Two writes of the March assessment produced exactly one row in the local catalog. A separate read-only history query verified its digest and both false qualification flags. Recording is optional. Looking up an assessment or its history leaves older databases untouched.

### Persistent strategy experiment registry, 9 December 2026

Migration 004 adds PostgreSQL persistence for completed development experiments. The registry retains the full experiment specification, pinned research input digest, reference forecasts, all walk-forward folds and their corresponding digests. Repeated registration of an identical report does not create duplicate records.

The registered return-sign experiment was executed twice against the seven pinned March 2026 development sessions. Both executions produced the same experiment digest:

`0dad6f271eaef8f92593db469038ab6f3acc289ac0acb7035d1a652ed27ac689`

The first execution created the record; the second reused it.

The candidate outperformed both reference forecasts in zero of 12 overlapping index/session evaluations and three of 12 non-overlapping evaluations. The experiment contains 3,600 overlapping evaluation rows and 60 non-overlapping evaluation rows. The candidate has not demonstrated sufficient predictive advantage and remains unqualified. All unfavorable results are retained. No retrospective parameter optimization was performed.

All 122 distinct tests passed across 108 standard/PostgreSQL tests and 14 protected-archive tests. Archive reconciliation matched all 16 registered index receipts, with no missing, changed or uncataloged receipts and no archive issues.

The system remains in Stage 1 development. Entries remain disabled and the decision remains NO TRADE. No profitability, executable option pricing or paper execution performance has been established.

The archive contains **16 FYERS index receipts covering 14 distinct index series** across 5, 6 and 9–13 March 2026. March 9 has two original option calls, four additional NIFTY weekly reference options and one BANKNIFTY future. Each covers 375 minutes. The original calls and future pass the NSE daily price checks. All four additional options disagree with the NSE last trade. For the original calls, minute volume units and final minute OI remain unresolved after the FYERS reply. A separate option capture covers 26 March 2025. Three March 9 NIFTY index receipts contain identical observations. One public FYERS contract-master snapshot contains 6,938 in-scope option listings. Verified historical bid/ask quotes and MegaBull paper executions: **0**. There is no performance or profitability estimate.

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

Research consumes versioned index replays and can now assemble timestamped features and realized outcomes. Candidate discovery and qualification remain open. A separate portfolio and risk manager will authorize paper intents against reconciled PostgreSQL state. Only the paper adapter will possess execution credentials.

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

- Authenticated index history covers seven trading days. Minute option candles cover seven contract-days. Two March 9 calls have price-verified index alignment. Executable spreads, point-in-time specifications across the universe and the order lifecycle still require independent evidence.
- Calendar coverage is limited to nine reviewed cash-market dates. Intraday halts, other special sessions, later amendments, derivatives session schedules and contract changes need independent sources. Calendar agreement verifies scheduled minute coverage only.
- Capture directories allow concurrent local writes and retain interrupted batches. Recovery of pending directories is manual. Archive-wide reconciliation detects loss of any registered index receipt. Loss of a receipt that was never registered requires a separate trusted inventory or backup to detect. Externally anchored history, deployment ACL review and automated backups remain pending.
- Full catalog reconciliation and single-receipt verification have a local baseline. Chronological replay has been timed for one, two and three sessions. Larger archives, peak resource use, scheduled monitoring, long-running collection, token renewal and cross-process rate limiting remain unverified.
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

## Current Stage 1 priorities and exact next task

The 8 December directive gives priority to an integrated offline decision workflow. The six deployment stages and their acceptance requirements still apply.

| Implementation priority | Current position |
|---|---|
| 1–2 · Data capabilities and offline decisions | The registered index research candidate now runs against completed bars and produces a timestamped decision with field restrictions, model and replay versions, risk outcome and an optional PostgreSQL receipt. |
| 3 · Central risk and portfolio | Transactional reconciliation, whole-lot risk checks, reservations, loss stops and March session-close exposure review are software-tested. The installed ledger has no account evidence. Actual exit scheduling/execution, broker cutoffs, operator recovery and strategy suspension remain open. |
| 4 · MegaBull feasibility | Read-only order/position capture and offline verification are software-tested. The first authenticated receipt is outstanding. Verify it offline and check identity, completeness, allocation, prices and costs before populating the ledger. Zero verified paper executions. |
| 5–6 · Discovery, qualification and analytics | The offline one-lot risk screen now checks dated contract, quote and leg-cost evidence. Both reviewed calls remain unpriced for execution. The next execution-data task is to establish a verifiable source for timestamped option bid, ask and available quantity and its historical availability. Pending that evidence, the next independent operations task is to extend the existing replay backup/restore drill to include its recorded offline decisions and verify their digests on restore. Genuine statistical qualification and holdout allocation remain deferred. |
| 7–9 · Integration, operations and acceptance | Scheduling, execution isolation, dashboard, Windows launch/recovery and full Stage 1 integration and acceptance remain open. |

**Deferred evidence**

| Evidence | Affected capability and condition for resuming |
|---|---|
| NIFTY weekly final trades | The operator reported HTTP 422. Offline inspection on 8 December found 0 of 4 five-second captures. The rejected field is unknown. Preserve the four conflicting minute receipts and the existing diagnostic. Revisit with field-specific FYERS evidence or independent dated trades before parity analysis. |
| Minute volume and final OI | The reported FYERS explanation does not reconcile these archived fields with NSE totals. They remain excluded from signals pending endpoint-specific evidence. |
| Historical quotes, costs and pricing conventions | Historical executable bid/ask prices and slippage are missing. Independent IV/Greeks require dated discount/carry inputs and verified valuation conventions. Index research can proceed. Net executable option opportunity remains unmeasured. |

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

### First verified expired-option capture, 4 December 2026

Implemented `probe-expired-option` and offline `verify-expired-option` for the documented March 2025 NIFTY 23,000 call. The probe uses one SDK historical-data request for 26 March. Original response bytes and request provenance are hashed and stored separately from index candles. The verifier reproduces the report from those bytes. It checks contract identity, resolution, schema, duplicate fields, timestamps, OHLCV, and scheduled minute coverage. The report retains provider column names and counts null OI and Greek values by field. [FYERS expired F&O data](https://fyers.in/api-docs/v3/api/market-data/expired-fo-data/get-expired-fo-data/)

All 35 automated tests passed. Offline tests exercised the installed SDK's prepared GET, capture and replay, tampering, partial and empty responses, null fields, invalid rows and the missing-credentials guard. The dependency's previously noted deprecation warning persists.

The authenticated operator obtained capture `b03a2ad352eaadedd0844b56a8426b60c283cead3d34846a1e7537d5cce74bb7`. A separate offline invocation under the capture owner's Windows account verified raw SHA-256 `36c8fd57c3a4dd59b882ea60ff121bc5d75c0bbe443a21cec9362178be773b7b` and reproduced the receipt with exit 0. FYERS returned schema version 1, with 375 one-minute candles starting at 09:15 through 15:29 IST. No missing or unexpected minutes were found. All six optional columns (open interest, implied volatility, delta, gamma, theta and vega) had zero nulls. FYERS marked Greek observations as of candle close. This establishes historical access for the sampled contract and date. Bid/ask, market depth, cross-date coverage and backtest eligibility remain unverified. Stage 1 is open and entries are disabled.

The exchange specified a 75-unit NIFTY market lot for this March 2025 expiry. The corrected transition schedule explicitly covers 27 March 2025. This lot size is dated exchange evidence, stored separately from the FYERS candle response. [NSE contract-size revision](https://nsearchives.nseindia.com/content/circulars/FAOP64625.pdf) · [NSE corrected transition schedule](https://nsearchives.nseindia.com/content/circulars/FAOP64672.pdf)

### Option Parquet verification, 4 December 2026

Created the v1 option Parquet projection from the verified FYERS raw capture. Its SHA-256 is `48388bf77b774ad3ad4cf92c1f05eed91de1468a415e8721493b9a250c642824`. All 375 rows, decimal fields, timestamps and provenance matched the expected projection when read back from disk. The file records both UTC minute start and earliest modeled availability at candle close. Actual publication or delivery delay is unknown. The projection handles this reviewed contract-day and schema.

All 35 automated tests passed after adding projection creation, idempotent re-verification, null preservation, decimal precision and tamper checks. A changed Parquet column failed verification even with a matching replacement checksum. Later stages remain closed.

### Dated NSE listings and FYERS cross-check, 4 December 2026

Downloaded the exchange's contract master and final F&O bhavcopy for 9 March 2026 and pinned their original compressed bytes. The contract master contains some rows with a 10 March start date. The verifier takes the dated daily-report rows as its membership evidence and checks identity, start date, expiry, strike, side and lot size against the master. It retains zero-transaction entries. [NSE master](https://nsearchives.nseindia.com/content/fo/NSE_FO_contract_09032026.csv.gz) · [NSE final bhavcopy](https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_20260309_F_0000.csv.zip)

| Underlying | NSE session records | With trades | Matched call | Expiry | Lot |
|---|---:|---:|---|---|---:|
| NIFTY | 2,082 | 1,172 | `NSE:NIFTY2631024000CE` | 10 March 2026 | 65 |
| BANKNIFTY | 1,084 | 493 | `NSE:BANKNIFTY26MAR56000CE` | 30 March 2026 | 30 |

The signed-in FYERS discovery run archived four responses. A separate offline replay of capture `4defbc35c59fb4b1eb23c6a709744b57162db0856119bd8b22af12a266464def` passed. The NIFTY expiry returned 498 option symbols, including all 252 in the NSE daily report for that expiry. BANKNIFTY returned 866, including all 342 for its sampled expiry. The 246 and 524 additional FYERS symbols respectively have no membership evidence from this session report.

All 3,166 dated NSE records were published in an NSE-only Parquet file and reconciled row by row with the exchange files. Parquet SHA-256 is `a7ff569d81c6e1d72cbdf9bdaf7a6bcae0774c7547eddbd1fd6f4602bacdaa68`. All 38 automated tests passed. Coverage includes wrong-day and future-start rejection, lot/strike and identity mismatches, malformed and duplicate discovery responses, the four SDK routes/calls, offline replay, tampering, and the dated projection. The existing SDK deprecation warning persists. Market-open eligibility, intraday option coverage, bid/ask spreads and execution quality are still unverified. Stage 1 remains in `NO TRADE`.

### Option and index minute alignment, 4 December 2026

Implemented `capture-option-session` and offline `verify-option-session` for the two 9 March calls. The collector revalidates the FYERS/NSE listing receipt and both index captures, preserves each option response separately, and reuses previous captures after an interruption. The verifier reports unpaired timestamps and nullable fields. A complete pair is joined by UTC minute start and written to versioned Parquet with both original capture IDs, raw hashes, the discovery ID and earliest modeled candle-close availability.

The signed-in shell obtained both FYERS option histories. A separate offline verification of the owner-protected files returned exit 0. Each pair contained 375 matched UTC minute starts, no missing or unexpected timestamps and zero nulls in the requested optional columns. FYERS reported candle-close Greeks. Raw-to-Parquet reconciliation passed for each option and paired projection.

| Call | Option capture ID | Paired Parquet SHA-256 |
|---|---|---|
| NIFTY 24,000 CE | `f928bb8522c857a85136bada76af7c6ea1d08f208411d1d48d291d89612ab2b3` | `82f727a2600ee23e8f6acb70a89c583247f2a9439d6c61323130a3da041096e0` |
| BANKNIFTY 56,000 CE | `e6500642badddddb0ccf44985f9e7e322b1f97997c3261f71f57b796b73714ca` | `e69fc62003ebae350280d9a4c3e740209b657751e9e0594a7356821fb702785b` |

### Independent session totals, 4 December 2026

`verify-option-day` rechecked the aligned captures and the NSE final bhavcopy. It returned exit 1. Both calls matched on open, high, low and last traded price. The following are original FYERS minute aggregates and NSE final values, with NSE traded contracts multiplied by the dated lot size.

| Call | FYERS summed quantity | NSE quantity | FYERS final minute OI | NSE final OI |
|---|---:|---:|---:|---:|
| NIFTY 24,000 CE | 340,900,583 | 340,900,560 | 4,941,690 | 4,390,815 |
| BANKNIFTY 56,000 CE | 2,281,375 | 2,281,350 | 387,990 | 386,700 |

Ten NIFTY and fifteen BANKNIFTY minute quantities were not multiples of the dated lot sizes. Neither option reached the exchange's final OI in any observed minute. The cause is unverified. The independent comparison preserves all source values and excludes the official closing price from the last-trade check. Actual arrival latency, bid/ask, executable spread and fill quality remain unverified.

All 42 automated tests passed, including resume after interrupted collection and provider denial, offline reproduction, tamper detection, null preservation, mismatched minute keys, dated volume units and last-price comparisons. The SDK deprecation warning persists. Stage 1 and `NO TRADE` remain in effect.

### FYERS daily-resolution cross-check, 4 December 2026

The signed-in shell acquired the two FYERS daily candles with OI via the official SDK. Each HTTP response and its request metadata have an independent immutable receipt. Separate offline verification returned `both_daily_observed=true`. FYERS daily open, high, low, official close, quantity and OI agreed exactly with the final NSE report for both calls. FYERS minute open, high, low and last trade also agreed with the corresponding exchange fields. Minute volume and final minute OI disagreed with both daily sources; `verify-daily-options` returned exit 1.

| Contract | Daily FYERS capture ID | Minute quantity minus daily | Final minute OI minus daily |
|---|---|---:|---:|
| NIFTY 24,000 CE | `c315aa95b72055d6867bd3e64b0cdd652b15e6a15fd1d15ccdc66409984ae0bc` | +23 | +550,875 |
| BANKNIFTY 56,000 CE | `b6cf351a67b37060947f8f14757d21b526628721fc0f8dae33eee0b968032b77` | +25 | +1,290 |

FYERS describes candle volume as traded quantity and provides OI per candle. The reviewed documentation does not specify a cutoff or revision process sufficient to explain these historical minute values. No daily values were redistributed across minutes. Keep the original series, separate price definitions and source hashes available for independent investigation. [FYERS expired-option fields](https://fyers.in/api-docs/v3/api/market-data/expired-fo-data/get-expired-fo-data/)

All 44 automated tests passed. The added tests cover SDK daily request parameters, one-row and Indian-date validation, null OI, offline replay, comparison with both close definitions and preservation of mismatches. Stage 1 remains open and the workstation remains in `NO TRADE` mode.

### Minute volume and OI evidence, 4 December 2026

Archived the 6 March NSE final F&O bhavcopy (SHA-256 `925bcb068f8edcce4752913f1ff1be9a1c3f522cfd2b923f06abc73cf64d4a28`). Instrument identities and lot sizes agree across both sessions. For both calls the March 6 final OI plus the March 9 published OI change equals the March 9 final OI. The opening FYERS minute exactly matches the March 6 final OI. [6 March exchange data](https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_20260306_F_0000.csv.zip) · [9 March exchange data](https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_20260309_F_0000.csv.zip)

| Call | Opening OI | Observed OI changes | Minutes between consecutive changes | Last changed candle start (IST) | Non-lot volumes |
|---|---:|---:|---|---|---:|
| NIFTY 24,000 CE | 587,665 | 125 | 123 intervals of 3 minutes, 1 of 4 | 15:29 | 10 |
| BANKNIFTY 56,000 CE | 66,870 | 124 | 2 intervals of 2 minutes, 117 of 3, 4 of 4 | 15:27 | 15 |

FYERS describes a three-minute update cadence for its live option-chain and market-depth APIs. The expired-option endpoint defines volume as traded quantity and supplies OI stored for the candle. The observed cadence is broadly consistent with the live description. The documentation reviewed does not establish the historical observation cutoff, publication time, corrections, or a conversion explaining non-lot quantities. NSE specifies timestamped intraday F&O market and OI feed products. No independent March 9 intraday records were obtained in this increment. [FYERS live OI guidance](https://fyers.in/community/t/option-chain-data/21655) · [FYERS expired-option fields](https://fyers.in/api-docs/v3/api/market-data/expired-fo-data/get-expired-fo-data/) · [NSE F&O snapshot specification](https://nsearchives.nseindia.com/web/mediaattachment/2026-01/Snapshot_15_FAO_v15_20260105111657.pdf) · [NSE historical trade data](https://betanseapi.nseindia.com/static/market-data/eod-historical-data-subscription)

`inspect-option-minutes` reproduced the discrepancies offline and returned exit 1. All 45 automated tests passed, including timestamped volume residues, exclusion of missing OI observations from cadence comparisons, and rejection of prior-session identity or OI-change mismatches. Minute volume and OI remain unqualified for replay; Stage 1 remains in `NO TRADE`.

#### Original FYERS support request (reply reviewed on 7 December)

We are reconciling expired NSE option candles from `GET /data/history/fno/expired/historical-data` for 9 March 2026, using resolutions `1` and `1D` with `include_oi=1`. All 375 minute timestamps are present for each option. Daily volume and OI agree with the NSE final bhavcopy.

1. How is the minute volume calculated, and what can produce quantities outside whole market lots? At the 09:15 IST candle start, `NSE:NIFTY2631024000CE` has 2,832,640 units (lot 65, remainder 5) and `NSE:BANKNIFTY26MAR56000CE` has 25,773 (lot 30, remainder 3). The minute sums exceed the daily values by 23 and 25 units respectively. Are adjustments or revisions included at either resolution?
2. Which OI snapshot and effective timestamp are assigned to each historical minute? The final NIFTY minute shows 4,941,690 against daily OI of 4,390,815, and BANKNIFTY shows 387,990 against 386,700. Both first-minute values match the prior exchange close. When does finalized OI become available, and can the historical minute OI be revised afterward?

### Offline index-price replay, 4 December 2026

Implemented `replay-index-prices` with DuckDB 2.0.1 and pinned it in the Windows runtime lock. The CLI reads checked index Parquet bytes, restricts inputs to index OHLC, and orders events by modeled candle-close time and symbol. Each result identifies the source receipts, raw and Parquet hashes, calendar version, chosen timeframe and cutoff. Duplicate equivalent receipts contribute one series. Archive integrity problems, conflicting versions, incomplete session grids or timestamps without a UTC offset stop replay.

The real 9 March archive returned zero events at 09:15:59.999999 IST and one event per index at 09:16:00. At 15:30 the counts across both indices were 750 one-minute, 250 three-minute, 150 five-minute, 50 fifteen-minute and 24 thirty-minute bars. The last complete thirty-minute bar ended at 15:15. Every run reported `NO TRADE`.

All 50 automated tests passed, and `pip check` found no broken dependencies. New tests check cutoff precision, offset conversion, deterministic ordering, exact decimal OHLC aggregation, source IDs, duplicate suppression, archive rejection, incomplete windows and invariance of earlier events after a future price change. The SDK's previous deprecation warning persists. Coverage is limited to one genuine index session. Session admission is retrospective and close-time availability is modeled. Strategy evaluation, fills, replay catalog persistence and PostgreSQL migration/recovery validation remain open.

### PostgreSQL index replay catalog, 4 December 2026

Added a checksummed schema migration, transactional index capture and replay registration, and a read-only verifier. A replay ID binds the calendar, cutoff, timeframe, replay format and both FYERS receipts and hashes. Verification loads those exact captures, reruns DuckDB, and compares the ordered event digest and count. Imports fail on conflicting evidence. The local PostgreSQL 18.7 instance uses Windows single sign-on and IPv4 loopback. Binaries, cluster data and the local dump are under ignored `var`.

The genuine 9 March 2026 replay through 15:30 IST produced 750 one-minute events. Two imports left two capture rows and one replay row. A PostgreSQL custom-format schema dump restored into a fresh database in one transaction. The verifier rebuilt the same 750 events using the restored catalog and original archive.

| Evidence | SHA-256 |
|---|---|
| Replay ID | `1efdb6b060ab1f28ba71cff0a6972a81af16a6c1eedcab625c7fbe56610150a6` |
| Ordered price events | `1bfe71ec44390cd3e92c827529f8b9c252f26bcd1438448b1838999e2ac81c40` |
| Local database dump | `7f5e0b9908dd998a4d058f3a52a9b4de0b6c422ecffb1470ba55846f7327abfb` |

All 54 tests passed with the PostgreSQL tests enabled. They exercised concurrent first imports, repeat imports, pinned capture deletion, altered event evidence, migration checksum rejection and transaction rollback after both DDL and data errors. The first rollback test placed its deliberately broken migration inside the market archive, which correctly rejected the unexpected file before reaching the database. Moving that fixture outside the archive exercised the intended database constraint failure. Dependency checks passed. The existing SDK dependency deprecation warning persists.

The restore drill covered the database catalog on this machine. Recovery after loss of the original market files, off-device backup and production database roles remain open. No operator action is required now. Review the FYERS reply when received. Minute option volume and OI remain unqualified, and Stage 1 remains in `NO TRADE`.

### Index replay and source-file recovery, 4 December 2026

Implemented `backup-index-replay` and `restore-index-replay`. A scoped logical export records one verified PostgreSQL replay and copies the four original evidence files for each of its two pinned FYERS index captures. The backup metadata SHA-256 binds the parameters, event digest and capture references. Each manifest also pins the request metadata. Restore verifies these bytes in a staging directory and reconciles the replay before publishing. An identical retry can finish or verify a previous restore. Existing nonmatching evidence causes an error.

| Genuine 9 March drill | Result |
|---|---|
| Backup directory | `var/index-replay-backup-20260309` |
| Backup metadata SHA-256 | `7e6bb37c29fa799a5932c49aac97cf8c618f4be3f476a784bbc9a350a4152151` |
| Fresh destination database and archive | `trading_recovery_20260309_ddcaf3172b`, `var/index-replay-restored-20260309` |
| Recovered data | Two capture rows, one replay row, 750 ordered OHLC events |
| Reproduced event SHA-256 | `1bfe71ec44390cd3e92c827529f8b9c252f26bcd1438448b1838999e2ac81c40` |

The restore process blocked Python file opens and directory enumeration under the original history root and recorded zero attempts. A separate retry reproduced the same digest. A missing raw response and an altered Parquet file in scratch copies each returned exit 2 before the destination archive was published. The real backup and original evidence were preserved.

All 56 automated tests passed with PostgreSQL integration enabled. New cases cover recovery into an empty database after moving the fixture source away, readback with the fixture backup also moved away, retry, exclusion of an unreferenced receipt, missing and altered versions of all four file types, an incorrect backup digest and preservation of a nonmatching destination. Dependency checks passed. The existing SDK dependency deprecation warning persists.

The database server was stopped after verification. No user action is needed. This drill covers one replay on one machine using the installed calendar, application and dependencies. Scheduled and off-device backups, full application recovery and production access controls remain open. Stage 1 remains in `NO TRADE`.

### Full index archive reconciliation, 4 December 2026

Added `reconcile-index-archive`. It compares every PostgreSQL index capture row from one read-only snapshot with the local receipts. Each intact receipt is checked against its original response, request metadata and Parquet. The shared archive reader also verifies provider, instrument and other provenance fields across the files. Equivalent observations are grouped by symbol, date and normalized candle hash. Distinct receipt IDs remain visible.

| Genuine March 9 archive | Result |
|---|---|
| Registered captures verified | 2 of 2, NIFTY and BANKNIFTY |
| Missing or changed registered captures | 0 |
| Additional intact receipts | 2 NIFTY receipts, each with 375 rows |
| Unreadable or incomplete entries | 0 |
| CLI exit | 1 for the two uncataloged receipts |

The additional receipt IDs are `d08ccd38f8ec3dfbe2e0a2813bb741ad1f146ca6a43fa2f450eb4c231bd89e6f` and `e21d43182a675a43c3d9a1eb9a57892508a635424dc78efb5eb50bb79ca1fe3c`. Both share normalized observations SHA-256 `7566545053af7732b6844798fdbd40013edf91e9ecd7f0bf42ab69e475a54d0a` with the pinned NIFTY capture. In a scratch copy that omitted the entire pinned NIFTY directory, the command correctly reported that exact ID missing, both equivalents uncataloged and BANKNIFTY matched. Both genuine checks used PostgreSQL with read-only transactions enforced.

All 59 tests passed with PostgreSQL integration enabled. Regression cases include receipt-level matching, loss of an archive root, divergent database metadata, damaged capture bytes, an interrupted capture, an empty uncataloged response, and files with recomputed checksums but inconsistent source or instrument metadata. Dependency checks passed. The existing SDK dependency deprecation warning persists. The local server was stopped after verification.

No user action is required. The audit covers local index receipts and reads the filesystem after taking its database snapshot. It does not establish completeness beyond recorded evidence or benchmark large-scale collection. FYERS option minute volume and OI remain unqualified. Stage 1 remains in `NO TRADE`.

### Individual index receipt registration, 4 December 2026

Added `register-index-capture` for one explicitly named receipt. It verifies raw and Parquet values, provenance, the reviewed session grid, and agreement among same-symbol, same-day receipts. Under the catalog write lock it checks existing same-session rows against the archive before inserting and reading back the selected capture. It can register either index independently.

Both additional genuine NIFTY receipts listed above were inserted. Each immediate retry returned `created=false`. Full reconciliation then returned exit 0 with four matched rows, zero uncataloged receipts, zero missing or changed receipts and no archive issues. The catalog still held one replay. Before and after registration, a fresh replay reproduced the same two pinned inputs, 750 ordered events and event SHA-256 `1bfe71ec44390cd3e92c827529f8b9c252f26bcd1438448b1838999e2ac81c40` under replay ID `1efdb6b060ab1f28ba71cff0a6972a81af16a6c1eedcab625c7fbe56610150a6`.

All 64 automated tests passed with PostgreSQL enabled. The new cases exercised digest validation, concurrent first registration and retries, rollback on disagreement with a cataloged peer, missing or corrupt evidence, conflicting observations, empty responses, incomplete session edges and preservation of the pinned replay. Dependency checks passed. The existing SDK dependency deprecation warning persists.

No user action is required. Coverage remains one genuine index session. Registration currently scans the local index archive. Large-scale scan cost and storage capacity monitoring remain open. Stage 1 remains in `NO TRADE` while the FYERS option minute volume and OI investigation is pending.

### Archive storage capacity, 4 December 2026

Added the offline `storage-report` command. It measures logical file bytes and queries the volume for each configured evidence root. It counts pending data, reports access errors and missing required capture or projection files, and preserves measurable subtotals when another path is unavailable. It performs no collection or cleanup.

| Market evidence | Files | File bytes |
|---|---:|---:|
| Index history | 16 | 166,298 |
| Contract master | 2 | 15,791,841 |
| Expired options and projections | 20 | 286,867 |
| Exchange listings, discovery and projections | 10 | 4,942,518 |
| **Total** | **48** | **21,187,524** |

At 17:17 IST the workspace volume reported 60,808,155,136 free bytes out of 104,856,547,328. Both genuine CLI runs returned exit 1. The development account could measure seven files totaling 20,694,364 bytes. The archive owner could measure 44 files totaling 5,342,541 bytes and received access errors on the contract master and the NSE listings projection. These two subtotals overlap. To reconstruct the table, the owner's subtotal was combined with only the two contract files (15,791,841 bytes) and the two projection files (53,142 bytes) measured by the development account. Independent PowerShell file counts and lengths agreed for all disjoint parts. Across the accessible portions there were no pending markers or missing required files reported.

All 68 automated tests passed with PostgreSQL integration enabled. New coverage includes exact counts, overlapping or missing roots, denied directory enumeration, links, volume query failures, pending bytes, and required files for observed and empty captures. Dependency checks passed. The existing SDK dependency deprecation warning persists. The test server was stopped after the run.

This baseline measures regular-file lengths on one workstation. Free space is a point-in-time sample. Single-identity coverage, physical allocation, scheduled monitoring and large-scale growth remain unverified. No operator action is required. Stage 1 remains in `NO TRADE`.

### Reconciliation and pinned replay benchmark, 4 December 2026

Ran `scripts/benchmark_index.py` at 21:50 IST against local PostgreSQL 18.7 using Windows sign-in and read-only transactions. The index archive held four verified receipts, 16 files and 166,298 bytes. The pinned March 9 replay covered NIFTY and BANKNIFTY, one minute per candle through 15:30 IST. Each operation ran in a fresh CLI process. PostgreSQL startup and the subsequent test suite were outside the timer. Each pair ran reconciliation before replay. OS and database caches were left in their normal state.

| End-to-end wall time (ms) | First | Five subsequent samples | Repeated median |
|---|---:|---|---:|
| Reconcile full index archive | 790.475 | 406.330, 401.212, 354.228, 343.431, 358.248 | 358.248 |
| Verify cataloged DuckDB replay | 659.154 | 524.549, 567.408, 463.978, 453.454, 469.384 | 469.384 |

| SHA-256 reproduced in every pair | Digest |
|---|---|
| Canonical reconciliation JSON | `999d43083d708ada084fa96a3d91d4729f250e91cb4507d5090e3859007599df` |
| Canonical replay receipt JSON | `a787360e8552930218ac1ec5aa650e71e3a128e7fc812a02d8683728687046cd` |
| Ordered 750 events | `1bfe71ec44390cd3e92c827529f8b9c252f26bcd1438448b1838999e2ac81c40` |

All 12 timed invocations succeeded. A separate run with an intentionally incorrect expected event digest exited 1 before reporting timings. All 68 automated tests passed with PostgreSQL enabled, and dependency checks passed. The existing SDK dependency deprecation warning persists. The server was stopped after testing. These timings apply to one small archive and include Python startup. Throughput on larger archives and live trading latency remain unmeasured.

**Operator action for the next session.** From the project root, use `.\scripts\Connect-Fyers.ps1` with the existing Non-Trading App. After profile verification succeeds, run `.\.venv\Scripts\python.exe -m trading fetch-history NIFTY 2026-03-06` in that same window. If it returns exit 0, run the corresponding `BANKNIFTY` command. The helper sets the two required variables in that PowerShell process. Keep credentials in the local masked prompts. No API request was sent during the preflight. The FYERS option volume and OI investigation remains separate and Stage 1 stays in `NO TRADE`.

### Second verified index session, 4 December 2026

The operator supplied the March 6 FYERS captures. Offline verification of both March 6 and March 9 returned exit 0. Every index-day had 375 scheduled minutes, zero missing or unexpected timestamps, and exact raw-to-Parquet agreement. The March 6 capture IDs are `22c178cf0f92eccb07ada4773231488ee05646233176b34106ed0569fe8b4949` for NIFTY and `3e7c3ff2603bcdc1cbed05366407f7b7fe21c91cbd4c9836df573815887940a4` for BANKNIFTY.

| Session | Replay ID at 15:30 IST | Ordered event SHA-256 |
|---|---|---|
| March 6 | `da9e2761837b7557e0f8250765548fd9609bef4dca81877be4edd7d10cd3c32f` | `df376a9f85452410c96698956c08c34423d131aecc27018a846b88016203e95c` |
| March 9 | `1efdb6b060ab1f28ba71cff0a6972a81af16a6c1eedcab625c7fbe56610150a6` | `1bfe71ec44390cd3e92c827529f8b9c252f26bcd1438448b1838999e2ac81c40` |

The March 6 insertion and repeat returned the same receipt. Read-only verification reproduced both replays. An independent calculation parsed the pinned original responses, reconstructed the one-minute OHLC events using decimal prices and candle-close availability, sorted by UTC availability and symbol, and matched both ordered digests. There were 750 unique symbol/minute events per day. The full catalog reconciled six captures and contained two replay rows. The March 9 digest matched the earlier benchmark.

All 68 automated tests passed with PostgreSQL enabled. Dependency checks passed. The existing SDK dependency deprecation warning persists. The local server was stopped after verification. No operator action is required. These checks establish reproducibility for two sessions. Strategy performance, executable prices and disputed option volume and OI remain unqualified. Stage 1 remains in `NO TRADE`.

### Chronological replay across March 6 and 9, 4 December 2026

Added `replay-catalog-sessions` to reproduce selected receipts in one read-only catalog snapshot and expose the events available through an inclusive cutoff. Both genuine receipts were supplied in reverse order. The output was chronological by availability time and symbol. A separate calculation reconstructed one-minute OHLC events directly from the four pinned FYERS responses, checked their raw checksums and compared the complete visible event list and both daily slice hashes at each cutoff.

| Cutoff (IST) | Visible events |
|---|---:|
| Friday 15:29:59.999999 | 748 |
| Friday 15:30:00 | 750 |
| Saturday and Sunday, each at noon | 750 |
| Monday 09:15:00 and 09:15:59.999999 | 750 |
| Monday 09:16:00 | 752 |
| Monday 15:30:00 | 1,500 |

All eight cutoffs matched. From Friday close through the instant before Monday's first candle close, the event digest equaled Friday's pinned digest. At Monday close each 750-event slice reproduced its previously recorded daily SHA-256. The combined ordered digest was `8faff51e1b496f9a31c9bdc1e3f099e59db867ee9373046648d8bf10fc68f174`.

All 70 automated tests passed with PostgreSQL enabled, including the session boundary, reversed inputs, preserved prefixes, duplicate dates, mixed bar durations, existing receipt cutoffs and corrupt catalog evidence. Dependency checks passed. The previous SDK dependency deprecation warning persists. The local server was stopped after verification. Session membership is retrospective, and actual delivery latency remains unverified. No operator action is needed. Stage 1 remains in `NO TRADE`.

### Within-session index returns, 4 December 2026

`index-returns` produced 1,500 chronological rows and 1,496 simple returns across the March 6 and March 9 pins. The four session-opening values were null. Two unit tests passed and a separate read-only test matched every close and return to exact rational arithmetic on the archived raw responses. The 754 rows available at Monday 09:17 IST equaled the prefix of the close-of-day result. The full row SHA-256 was `490bddcd7f46cb8642e47fa8172860c04c9f5524fd9b4c0ba2896ebfd38846bf`. The price-only result is descriptive. No operator action is needed.

### Synchronized index return windows, 4 December 2026

Across the two sessions, `index-relationships --window-bars 15` produced 750 aligned rows including 720 complete volatility and correlation windows. All matched independent calculations using the standard-library sample standard deviation and Pearson correlation to the reported 12 decimal places within floating-point tolerance. All return spreads matched exact rational subtraction. The genuine prefix check, three feature unit tests and both protected-data tests passed. The full row digest was `9d1c3bdc8eaadf7eb72dc1dc1dfbea11c4517f96e144d72e047a9847a8e9d5ae`. Two sessions provide descriptive evidence only. No operator action is needed.

### Index features across all supported bar durations, 5 December 2026

Two read-only archive tests passed against ten pinned replay receipts. The table covers both Indian sessions and both indices. Each return used the last original FYERS minute close in its completed interval. All paired spreads, sample standard deviations and defined correlations matched independent calculations.

| Bar minutes | Index bars | Within-session returns | Complete five-return paired windows |
|---:|---:|---:|---:|
| 1 | 1,500 | 1,496 | 740 |
| 3 | 500 | 496 | 240 |
| 5 | 300 | 296 | 140 |
| 15 | 100 | 96 | 40 |
| 30 | 48 | 44 | 14 |

The last complete 30-minute bar ends at 15:15 IST on both days. The 15 remaining minutes still appear at eligible shorter resolutions. The ten receipt IDs are pinned in `tests/test_observed_features.py`. No operator action is needed for this check.

### March 9 paired option and underlying prices, 5 December 2026

`option-price-moves` reverified the two retrospective sample calls and reproduced 750 paired minutes. Each option's daily open, high, low and last trade agreed with the pinned NSE final bhavcopy. An independent test read both original option responses and both original index responses, matched every timestamp and closing price, and reproduced all 748 pairs of fractional returns. The other two rows are the first close of each contract. The ordered row SHA-256 was `15713aa06a4fc0955dbc39eece69cab19802bb95725a3fa440bbc762290828e7`. Cutoffs before the first close, at the first close and at noon matched full-session prefixes. The sample and exchange cross-check use end-of-day evidence. Bid/ask, fills, live delivery time, volume and OI remain unqualified.

The PostgreSQL-enabled test run passed 74 tests, with the three protected-data tests run separately. All three passed against the archive. Dependency checks passed. The existing aiohttp deprecation warning persists. No operator action is needed for the two-call replay. A separate March 5 preflight found both index captures missing and neither credential variable present in the collector process.

### Realized index outcomes by horizon, 5 December 2026

`index-outcomes` exposes a historical outcome at its ending candle close, with separate timestamps and prices for the anchor and the outcome. Both closes must belong to the same index and session. On the March 6 and 9 one-minute replays, the 1-, 5-, 15-, 60- and 180-minute horizons yielded 1,496, 1,480, 1,440, 1,260 and 780 outcomes respectively. All were independently reconstructed from the original responses. The audit also reproduced the 60-minute horizon on 30-minute bars and verified cutoff behavior for all six configurations. The one-minute bars' 60-minute outcome row SHA-256 was `d431b11018d527c7f6d81d29e77df7bbc669d81fae8e082a331c1a976f29ea82`.

The final PostgreSQL-enabled run passed 75 tests. The four protected-data tests passed in a separate read-only catalog run, bringing the total to 79 passed and zero failed. The dependency check passed. The existing aiohttp deprecation warning persists. Outcomes overlap and cover two dates. Forecast skill, independent holdout evidence and strategy performance remain unverified. Stage 1 stays in `NO TRADE`.

### Three verified index sessions, 5 December 2026

Both March 5 captures reconciled with their Parquet files and the complete 375-minute grid. The capture IDs were `dc26a742eab84f9c59bedb4904a8c985411d8130b2677f2b3de8d1183d8299a6` for NIFTY and `89267ae618f2098e960911e054ff75c4a938e48030ef24553dda60875838a8f5` for BANKNIFTY. Both registered successfully. All eight index receipts matched the catalog. Five March 5 replay pins were created, covering every supported bar width.

On March 5, 6 and 9, 2,250 unique one-minute OHLC events matched the original FYERS responses. The test supplied the replay IDs in reverse order and compared each visible prefix with an independently reconstructed timeline at 13 cutoffs. These included the instants before and at every first and final candle close, and Saturday noon. The full timeline SHA-256 was `4840c166002a250d9bd2c7efe3d19e9b1902ffb06a712bc2ce4f632d2a226793`. The earlier two-session timeline, return and 15-bar relationship digests reproduced exactly.

Across the three dates the five supported bar widths passed raw-close, return and paired-window checks. The one-minute series yielded 2,244 within-session returns. The realized outcome tests covered 1, 5, 15, 60 and 180 minutes on one-minute bars and 60 minutes on 30-minute bars. All 75 standard and PostgreSQL tests passed. All five protected-data tests passed separately. Dependency checks passed. Actual feed latency and predictive performance remain unverified. No operator action is needed.

### Workstation replay timings, 5 December 2026

Timed the full chronological CLI against the same eight-receipt archive (32 files, 332,562 bytes). Each size ran in a separate block with one initial invocation and five repeats, using fresh Python processes and normal caches. The cutoff was March 9 at 15:30 IST. Each run checked the serialized events against an independent raw-candle checksum and verified the complete command output was stable. The original reconciliation benchmark also passed. Supplying an intentionally incorrect digest terminated the timeline benchmark before it returned timings.

| Sessions selected | Events | Initial time (ms) | Five-repeat median (ms) |
|---|---:|---:|---:|
| March 5 | 750 | 1,142.995 | 1,172.208 |
| March 5, 6 | 1,500 | 1,330.895 | 972.802 |
| March 5, 6, 9 | 2,250 | 1,324.797 | 1,593.076 |

All 18 measured commands passed. Wall times include process startup, archive verification, database reads, DuckDB replay and JSON output. The two-session median was lower than the one-session median in this run. This small, sequential benchmark cannot establish throughput at larger archive sizes. No operator action is needed.

### Verified offline research rows, 6 December 2026

`index-research-rows` joins each index's trailing features at its anchor close with a same-symbol, same-session return available at the later outcome close. On the three one-minute replay pins, a 15-return window and 60-minute horizon yielded 1,890 mature outcomes. Removing 90 warm-up rows left 1,800 eligible rows. At 10:30:59.999999 IST on March 5 the result was empty. At 10:31 it contained the first two outcomes. The three-session archive test compared every join and checked four cutoff prefixes. A separate unit test changed a later close and verified that only the outcome changed.

All 82 distinct tests passed across the PostgreSQL-enabled suite and six read-only archive tests. The existing Windows virtual environment passed `pip check`. The FYERS SDK dependency still emits the recorded aiohttp deprecation warning.

The three sessions were selected retrospectively. Adjacent 60-minute outcomes overlap, actual publication latency remains unknown, and these dates are reserved for development. The pending FYERS minute-volume and OI discrepancy, missing executable quotes and unverified fills still prevent execution-quality estimates. Portfolio risk enforcement, cost-aware backtesting, untouched holdout validation, strategy qualification and MegaBull paper reconciliation remain open. The policy retains the ₹50,000 baseline and entries stay disabled.

### Chronological index reference forecasts, 6 December 2026

`index-baseline` exercises the forecast timing and chronological evaluation requirements in §§8.3 and 11. March 5 supplied 300 prior outcomes per index for March 6. March 5 and 6 together supplied 600 per index for March 9. The two evaluation sessions contained 1,200 scored index outcomes in total. The published per-index mean uses only preceding selected sessions. Each fold records the latest training maturity, training and evaluation counts, and mean absolute errors against the published mean and zero.

The archive test independently computed all four forecast/error comparisons from the checksum-verified original closes using rational arithmetic. Running the CLI with reversed pins, before and at the first Friday maturity, and at Saturday noon verified chronological order, frozen forecasts and score availability. At the March 9 close, the research-row SHA-256 was `1bbec5dae14a2be4738b4fb28862dbd1b4ccb8a50bc6ff8cbb417d5e08adb1d6` and the fold SHA-256 was `cdfd0d9cd03bb49e2740dc547733a5c744cf3a8a51d505848a4d1259e02e2ec7`. All 83 distinct tests passed, including seven protected-archive tests. These index-price errors establish calculation correctness on inspected data. Forecast skill, costs and profitability remain unverified.

### March 10 calendar and capture preflight, 6 December 2026

NSE Clearing lists March 10 as normal rolling trade date 2026047. The v2 calendar records 375 scheduled cash-market minute starts from 09:15 through 15:29 IST. Receipt verification and recovery use the calendar digest recorded in each replay. Repeating a dated replay with an identical v1 schedule preserves its existing ID. Bulk coverage uses v2. [NSE March trade dates, Annexure A](https://nsearchives.nseindia.com/content/circulars/CMPT72632.pdf) · [NSE equity market hours](https://www.nseindia.com/static/market-data/market-timings)

The archive-owner `verify-session 2026-03-10` run returned exit 1, both symbols missing, zero archive issues and `NO TRADE`. The collector process lacked its FYERS credential pair. No March 10 provider response or forecast score is available. All 84 distinct regression tests passed, including PostgreSQL backup/restore and the seven protected-archive checks. Dependency checks passed.

### March 10 development result, 6 December 2026

Both indices had 375 scheduled minutes, exact raw-to-Parquet agreement and zero missing or unexpected timestamps. Both receipts registered and the full catalog matched all ten receipts. The one-minute replay ID is `a0cf6dfc3b8542461ebe703dd1aa44e84965ebfabe033747567c46a6853bb74d`. Its 750 events reproduced SHA-256 `8168adc23c0335b616b2e29edeae939ef34ba9cd4a70483b17a763bff806ea4a`.

Each index's forecast used 900 eligible outcomes through the March 9 close and scored 300 outcomes on March 10. Mean absolute errors below are in basis points of index return. A smaller value means a smaller average forecast error.

| Index | Prior-session mean | Zero-return reference |
|---|---:|---:|
| NIFTY | 15.9620 | 18.0369 |
| BANKNIFTY | 22.6992 | 22.4849 |

Each series of 300 hourly outcomes contains at most five non-overlapping intervals, counting an interval beginning at the preceding close as eligible. An independent raw-close test reproduced every fold's forecasts and errors and verified the earlier three-session digest. The four-session fold digest is `cada69682826c579e46314d03054a9a26e05e2b56637fc4648189d7a9a09ec82`. All 84 distinct tests passed, including seven protected-archive tests. Dependency checks passed. March 10 is development evidence. Entries remain disabled.

### March 11–13 collection preflight, 6 December 2026

NSE Clearing lists normal rolling trade dates 2026048 through 2026050 for these three sessions. Calendar v3 includes the standard 375-minute cash schedule for each date. V1 and v2 remain available to reproduce older replay and recovery receipts. [March trade dates, Annexure A](https://nsearchives.nseindia.com/content/circulars/CMPT72632.pdf) · [Equity market hours](https://www.nseindia.com/static/market-data/market-timings)

The archive owner's preflight found all six captures missing and zero archive issues. The collector process lacked a FYERS credential pair. The batch helper skipped two already verified dates and stopped before collection on an unreviewed date. The authenticated acquisition path for this block awaits the operator's run. All 85 distinct regressions passed, including the seven protected-data tests. Dependency checks passed.

A subsequent isolated PowerShell regression exercised the actual batch script against simulated CLI statuses. A denial on the second index stopped the batch before the next date. A retry requested only the missing index and the following date, and a third invocation issued zero requests. This check uses no market records or network access. The standard and PostgreSQL run passed 79 tests, alongside the seven protected-archive checks for this milestone.

### March 11–13 development results, 6 December 2026

All six new index receipts passed the 375-minute grid and raw-to-Parquet checks. PostgreSQL matched all 16 archived receipts. Each new session has a pinned 750-event replay. The earlier March 9 and 10 fold digests reproduced with the later pins included.

Mean absolute error in basis points of index return, with the predetermined 15-bar warm-up and 60-minute horizon:

| March session | Prior training outcomes per index | NIFTY prior mean | NIFTY zero | BANKNIFTY prior mean | BANKNIFTY zero |
|---|---:|---:|---:|---:|---:|
| 11 | 1,200 | 28.47 | 22.18 | 30.35 | 28.14 |
| 12 | 1,500 | 24.17 | 24.31 | 30.90 | 30.52 |
| 13 | 1,800 | 29.04 | 28.69 | 29.60 | 30.25 |

Each comparison used 300 matured outcomes per index and day. Zero had lower error in four of the six comparisons. Seven dates produced 3,600 scored outcomes across six evaluation sessions. An independent rational-arithmetic check of the original closes reproduced all forecasts and errors. The ordered fold digest was `656885775e761282d17dccf9d8dfb4833eb7b7577a4d57f3a810025720a81b53`. All 86 distinct tests passed across the PostgreSQL and protected-archive runs. All dates remain development data.

### Non-overlapping outcome sensitivity, 6 December 2026

`index-baseline --non-overlapping` starts each index and session at its first eligible anchor and accepts the next anchor at or after the preceding outcome close. Each of the six evaluation sessions supplied five hourly windows per index, giving 60 scored outcomes across both indices. Training still used all eligible outcomes from earlier sessions. The primary and sensitivity runs reproduced the same research-row SHA-256 and forecasts.

| March session | NIFTY prior mean | NIFTY zero | BANKNIFTY prior mean | BANKNIFTY zero |
|---|---:|---:|---:|---:|
| 6 | 16.52 | 7.46 | 12.41 | 12.05 |
| 9 | 12.90 | 12.45 | 29.47 | 31.34 |
| 10 | 17.99 | 20.21 | 28.63 | 28.28 |
| 11 | 30.13 | 23.50 | 26.19 | 23.66 |
| 12 | 18.44 | 19.00 | 23.94 | 21.87 |
| 13 | 31.07 | 30.82 | 33.64 | 34.09 |

Values are mean absolute errors in basis points. On March 11–13 the lower-error reference in each index/day comparison was the same under both sampling rules. Both indices observe the same market sessions, and the fixed anchor schedule samples a single starting offset. Independent raw-close calculations reproduced the intervals and errors. Cutoff checks verified the first and second hourly maturities. The sensitivity fold digest was `6ee5b2d33cfe1ea84e5c8b1b229636bdb569ad18299373198592d204e3744a8c`. All 87 distinct tests passed, including eight protected-archive checks. Forecast skill and execution profitability remain unverified. Entries stay disabled.

### First feature experiment registered before fitting, 6 December 2026

The specification in `trading/data/index_return_sign_v1.json` fixes the seven replay IDs, the anchor-time sign of each index's own one-minute simple return, a 60-minute outcome, the fallback for an unseen sign, both existing references, both sampling rules and per-fold mean absolute error. Its canonical SHA-256 is `f9c7e4b22ffbd8766eb9d06154f69fe881847b9f6e6d27b4fe7fbe3083ad598f`. March 5 supplies the initial training data. Each of the six later sessions has an explicit list of earlier training dates.

The pre-fit read-only archive check reproduced all 4,200 research rows and their registered digest. The experiment checks the names of all 16 receipts before each archive scan, then runs the ordinary raw and Parquet checks. An extra receipt, a missing receipt or a changed input digest stops the experiment. All other dates are excluded. A final holdout period still needs to be designated before strategy validation.

### Return-sign development result, 6 December 2026

Registration commit `abb08b5` preceded the first fit. Each forecast conditions the same index's earlier 60-minute returns on the sign of its own one-minute return at the anchor close. The training set expands by complete sessions. Both score sets use the same fitted forecasts. The following mean absolute errors are in basis points of index return.

| March date | Index | Sign | Prior mean | Zero | Sign, disjoint | Prior mean, disjoint | Zero, disjoint |
|---|---|---:|---:|---:|---:|---:|---:|
| 6 | NIFTY | 24.60 | 24.27 | 15.14 | 17.50 | 16.52 | 7.46 |
| 6 | BANKNIFTY | 21.01 | 20.60 | 20.12 | 16.26 | 12.41 | 12.05 |
| 9 | NIFTY | 22.87 | 22.71 | 22.23 | 13.64 | 12.90 | 12.45 |
| 9 | BANKNIFTY | 32.51 | 32.53 | 29.04 | 27.63 | 29.47 | 31.34 |
| 10 | NIFTY | 16.24 | 15.96 | 18.04 | 17.42 | 17.99 | 20.21 |
| 10 | BANKNIFTY | 22.96 | 22.70 | 22.48 | 29.32 | 28.63 | 28.28 |
| 11 | NIFTY | 28.72 | 28.47 | 22.18 | 29.73 | 30.13 | 23.50 |
| 11 | BANKNIFTY | 30.46 | 30.35 | 28.14 | 26.59 | 26.19 | 23.66 |
| 12 | NIFTY | 24.21 | 24.17 | 24.31 | 17.04 | 18.44 | 19.00 |
| 12 | BANKNIFTY | 30.96 | 30.90 | 30.52 | 22.45 | 23.94 | 21.87 |
| 13 | NIFTY | 29.14 | 29.04 | 28.69 | 31.33 | 31.07 | 30.82 |
| 13 | BANKNIFTY | 29.68 | 29.60 | 30.25 | 34.82 | 33.64 | 34.09 |

The feature beat both references in zero of 12 primary comparisons and three of 12 disjoint comparisons. Each primary comparison uses 300 overlapping outcomes. Each disjoint comparison uses five hourly outcomes. These seven previously inspected sessions provide insufficient evidence to advance this forecast. The experiment used no final holdout, option prices or execution data. Entries remain disabled.

The seven-session input digest and the two reference fold digests reproduced. The experiment fold digest was `ae6d696ae193f7266c8f2cd172292daf9ad0489e8bf004941d1124c73fb47526`. Independent calculations from raw closes reproduced every forecast digest and feature error for both sampling rules. All 93 distinct tests passed across the standard/PostgreSQL and protected-archive runs, including the protected rerun on 7 December.

### March 9 option pricing input audit, 7 December 2026

`audit-option-pricing-inputs` verified both original FYERS option/index pairs, their aligned Parquet checksums, the dated exchange master, the final bhavcopy and the pinned FYERS contract discovery. The two calls were selected retrospectively. NSE daily open, high, low and last trade matched the FYERS minute aggregates for each call. The exchange comparison became available after the session.

| March 9 call | NSE instrument ID | Actual expiry | Market lot | Matched minute closes | Minutes with all five provider estimates |
|---|---:|---|---:|---:|---:|
| NIFTY 24,000 CE | 45473 | 10 March 2026 | 65 | 375 | 375 |
| BANKNIFTY 56,000 CE | 52474 | 30 March 2026 | 30 | 375 | 375 |

Both raw responses label their estimates `candle_close`. Modeled minute closes span 09:16–15:30 IST. The index receipts date from 3 December and the option receipts from 4 December. Historical dissemination time and synchronous executable prices remain unknown. FYERS reports IV in percent, delta per index point, gamma as the delta change per index point, theta for a day and vega per percentage point of IV. These fields are provider estimates. Minute quantity and OI remain unqualified. [FYERS expired-history field definitions](https://fyers.in/api-docs/v3/api/market-data/expired-fo-data/get-expired-fo-data/)

The dated contract records establish the expiry dates. NSE Clearing describes final index settlement using the relevant closing index level on the last trading day, subject to an exchange determination. The FYERS pricing expiry instant, year fraction, premium and underlying price basis, dated discount factor and dividend or forward inputs remain unverified. The captures contain last prices and provide no historical bid/ask pairs. An independent model comparison remains **INSUFFICIENT DATA**. [NSE Clearing settlement prices](https://www.nseclearing.in/clearing-settlement/equity-derivatives/settlement-price)

The 9 March final bhavcopy and pinned FYERS expiry listing both identify the 30 March BANKNIFTY future (NSE instrument 51701) and a matching-strike put for each call (45474 and 52477 respectively). The NSE file lists the first NIFTY monthly future on 30 March, after the weekly call expires. These listings establish contract identity. Intraday reference prices and synchronized quotes for them still need verification. Deriving a forward from the call under test and feeding it back into that call's validation would reuse the target price.

An external INR rate would require an approved source, appropriate tenor and point-in-time observations. For example, FBIL's July 2025 notice schedules overnight MIBOR publication by 12:45 IST with possible extensions. A March 9 fixing under that schedule would be unavailable to the opening candles, and a single overnight fixing cannot establish a discount curve through March 30. No benchmark values were imported. [FBIL publication notice](https://www.fbil.org.in/uploads/FBIL_Press_Release_7_of_2025_26_July_18_2025_50dddf7284.pdf)

The audit succeeded offline. Independent tests checked contract terms, retrieval times, field coverage and close times against the protected evidence. All 95 distinct tests passed across the standard/PostgreSQL and protected-archive runs (85 and 10). The project environment passed `pip check`.

### Expiry-matched price references, 7 December 2026

The verified FYERS March 30 BANKNIFTY discovery response lists `NSE:BANKNIFTY26MARFUT`. The dated NSE master identifies it as an index future with instrument ID 51701 and a lot of 30. The final March 9 bhavcopy confirms the same instrument and expiry. The March 10 NIFTY FYERS response contains an empty futures list. The nearest strikes on either side of the 24,000 call with both sides listed by NSE and FYERS were 23,950 (CE 45468, PE 45472) and 24,050 (CE 45475, PE 45476). Selection used contract terms only. These are retrospective candidate listings with unverified intraday prices.

The new BANKNIFTY commands retain the original FYERS response, request and retrieval time. Before publishing aligned closes, verification checks the futures minute timestamps against the existing call/index projection and compares futures open, high, low and last trade with the dated NSE file. The protected archive returned `missing capture` (exit 1) at initial verification. The development process had no FYERS authentication. The future's intraday coverage, price agreement and availability for forecasting remain open.

FYERS support describes a futures reference and an out-of-the-money premium for IV displayed in the Option Chain. That article applies to the chain display. The expired-history endpoint documents its output fields but leaves the March historical valuation conventions unresolved. In particular, matching expiry establishes a candidate price series and does not establish which input FYERS used. [FYERS Option Chain IV convention](https://support.fyers.in/portal/en/kb/articles/why-do-the-call-and-put-options-show-the-same-iv-in-fyers) · [FYERS expired-history API](https://fyers.in/api-docs/v3/api/market-data/expired-fo-data/get-expired-fo-data/)

All 98 distinct tests passed, including 87 standard/PostgreSQL tests and 11 protected-archive checks. The protected futures check verified the missing-receipt result. Isolated tests exercised successful alignment, price disagreement, incomplete coverage, request flags, reuse and listing integrity. The project environment passed `pip check`.

The authenticated March 9 BANKNIFTY futures receipt subsequently arrived at 09:34:59 UTC on 7 December, capture ID `a274da0d29c4916f6636c9377f03d2875859f65f69dc7df505bc15dbca32b074`. The offline verifier returned exit 0. All 375 scheduled minutes aligned with the index/call pair and all four daily prices agreed with NSE. The aligned Parquet SHA-256 is `a76edec6c2ac82c21fbd191d0ceead7a37661cbb5e9ac8c6a5c33570e6a7a5f9`. The protected test reproduced every futures close and both timestamps from the raw response. These data establish historical futures last prices. Simultaneous quotes, a discount curve and the provider's valuation method remain unverified.

### NIFTY weekly reference capture, 7 December 2026

The 23,950 and 24,050 call/put identities above were fixed before requesting prices. `capture-nifty-weekly-references` retrieves up to four March 9 histories through the existing FYERS expired-option adapter. `verify-nifty-weekly-references` checks every minute against the original target call's grid, compares each leg's open, high, low and last trade with the NSE final file, and publishes the four closing-price series together only when all checks pass. The target call supplies a timestamp grid. Its prices are excluded from that projection. The initial check identified all four contracts and reported four missing captures.

The next diagnostic uses all verified minutes. For each strike compute the call close less the put close. Subtract the upper-strike difference from the lower-strike difference and divide by the 100-point strike interval. Under European put-call parity at simultaneous prices, that ratio represents a discount factor. With four separately traded candle closes it is a descriptive consistency check. Report the distribution and any nonpositive observations without clipping, tuning strike selection, assuming a discount rate or substituting the result into an IV model. Verifying quotes or otherwise establishing the historical valuation inputs remains a separate task. [European-style option parity and forward methodology](https://cdn.cboe.com/resources/indices/governance/Cboe_European-Style_Option_Implied_Volatility_Calculation_Methodology.pdf)

The authenticated receipts subsequently arrived. All four matched the complete 375-minute grid. Open, high and low agreed with NSE in all four cases. The final minute close minus the NSE last trade was −0.25 points for 23,950 CE, −1.10 for 23,950 PE, +2.20 for 24,050 CE and −0.05 for 24,050 PE. Each NSE last trade fell inside its contract's final FYERS minute range. None of the four FYERS final closes equalled the NSE official close either. Trade ordering and revisions remain unknown. The verifier returned exit 1 and withheld the projection. No parity or IV estimate was calculated.

### FYERS support reply and trade-count comparison, 7 December 2026

The operator relayed FYERS support's explanation that volume is based on the number of trades, and that OI updates as exchange updates arrive with no fixed interval. The reply did not specify the units or formula for the expired-history endpoint at resolutions 1 and 1D, the OI snapshot assigned to each minute, or how subsequent corrections are reflected.

| March 9 original call | Sum of FYERS minute volume | NSE executed trades | NSE contracts | NSE contracts × lot | FYERS daily volume |
|---|---:|---:|---:|---:|---:|
| NIFTY 24,000 CE | 340,900,583 | 2,836,151 | 5,244,624 | 340,900,560 | 340,900,560 |
| BANKNIFTY 56,000 CE | 2,281,375 | 52,811 | 76,045 | 2,281,350 | 2,281,350 |

`inspect-option-minutes` compares the raw summed field with all three NSE measures, including `TtlNbOfTxsExctd`. Neither minute sum matches a tested measure. The daily FYERS values match contract units exactly. Minute sums exceed those daily totals by 23 and 25 respectively. A conversion or a relabeling as executed trades would be unsupported. The endpoint documentation also describes the field as traded quantity. [FYERS expired-history API](https://fyers.in/api-docs/v3/api/market-data/expired-fo-data/get-expired-fo-data/)

The historical snapshots contain 125 NIFTY and 124 BANKNIFTY changes between adjacent minute values. Those observations cannot establish when the exchange or FYERS delivered each update. The final FYERS minute OI exceeds the NSE final value by 550,875 and 1,290 respectively. FYERS daily OI agrees with NSE for both. Minute volume and OI remain excluded from signals and execution. An endpoint-specific example reconciling one minute to one day and the final OI snapshot/correction policy would directly address the outstanding questions.

All 100 distinct tests passed across 88 standard/PostgreSQL tests and 12 protected-archive checks. The protected weekly check independently reproduced the four last-price differences from the original candles and NSE rows. Both the trade-count inspection and weekly reference verification returned their expected unresolved-data status. The project environment passed `pip check`.

### March 9 closing-minute investigation, 7 December 2026

Offline inspection reproduced the original four mismatches. The new comparison fixes the contracts and the half-open interval 15:29:00–15:30:00 IST. Each request uses epoch-second bounds and disables optional fields. Receipt verification checks identity, resolution, order, uniqueness, OHLC bounds and the five-second grid. It retains incomplete evidence. Only twelve valid observations can be aggregated and compared with the archived minute OHLC, NSE last trade and NSE official close. The diagnostic cannot promote the one-minute reference prices.

FYERS documents five-second expired history and discusses tick selection and latency for charts. The general chart guidance does not identify the historical cutoff or correction responsible for these four differences. NSE lists timestamped historical F&O order and trade files as a subscription product. No independent final-trade file has been verified in this workspace. The initial offline five-second inspection returned four missing receipts. [FYERS expired-history endpoint](https://fyers.in/api-docs/v3/api/market-data/expired-fo-data/get-expired-fo-data/) · [FYERS chart construction](https://support.fyers.in/portal/en/kb/articles/why-do-stock-charts-differ-across-platforms) · [NSE historical trade data](https://betanseapi.nseindia.com/static/market-data/eod-historical-data-subscription)

### Intraday realized volatility from pinned index replays, 7 December 2026

The historical-volatility item in master plan §9 can use the verified underlying indices independently of option pricing. `index-realized-volatility` starts at each session's opening index price, sums squared log returns through successive completed closes, and reports the square root without annualization. Each session and underlying starts a fresh calculation. With a partial-day cutoff, the row covers only the visible interval. The measure excludes overnight changes and provides no forecast or option IV estimate. [Realized variance methodology](https://www.federalreserve.gov/econres/feds/files/2025061r1pap.pdf#page=11)

The seven registered one-minute replays produced 14 index/session results from 375 observations each. On March 9 intraday realized volatility was 1.0352% for NIFTY and 1.3686% for BANKNIFTY. The ordered row digest was `a742c9c4af4774e70ce1159c62a6ab600e5dbcce06d8ed9aebe7910c9ce33730`. The calculation carries no fitted parameters or trading permission.

All 103 distinct tests passed across 90 standard/PostgreSQL tests and 13 protected-archive checks. Independent calculations from the raw index opens and closes reproduced the results at every available bar width tested. Cutoff checks covered the first two closes. Isolated closing-minute tests covered complete, missing, misaligned and duplicate bins, receipt reuse and continued rejection of the original price mismatch. The environment passed `pip check`.

### March option expiry schedules and BANKNIFTY futures premium, 7 December 2026

For the master plan §9 expiry analysis, the March 9 pricing audit now joins each dated NSE contract's actual expiry to the 19 trade dates in the February 3 NCL schedule. The December 18 NSE circular moved the March 31 expiry to March 30. Remaining trade dates exclude the observation date and include expiry. [March F&O settlement schedule](https://nsearchives.nseindia.com/content/circulars/CMPT72614.pdf) · [NSE expiry revision](https://nsearchives.nseindia.com/content/circulars/FAOP71876.pdf)

| March 9 contract | Actual expiry | Calendar days remaining | Scheduled trade dates remaining | Scheduled settlement for expiry-date trades |
|---|---|---:|---:|---|
| NIFTY 24,000 CE | March 10 | 1 | 1 | March 11 |
| BANKNIFTY 56,000 CE | March 30 | 21 | 14 | April 2 |

The March 30 BANKNIFTY future closed above the index in all 375 matched minutes on March 9. The ordered replay digest is `70792c040ab57e6cefafacf410ae11c3d9d70a59e6f9e6a8eac4672b0aef4cc0`. The contract was selected retrospectively. The two closes have minute precision, and visibility is modeled at minute end. Executable spreads, carry, FYERS valuation time and strategy performance remain unverified. Entries remain disabled.

All 104 distinct tests passed across 91 standard/PostgreSQL tests and 13 protected-archive checks. Independent subtraction from the two raw FYERS series reproduced every premium. The replay exposed zero rows just before the first minute ended, one at 09:16 and 165 at noon IST. Calendar checks covered expiry day, a holiday, reversed dates and separate trade dates sharing a settlement date. The environment passed `pip check`.

### First integrated offline decision, 8 December 2026

`offline-decision` uses the registered development replays and the existing 60-minute return-sign candidate. I used two disjoint 15-minute return windows to describe volatility expansion or contraction. The comparison uses the candidate's existing feature window and has no fitted threshold. It provides context independently of the forecast. Neither result qualifies a strategy.

At noon IST on March 9 the fit used 600 matured outcomes per index through the March 6 close. Both indices had lower return volatility in the second window. The workflow evaluated both indices, recorded `INSUFFICIENT DATA` for net option reward and minimum-lot risk, and returned `NO TRADE`. Repeating the write produced one PostgreSQL decision with digest `d52f9a9df8416c876ee119814b089c4583841289d074921994ede34bd904a57b`. No historical bid/ask, execution costs or portfolio balance were inferred. The replay backup command covers individual replay receipts. A backup and restore exercise covering decision history remains open.

The minimum-lot check accepts explicit prices and per-leg friction estimates for one proposed whole lot, including fees, taxes and slippage. Boundary tests covered the ₹1,500 planned loss and 1:2 net reward benchmark, excess cost, insufficient baseline capital and prohibited sides. These tests used isolated software fixtures. The transactional portfolio checks cash, aggregate risk, existing exposure and remaining daily and drawdown capacity. The live selector continues to size one whole lot.

The FYERS capture diagnostic now displays a numeric provider code and recognized request field names when a future 422 supplies them. It omits echoed values, messages and credentials. The original 422 remains unattributed. No additional provider request was made.

All 108 distinct tests passed across 94 standard/PostgreSQL tests and 14 protected-archive checks. The archive tests independently reproduced both volatility windows from raw closes, compared forecasts with the frozen walk-forward fit, and checked warm-up, horizon and timezone boundaries. PostgreSQL tests exercised upgrading a version-one catalog, duplicate recording, modified receipts and rejection of an enabled-entry record. The environment passed `pip check`.

### Transactional portfolio risk, 8 December 2026

Migration 003 installed the risk ledger in the existing catalog. A read-only check found zero account snapshots, no reservation and an uncertain portfolio. The ₹50,000 allocation remains a policy limit. No broker balance, mark or fill was supplied. Historical research decisions continue to use only their pinned evidence.

Each accepted account observation must reconcile cash plus marked long holdings with baseline capital plus cumulative gross realized P&L and unrealized P&L less cumulative costs. Daily loss is the positive difference between verified session-opening equity and current equity. A loss of ₹3,000 latches the daily stop for the IST session. A ₹7,500 baseline drawdown persists across sessions and subsequent gains. There is no automatic reset. Whole-lot checks use friction for the proposed quantity and compare its capital requirement and planned loss with available cash and existing risk. Local reservations enforce a single slot across indices and reject new requests at three completed trades. A matching terminal outcome is required to release a reservation.

All 112 distinct tests passed, including 98 standard/PostgreSQL tests and 14 protected-archive checks. Isolated fixtures exercised competing reservations, duplicate and conflicting requests, fill/cancellation reconciliation, uncertain restarts, cost and unrealized-loss boundaries, session rollover, multi-lot costs, and persistent drawdown intervention. `pip check` passed. Live marks, authenticated account reconciliation, venue permissions, cost schedules, end-of-day exits, strategy suspension and operator recovery still require integration.

### MegaBull read-only feasibility, 8 December 2026

The provider's public OpenAPI document describes today's orders in `open` and `executed` collections. Cancelled orders can appear in `executed`. Order fills are documented as all-or-nothing. Positions may have zero quantity after closure, and `pl` covers realized P&L only. These are published semantics awaiting account verification. [MegaBull OpenAPI](https://api.megabull.in/api-docs/api-key) · [Provider reference](https://github.com/vikranth094/Megabull_Paper_Trading_API_INDIA)

`megabull-readonly` performs two sequential GETs, preserves each successful response and its receipt time, and verifies their hashes offline. It reports counts by status, leaves the portfolio ledger untouched and stops at the first failure. The development process lacked `MEGABULL_API_KEY` and stopped before either authenticated request. There are no verified account observations from this milestone. An empty account response could verify the list shape only. Rate limits, account entitlements, complete trade history, fixed-allocation mapping and executable prices remain open.

The full standard/PostgreSQL run passed 101 tests. The 14 protected replay checks passed separately in this session. Adapter fixtures covered both documented GET routes, cancelled and neutral records, a second-read denial after a valid first read, redirects, duplicate JSON fields, unsupported states, credential redaction and archive tampering. The environment passed `pip check`. No orders were submitted.

### Session-close exposure review, 8 December 2026

The risk ledger checks the reviewed March 2026 F&O trade dates and their scheduled 09:15–15:30 IST normal session. Entry reservations stop at the close. The date schedule and historical standard hours come from the dated exchange notices. Other months require their own review. [March F&O trade dates](https://nsearchives.nseindia.com/content/circulars/CMPT72614.pdf) · [NSE F&O standard hours](https://nsearchives.nseindia.com/content/circulars/FAOP72352.pdf)

Each new reconciliation records open positions, pending entries, pending or unknown exits and any unresolved local reservation. A confirmed position outside the reviewed session on a known date, or unresolved exposure across an IST date change, latches a review requirement. The report retains each close-time observation, including an unresolved one followed by a later flat observation. Flatness applies at the recorded observation time. An earlier exit time requires execution evidence. Older snapshots without an exit-order count cannot certify flatness. The actual March 9 ledger returned `no verified close observation` and `NO TRADE`.

All 119 distinct tests passed across 105 standard/PostgreSQL tests and 14 protected-archive checks. The final catalog suite also exercised the read-only report on a version-one database. Tests covered the exact close, outstanding exits, cancellation, a late flat observation, and a missed reconciliation across sessions. `pip check` passed.
