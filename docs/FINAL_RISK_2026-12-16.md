# Final risk policy and autonomous Paper readiness

**16 December 2026, after close · Target session 17 December 2026**

## Decision

The new budget makes all four strategy screens mathematically feasible for **both observed lot sizes**. Across 906 genuine paired minutes, the wider screen admitted more contract observations. It produced **no additional hypothetical selections compared with ₹1,000**. No strategy is authorized. December 16 is the first complete day. December 17 alone cannot furnish the missing independent sessions.

Shadow remains the launch default. Paper requires explicit selection. The isolated execution test moved from blocked through a verified Stage A assessment to mock entry and a first reconciled forward trade without restarting. The audit sent no order, Telegram message or real-money request. The December 16 checkpoint, EOD report and archived market observations are preserved. The four genuine candidate assessments were updated with prior signed reports archived and independently checked.

## Limits and accounting

| Configuration | Capital | Trade cap | Daily loss | Aggregate open risk | Operating baseline drawdown | Full-risk minimum net reward |
|---|---:|---:|---:|---:|---:|---:|
| First comparison | ₹50,000 | ₹500 | ₹1,000 | ₹1,000 | ₹5,000 | ₹1,000 |
| Previous | ₹50,000 | ₹1,000 | ₹1,000 | ₹1,000 | ₹5,000 | ₹2,000 |
| **Active** | **₹50,000** | **₹1,500 (3%)** | **₹3,000 (6%)** | **₹1,500** | **₹7,500 (15%)** | **₹3,000** |

The one-position, three-completed-trades-per-day and intraday-only restrictions remain. The maximum measured drawdown permitted by Stage A and B remains **strictly below ₹5,000**. The prior code inherited that criterion from the operating policy. Separating it prevents the revised operating intervention threshold from relaxing either performance gate. Strategy versions, signals, parameters, stops, effective gross targets, indicators, selection rules, walk-forward split and holdout rules are unchanged.

The risk screen uses the actual ask, bid-derived stop and tick-rounded target. Net loss is gross downside plus the entry and stop-exit costs. Net reward is gross upside less entry and target-exit costs. The check is net reward ≥ 2 × net loss before display rounding. ₹800 risk requires ₹1,600 reward. ₹3,000 is required only at the full ₹1,500 risk. A whole lot that exceeds any limit is rejected.

All three screens use the same current cost model described in the [previous cost verification](RISK_AND_RESEARCH_2026-12-16.md). It includes ₹20 per order brokerage, sell-side STT, exchange and IPFT charges, SEBI fees, buyer stamp duty and GST. See the [NSE levy schedule](https://betanseapi.nseindia.com/static/invest/first-time-investor-sebi-turnover-fees-stt-other-levies) and [exchange circular](https://nsearchives.nseindia.com/content/circulars/FA73061.pdf). The executable spread enters prices. The existing incremental half-spread slippage estimate with ₹0.10 floor per unit per leg and 25 bps fallback is preserved. There is no extra full-spread debit. Actual Paper fill prices incorporate execution variation, so the ledger deducts charges without subtracting estimated slippage again.

Capacity is bounded by daily loss room, baseline drawdown room, aggregate risk room and ₹1,500. Entry premium plus fees and modeled slippage must fit available equity and the fixed capital baseline. The portfolio additionally reconciles cash, marked positions, open orders, existing risk and transaction costs. Risk is recomputed at the Paper write boundary. With no other constraint, the daily scenarios tested are as follows.

| Realized daily loss | Daily room | Maximum new planned loss |
|---:|---:|---:|
| ₹0 | ₹3,000 | ₹1,500 |
| ₹1,500 | ₹1,500 | ₹1,500 |
| ₹2,000 | ₹1,000 | ₹1,000 |
| ₹2,500 | ₹500 | ₹500 |
| ₹3,000 or above | ₹0 | Blocked |

At ₹7,300 baseline drawdown, only ₹200 remains. At ₹7,500 entries are blocked. Existing exposure of ₹700 leaves ₹800 aggregate room, with the one-position rule independently preventing a second entry. Profits do not expand the ceilings or release a triggered stop. Reopening restores daily and cumulative P&L, latches and trade counts. IST rollover resets daily counters while retaining baseline intervention. Gaps, adverse fills, thin liquidity and execution failures can exceed planned losses.

## Synthetic feasibility

The tick sweep uses ₹0.05 steps, a maximum 3% spread, assumed sufficient depth, both verified lot sizes, no pre-existing losses, and the production selector. It includes zero-spread best cases. Conservative lower bounds on friction eliminate impossible pairs. Each range is an independent minimum and maximum. Some ticks between extrema fail.

Momentum and Cross Index share a 25% stop and 2.2× effective gross target. Volatility uses 25% and 2.5×. Mean Reversion uses 22% and 2.2×. The selector's original 2.2× floor remains in effect. Each passing pair corresponds to one lot, independent of whether the strategy emitted a signal. Omitted combinations had zero passes.

| Screen | Cap | Units | Passing price pairs | Ask ₹ | Net loss ₹ | Net reward ₹ | Net ratio |
|---|---:|---:|---:|---:|---:|---:|---:|
| Momentum & Cross Index | 1000 | 30 | 80 | 123.95–125.3 | 994.72–999.31 | 1990.49–1999.48 | 2.000801–2.001106 |
| Momentum & Cross Index | 1500 | 30 | 18329 | 123.95–191.45 | 994.72–1499.56 | 1990.49–3084.67 | 2–2.057457 |
| Momentum & Cross Index | 1500 | 65 | 3564 | 63.95–87.9 | 1117.79–1497.75 | 2236.15–3059.84 | 2.000027–2.043296 |
| Volatility | 500 | 30 | 2567 | 44.35–59.05 | 393.21–499.05 | 786.5–1047.52 | 2–2.099238 |
| Volatility | 1000 | 30 | 51074 | 44.35–125.3 | 393.21–1000 | 786.5–2280.94 | 2–2.28311 |
| Volatility | 1500 | 30 | 154552 | 44.35–191.45 | 393.21–1500 | 786.5–3515.84 | 2–2.344659 |
| Volatility | 500 | 65 | 373 | 22.75–26.85 | 443.23–499.01 | 886.63–1022.44 | 2–2.049897 |
| Volatility | 1000 | 65 | 10895 | 22.75–57.4 | 443.23–1000 | 886.63–2260.07 | 2–2.260273 |
| Volatility | 1500 | 65 | 33073 | 22.75–87.9 | 443.23–1499.98 | 886.63–3488.01 | 2–2.328989 |
| Reversion | 1500 | 30 | 19010 | 143.05–217.35 | 1011.05–1499.91 | 2022.11–3079.84 | 2–2.053695 |
| Reversion | 1500 | 65 | 3606 | 74.9–99.85 | 1151.91–1499.59 | 2305.8–3058.02 | 2.000008–2.039574 |

- Mean Reversion previously peaked at 1.99749×. It now reaches **2.053695× for 30 units and 2.039574× for 65**, without changing its stop, gross target or costs. The prior turnover constraint no longer excludes all trades.
- Momentum and Cross Index each expanded from zero passing pairs at ₹500 and 80 at ₹1,000 to **21,893** at ₹1,500. Both lot sizes now pass.
- Volatility expanded from 2,940 to 61,969 to **187,625** combinations. These counts describe synthetic bid/ask pairs rather than unique exchange instruments.

## Genuine archive comparison

The read-only verifier found 906 paired observations and zero rejected snapshots. December 11 had 0/360, December 14 had 187/360, December 15 had 359/360 and **December 16 had 360/360**. Weekends are excluded. Only December 16 supplies qualification evidence. The other 546 minutes support exploratory research. The comparison used the same captured executable books, displayed quantities and contract metadata for each configuration. Earlier capture policies determine which strikes are available. No unobserved book was reconstructed.

The all-contract screen counts 4,304 contract-minute observations per strategy per configuration, independent of signals. Exit-only marks are excluded from entries. The signal replay starts fresh after missing intervals and at session boundaries. One evaluation cycle can emit signals on both indices. Signal options pass a signal-specific option screen. A selection is an independent hypothetical choice. Counts for ₹500 and ₹1,000 reproduced the previous comparison.

| Strategy | Cap | Evaluations | Signals | Eligible books | Rejected books | Signal options | Selections | Unselected signals |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Momentum | 500 | 858 | 91 | 0 | 4304 | 0 | 0 | 91 |
| Momentum | 1000 | 858 | 91 | 0 | 4304 | 0 | 0 | 91 |
| Momentum | 1500 | 858 | 91 | 200 | 4104 | 0 | 0 | 91 |
| Volatility | 500 | 858 | 59 | 463 | 3841 | 7 | 7 | 52 |
| Volatility | 1000 | 858 | 59 | 856 | 3448 | 20 | 20 | 39 |
| Volatility | 1500 | 858 | 59 | 1136 | 3168 | 20 | 20 | 39 |
| Reversion | 500 | 858 | 0 | 0 | 4304 | 0 | 0 | 0 |
| Reversion | 1000 | 858 | 0 | 0 | 4304 | 0 | 0 | 0 |
| Reversion | 1500 | 858 | 0 | 264 | 4040 | 0 | 0 | 0 |
| Cross Index | 500 | 858 | 7 | 0 | 4304 | 0 | 0 | 7 |
| Cross Index | 1000 | 858 | 7 | 0 | 4304 | 0 | 0 | 7 |
| Cross Index | 1500 | 858 | 7 | 200 | 4104 | 0 | 0 | 7 |

Reversion had 264 cost-eligible observations but no signal. Neither Momentum nor Cross Index found an eligible option coinciding with a signal. Volatility gained 280 qualifying observations compared with ₹1,000. It still produced 20 choices. A wider mathematically feasible range does not establish profitability.

### Exact rejection combinations

Each book is counted once. Loss includes overlapping planned, daily or aggregate ceilings. Drawdown indicates a larger violation of even the baseline allowance. Ratio is the after-cost check. The final column gives rejected alternatives on actual signals in the **same six-category order**. A signal may have several alternatives. There were no additional rejection categories in these observations.

| Strategy | Cap | Loss only | Loss + drawdown | Ratio only | Loss + ratio | All three | Spread | Signal alternatives |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| Momentum | 500 | 1202 | 1812 | 816 | 473 | 0 | 1 | 44 / 45 / 42 / 4 / 0 / 0 |
| Momentum | 1000 | 1202 | 1812 | 1209 | 80 | 0 | 1 | 44 / 45 / 45 / 1 / 0 / 0 |
| Momentum | 1500 | 2322 | 492 | 1289 | 0 | 0 | 1 | 89 / 0 / 46 / 0 / 0 / 0 |
| Volatility | 500 | 1675 | 1812 | 353 | 0 | 0 | 1 | 35 / 21 / 13 / 0 / 0 / 0 |
| Volatility | 1000 | 1282 | 1812 | 353 | 0 | 0 | 1 | 22 / 21 / 13 / 0 / 0 / 0 |
| Volatility | 1500 | 2322 | 492 | 353 | 0 | 0 | 1 | 40 / 3 / 13 / 0 / 0 / 0 |
| Reversion | 500 | 1559 | 1376 | 877 | 490 | 1 | 1 | 0 / 0 / 0 / 0 / 0 / 0 |
| Reversion | 1000 | 1559 | 1376 | 1290 | 77 | 1 | 1 | 0 / 0 / 0 / 0 / 0 / 0 |
| Reversion | 1500 | 2671 | 0 | 1367 | 1 | 0 | 1 | 0 / 0 / 0 / 0 / 0 / 0 |
| Cross Index | 500 | 1202 | 1812 | 816 | 473 | 0 | 1 | 4 / 3 / 4 / 0 / 0 / 0 |
| Cross Index | 1000 | 1202 | 1812 | 1209 | 80 | 0 | 1 | 4 / 3 / 4 / 0 / 0 / 0 |
| Cross Index | 1500 | 2322 | 492 | 1289 | 0 | 0 | 1 | 7 / 0 / 4 / 0 / 0 / 0 |

### Observed price and cost distributions

Every passing observed book and every hypothetical selection was a single **65-unit lot**. There is no observed passing distribution for omitted combinations. Ranges are minima and maxima. Triples are minimum / median / maximum. Costs include both applicable legs. Money is in INR.

| Strategy | Cap | Ask | Gross loss | Net loss | Gross reward | Net reward | Loss costs | Win costs | Net ratio |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Momentum | 1500 | 63.95–87.25 | 1049.75–1426.75 | 1117.79 / 1360.095 / 1497.65 | 2310.75–3139.5 | 2236.22 / 2754.595 / 3059.83 | 68.04 / 70.095 / 76.21 | 74.49 / 78.2 / 84.06 | 2.00008 / 2.02724 / 2.043088 |
| Volatility | 500 | 23.05–26.7 | 380.25–435.5 | 443.27 / 476.01 / 498.98 | 952.25–1088.75 | 886.63 / 964.18 / 1022.39 | 63.02 / 63.26 / 63.48 | 65.58 / 66.04 / 66.4 | 2.000023 / 2.026263 / 2.049712 |
| Volatility | 1000 | 23.05–57.2 | 380.25–932.75 | 443.27 / 498.93 / 999.97 | 952.25–2333.5 | 886.63 / 1022.36 / 2260.05 | 63.02 / 63.44 / 78.62 | 65.58 / 66.36 / 83.6 | 2.000023 / 2.048982 / 2.260208 |
| Volatility | 1500 | 23.05–87.25 | 380.25–1426.75 | 443.27 / 633.205 / 1497.65 | 952.25–3565.25 | 886.63 / 1351.96 / 3484.76 | 63.02 / 64.455 / 78.62 | 65.58 / 68.275 / 84.8 | 2.000023 / 2.136402 / 2.326928 |
| Reversion | 1500 | 74.9–99.1 | 1082.25–1426.75 | 1151.91 / 1340.43 / 1499.48 | 2382.25–3139.5 | 2305.94 / 2707.78 / 3058.02 | 69.66 / 71.99 / 81.56 | 76.31 / 80.24 / 89.73 | 2.000373 / 2.020251 / 2.039414 |
| Cross Index | 1500 | 63.95–87.25 | 1049.75–1426.75 | 1117.79 / 1360.095 / 1497.65 | 2310.75–3139.5 | 2236.22 / 2754.595 / 3059.83 | 68.04 / 70.095 / 76.21 | 74.49 / 78.2 / 84.06 | 2.00008 / 2.02724 / 2.043088 |

Maximum required entry capital for eligible observations at ₹1,500 was ₹5,703.90 for Momentum, Cross Index and Volatility, and ₹6,474.50 for Mean Reversion. No observed passing plan approached ₹50,000. Among actual **hypothetical selections**, only Volatility generated a sample.

| Cap | Choices | Ask | Planned loss | Net reward | Loss costs | Win costs | Net ratio |
|---|---:|---:|---:|---:|---:|---:|---:|
| 500 | 7 | 23.05 / 26.15 / 26.7 | 443.27 / 492.39 / 498.98 | 886.67 / 1006.22 / 1022.37 | 63.02 / 63.42 / 63.48 | 65.58 / 66.28 / 66.4 | 2.000293 / 2.043893 / 2.049043 |
| 1000 | 20 | 23.05 / 32.1 / 55.55 | 443.27 / 590.64 / 973.77 | 886.67 / 1248.575 / 2192.14 | 63.02 / 64.14 / 67.02 | 65.58 / 67.675 / 73.11 | 2.000293 / 2.111133 / 2.251189 |
| 1500 | 20 | 23.05 / 32.1 / 55.55 | 443.27 / 590.64 / 973.77 | 886.67 / 1248.575 / 2192.14 | 63.02 / 64.14 / 67.02 | 65.58 / 67.675 / 73.11 | 2.000293 / 2.111133 / 2.251189 |

### Chronological development replay and forward performance

Only the completed December 16 grid was replayed as a portfolio. At all three budgets the engine simulated **one Volatility close** with ₹492.39 planned loss, ₹51.67 charges, ₹13 modeled slippage and ₹172.58 net gain. Sample expectancy was ₹172.58, sample win rate 1/1, and maximum closed-equity drawdown ₹0. Profit factor is undefined with no losing trade. The engine's 99.0 sentinel is not a measured profit factor. There were zero missing held-option marks. The other three strategies had zero trades and no measurable performance. A single simulated gain supports no inference about future returns. The actual Stage B ledger has **zero trades**.

## Genuine qualification reassessment

The local PostgreSQL registry contained four version 1.0.0 candidates, with verified digests, no reservation and no consumed holdout. The December 16 EOD digest verified with `FINAL_RECONCILED` and a recorded completed backup. The saved account was flat with no pending order or uncertainty. After a read-only dry run, the regular single-writer lease protected the genuine reassessment. A holdout request would have aborted it. All four prior reports were preserved and compared with their original content under `var/qualification_history`. A fresh reader verified all four new reports. The original checkpoint and December 16 EOD file were byte-for-byte unchanged.

The active risk and fee identity is `3a147f3babe114e06b2764fce5c4d824af27f102ba53f8b30fc7b90be3d84129`. Report digests and existing reservation checks bind this identity. A missing or different identity cannot authorize a Paper entry. The evaluator remains version 4. The algorithm versions and thresholds are unchanged. Unreserved candidates are reassessed after a policy change. Interrupted reservations remain locked, and a completed holdout cannot be reused when its policy becomes stale.

| Strategy | New assessment, 16 Dec IST | Checks passed | Insufficient | Measured failures | OOS | Forward |
|---|---|---:|---:|---:|---:|---:|
| Momentum | 21:17:22 | 1/10 | 9 | 0 | 0/20 | 0/20 |
| Volatility | 21:17:23 | 4/10 | 6 | 0 | 0/20 | 0/20 |
| Reversion | 21:17:24 | 1/10 | 9 | 0 | 0/20 | 0/20 |
| Cross Index | 21:17:25 | 1/10 | 9 | 0 | 0/20 | 0/20 |

All four passed observed-option evidence validation. All four still need at least three valid walk-forward folds, at least 20 OOS trades, mean OOS net expectancy ≥₹15, an adjusted t-statistic meeting the seven-trial threshold (approximately 2.6364), ≥50% positive folds and a traded, net-positive untouched holdout. Momentum, Reversion and Cross Index also lack sufficient observations for development profit factor ≥1.15, drawdown below ₹5,000 and stable parameter sensitivity. Volatility passed those three development checks in this sample. There are currently no qualifying folds. The existing split needs at least five complete sessions for three folds. Reaching five does not ensure the remaining checks pass.

Stage B begins with confirmed forward closes under the verified Stage A digest. It needs ≥20 trades, mean net expectancy ≥₹10, profit factor ≥1.15, t-statistic ≥1.65 and drawdown below ₹5,000. A failed forward assessment suspends further entries. No real-money path was enabled.

## Execution and readiness verification

- **Actual read-only checks.** At 21:12 IST the isolated preflight passed with a FYERS quote and verified December 16 master, 6,812 master entries and 1,517 exact MegaBull mappings. The authenticated transport permitted only the three GETs for orders, positions and instrument metadata. The public download carried no API key. Account reconciliation succeeded on the first attempt. There were zero rejected paired receipts. These after-hours checks establish connectivity and the prior session's identity. They cannot verify tomorrow's books.
- **Synthetic execution.** Eleven complete synthetic sessions in a disposable database produced 21 out-of-sample trades and a valid Stage A pass using the real evaluator. Explicit Paper mode initially blocked with no eligible strategy. The original runtime became eligible after changed-only qualification and a separate reader also verified persistence. The next simulated session was later than the entire assessment cohort. A provider interruption invalidated preflight. Recovery required fresh reconciliation. The same runtime then submitted a mock entry, reconciled mock fills, closed once, and idempotently registered one Stage B trade and two journal legs. No restart, preset Stage A eligibility or completed Stage B was required for that first forward trade.
- **Operational path.** Startup, rollover and square-off or EOD trigger the assessment scheduler. The worker verifies or updates the registry and the runtime's eligible set. Entries still require the matching registered report, current Stage B status, actual Paper mode, current preflight and date, entry window, fresh books and completed bars, exact mapped contract and lot size, liquidity, capital, risk room, synchronized audit and ledger, duplicate prevention and reconciliation. Failure blocks entry. No order is promised on a scheduled date.
- **Interfaces.** The shared read-only view reports policy identity, monetary caps and remaining allowances, evidence, evaluation counts, hypothetical plans, feasibility, assessments, OOS, forward progress and current blockers. Previous or unknown policy evaluations are flagged. The genuine Telegram command rendered 3,852 characters locally in one message, without transmission or checkpoint modification. The dashboard/CLI loopback check used an isolated runtime. The Portfolio bars rendered 50% of the daily cap for a ₹1,500 loss and 20% of baseline drawdown for the same loss. Future EOD reports include the shared qualification snapshot, policy identity, readiness blockers and remaining limits. Historical reports retain their original meaning.

## Regression results and change inventory

**260 unique tests passed.** PostgreSQL-enabled discovery executed 260 tests in 98.180 seconds with 245 passes and 15 protected tests skipped. The separate read-only protected run passed all 15 in 57.531 seconds. An intermediate run exposed an outdated crossed-book fixture. Its invalid bid now follows the ask by one tick. The final runs passed with one third-party aiohttp deprecation warning.

Checks covered one-paisa boundaries around planned loss, net ratio, available capital, cumulative drawdown, daily and aggregate risk. They also covered minimum samples, fold consistency, performance thresholds, restart, a subsequent gain after a stop, daily rollover, version compatibility, stale workers, deliberate mode selection, mapping recovery, broker uncertainty, duplicate prevention, forward evidence and closing reconciliation. Python compilation, dependency consistency, configuration checks, dashboard JavaScript, CLI loopback, PowerShell launcher parsing and Git whitespace checks passed. Repository diagnostics found qualification storage ready and verified all eight migration checksums. The local catalog contained 18 audit tables. No schema change was needed.

The workspace started with the prior audits still uncommitted on `main` at `1c08af0`. The cumulative tracked diff covers 30 files (+1,535 / −462) plus 11 untracked files including this report. The following files changed **in this revision**, measured against the already modified worktree.

| Area | Files |
|---|---|
| Limits, qualification, diagnostics | `trading/policy.py`, `trading/validation.py`, `trading/doctor.py` |
| Comparative evidence, shared reporting, EOD and UI | `trading/risk_comparison.py`, `trading/progress.py`, `trading/runtime.py`, `trading/dashboard.py`, `trading/static/index.html`, `trading/telegram.py` |
| Tests | `tests/test_final_limits.py`, `tests/test_risk_progress.py`, `tests/test_catalog.py`, `tests/test_history.py`, `tests/test_lot_evidence.py`, `tests/test_offline_decision.py`, `tests/test_resilience.py`, `tests/test_session_integration.py` |
| Documentation | `README.md`, `PROJECT_REQUIREMENTS.md`, `DEVELOPMENT_STATUS.md`, `docs/ARCHITECTURE.md`, `docs/OPERATIONS_GUIDE.md`, this report |

Existing sizing, FYERS sampling, opportunity, simulation, portfolio, Paper order, backup and CLI paths already read central settings or the shared report. Earlier provider, ledger, recovery and checkpoint fixes remain intact. The [previous comparison](RISK_AND_RESEARCH_2026-12-16.md) and [initial audit](AUDIT_2026-12-16.md) remain historical references. No credential, raw market file, operator checkpoint or database is in the source diff. No commit or push was made.

## December 17 operating procedure

The local schedule reports a trading day on December 17. This is consistent with the [NSE 2026 F&O holiday circular](https://nsearchives.nseindia.com/content/circulars/FAOP71777.pdf). Check for exceptional exchange notices and the local override file. Launch a single instance under the archive owner's Windows account before 09:00 IST.

```powershell
Set-Location -LiteralPath 'D:\GitHub\Trading-Algorithm'
.\.venv\Scripts\python.exe -m trading doctor
.\scripts\Start-TradingApp.ps1
```

The launcher starts local PostgreSQL if necessary, repeats diagnostics and launches the dashboard in Shadow. Verify qualification storage readiness, heartbeat, current policy and credential status. The following read-only command runs in another PowerShell window while the dashboard is available.

```powershell
Set-Location -LiteralPath 'D:\GitHub\Trading-Algorithm'
.\.venv\Scripts\python.exe -m trading research-status
```

1. Open [the local dashboard](http://127.0.0.1:8765/). Check that Shadow is the default. Compare Strategy Lab, Telegram `/research` and the CLI. The comparison tool `.\.venv\Scripts\python.exe -m trading.risk_comparison` is for pre-holdout development only and refuses cohorts that could expose holdout data.
2. To choose Paper deliberately, confirm flatness and use **9. Controls → Set Paper Mode**. Check the mode and current pre-market blockers. A mode change requests fresh verification. The next eligible cycle must validate the new IST session's FYERS master and quote, MegaBull account and contract mapping. Do not reuse December 16 preflight authority.
3. Expect `no_stage_a_eligible_strategies` while all strategies remain candidates. Research and evidence collection continue. An eligible signal can be handled automatically once Stage A and all operating conditions pass. Switching modes cannot accelerate qualification.
4. Check aligned FYERS receipts from 09:16 through 15:15 IST, entry cutoff at 15:00, square-off at 15:15, and reconciliation, assessment and backup after 15:30. Inspect the new fingerprint and report times. Verify that any outage blocks unsafe orders and that fresh reconciliation is required after recovery.
5. A full unattended session on the revised build, December 17 credentials and market depth, live Telegram delivery and actual Paper broker fill behavior remain unverified. No launch, automatic mode switch or scheduled execution was performed. See the [operations guide](OPERATIONS_GUIDE.md) for recovery procedures.
