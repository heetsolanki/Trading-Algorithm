# Risk limits and research reporting, 16 December 2026

## Decision

Keep Shadow as the launch default. The revised ₹1,000 per-trade ceiling expands the range of costed options. Volatility Expansion gained 13 hypothetical selections across the verified archive. Momentum and Cross Index Divergence pass only a narrow 30-unit synthetic grid. Mean Reversion remains mathematically constrained. **None of the four strategies qualifies for Paper.** The archive now includes one complete session. That is insufficient to support performance conclusions.

This change follows the [earlier operational audit](AUDIT_2026-12-16.md). That document describes an earlier in-session snapshot and the previous budget. This report uses the completed December 16 archive. The existing checkpoint showed Paper and post-market processing. The application was neither restarted nor switched. The read-only checks did not write a qualification, consume a holdout, contact Telegram or submit an order.

## Policy and cost verification

| Limit | Earlier | Revised |
|---|---:|---:|
| Initial capital | ₹50,000 | ₹50,000 |
| Maximum planned loss including friction | ₹500 (1%) | ₹1,000 (2%) |
| Minimum net reward per rupee at risk | 2 | 2 |
| Minimum net reward at full risk | ₹1,000 | ₹2,000 |
| Daily loss / aggregate open risk | ₹1,000 / ₹1,000 | ₹1,000 / ₹1,000 |
| Drawdown from initial capital | ₹5,000 | ₹5,000 |
| Concurrent positions / completed trades per day | 1 / 3 | 1 / 3 |

The minimum reward scales with actual planned loss. A plan risking ₹800 needs at least ₹1,600 after costs. For quantity Q, gross loss is Q × (ask − stop bid), gross reward is Q × (target bid − ask). Add entry and stop-exit friction to loss. Deduct entry and target-exit friction from reward. Compare the unrounded net reward against twice the costed loss. Display rounding never authorizes a marginal trade.

The two budget comparisons use the **same current fee schedule**. The prior implementation charged 0.10% STT on sales. The [NSE levy table](https://betanseapi.nseindia.com/static/invest/first-time-investor-sebi-turnover-fees-stt-other-levies) specifies 0.15% of option premium from April 1, 2026. The [NSE March transaction charge circular](https://nsearchives.nseindia.com/content/circulars/FA73061.pdf) allocates ₹3,552.99 per crore to exchange charges and ₹0.01 to IPFT on each side. The combined ₹3,553 is unchanged. Both comparisons also include ₹20 brokerage per order, ₹10 per crore SEBI fees, 0.003% buyer stamp duty and 18% GST on the configured taxable charges. These are planning estimates under the current schedule. Historical contract notes and individual broker billing were not available.

The selector uses the executable ask and bid-derived stop. No separate full-spread charge is added. The existing incremental slippage assumption remains the larger of ₹0.10 per unit and half the observed spread on each leg, with the existing 25 bps fallback and floor when depth is unavailable. Historical exit simulation retains its conservative fallback. A confirmed Paper fill already incorporates execution price variation, so recorded net P&L deducts the actual modeled fees once without subtracting planned slippage again.

**Synthetic boundary example.** A 30-unit lot at ₹123.95 ask and ₹123.75 bid produces a ₹92.80 stop and ₹192.50 target. Entry, stop and target fees are ₹25.27, ₹28.95 and ₹34.69. Incremental slippage is ₹3 per leg. Entry capital is ₹3,746.77. Gross risk of ₹934.50 becomes ₹994.72. Gross reward of ₹2,056.50 becomes ₹1,990.54. The ratio is 2.001106×. There is only ₹1.10 of excess reward over the required ₹1,989.44.

## Synthetic mathematical feasibility

The deterministic sweep uses the existing effective gross targets and stop fractions, ₹0.05 ticks, 30- and 65-unit observed lot sizes, sufficient hypothetical top-of-book quantity, no previous losses, 3% maximum spread, and the same selector, friction and cash checks. The selector floors gross reward/risk at 2.2×, including for strategies whose raw parameter is 2.0. Volatility Expansion uses 2.5×. The sweep permits zero spread for a best case. A passing pair is a price combination, independent of signal generation and actual availability.

| Strategy | Stop / gross | ₹500 | ₹1,000 |
|---|---|---|---|
| MTF Momentum | 25% / 2.2× | No passing pair | 80 pairs at 30 units only, spreads ₹0–₹0.20 |
| Volatility Expansion | 25% / 2.5× | 2,567 pairs at 30 and 373 at 65 | 51,074 pairs at 30 and 10,895 at 65 |
| Mean Reversion | 22% / 2.2× | No passing pair | No passing pair |
| Cross Index Divergence | 25% / 2.2× | No passing pair | Same 80 pairs as Momentum |

Each range below gives independent extrema in INR across passing pairs. Values in different columns need not occur in the same plan. Prices between the extrema may fail on particular ticks.

| Gross / cap / units | Ask premium | Gross loss | Net loss | Gross reward | Net reward | Loss costs / win costs | Net ratio |
|---|---:|---:|---:|---:|---:|---:|---:|
| 2.2 / 1,000 / 30 | 123.95–125.30 | 934.50–939 | 994.72–999.31 | 2,056.50–2,065.50 | 1,990.49–1,999.48 | 60.22–60.31 / 65.96–66.08 | 2.000801–2.001106 |
| 2.5 / 500 / 30 | 44.35–59.05 | 337.50–442.50 | 393.21–499.05 | 844.50–1,107 | 786.50–1,047.52 | 55.71–69.82 / 57.98–72.70 | 2–2.099238 |
| 2.5 / 500 / 65 | 22.75–26.85 | 380.25–435.50 | 443.23–499.01 | 952.25–1,088.75 | 886.63–1,022.44 | 62.98–69.82 / 65.54–72.71 | 2–2.049897 |
| 2.5 / 1,000 / 30 | 44.35–125.30 | 337.50–939 | 393.21–1,000 | 844.50–2,347.50 | 786.50–2,280.94 | 55.71–140.08 / 57.98–145.86 | 2–2.283110 |
| 2.5 / 1,000 / 65 | 22.75–57.40 | 380.25–932.75 | 443.23–1,000 | 952.25–2,333.50 | 886.63–2,260.07 | 62.98–140.83 / 65.54–146.60 | 2–2.260273 |

A separate unpruned check evaluated the 2.2× cases up to the premium bound where even gross loss alone would exceed the cap. **Mean Reversion** peaked at 1.9974898× for 30 units and 1.9746349× for 65. At its best 30-unit pair the ₹995.92 planned loss needs ₹1,991.84 reward. Available reward was ₹1,989.34, a ₹2.50 shortfall. The tighter 22% stop requires greater premium turnover for similar gross risk. **Momentum and Cross Index** peaked at 1.9781531× for 65 units. No target, stop or threshold was relaxed. Their narrow 30-unit opportunity requires practically the full budget.

## Observed evidence and comparative replay

The verified archive had **906 unique paired minutes, zero rejected snapshots**. Each minute binds both indices, executable books and a verified contemporaneous master. December 11 had 0/360, December 14 had 187/360, December 15 had 359/360 and December 16 had 360/360. Weekend dates do not count. Missing intervals are in the earlier audit. All comparisons used observed lot sizes, quote prices, spreads and displayed quantities. Follow-up exit marks were excluded from entries. The independent descriptive replay resets at gaps. Incomplete days do not count toward Stage A.

The first screen tests every available entry contract against each strategy's stop and gross target, independently of direction signals. There are 4,304 contract-minute observations per strategy and budget. They are repeated observations of instruments over time. The second screen evaluates the actual strategy and opportunity logic, including trading window, uncertainty and score. Each strategy had **858 evaluation cycles** under each cap. A cycle can produce signals on both indices. All counts below are ordered **₹500 → ₹1,000**.

| Strategy | Signals | Eligible contract-minutes | Rejected contract-minutes | Eligible options on signals | Hypothetical selections | Unselected signals |
|---|---:|---:|---:|---:|---:|---:|
| MTF Momentum | 91 → 91 | 0 → 0 | 4,304 → 4,304 | 0 → 0 | 0 → 0 | 91 → 91 |
| Volatility Expansion | 59 → 59 | 463 → 856 | 3,841 → 3,448 | 7 → 20 | 7 → 20 | 52 → 39 |
| Mean Reversion | 0 → 0 | 0 → 0 | 4,304 → 4,304 | 0 → 0 | 0 → 0 | 0 → 0 |
| Cross Index Divergence | 7 → 7 | 0 → 0 | 4,304 → 4,304 | 0 → 0 | 0 → 0 | 7 → 7 |

### Exact observed rejection combinations

Each observation appears once. Loss means the applicable planned-loss ceiling, including overlapping daily or aggregate caps. Drawdown denotes a plan exceeding even the full drawdown allowance. Ratio means failure after costs. No other first-screen rejection categories occurred in these books.

| Strategy / cap | Loss alone | Loss + drawdown | Ratio alone | Loss + ratio | All three | Spread |
|---|---:|---:|---:|---:|---:|---:|
| Momentum or Cross Index, each / 500 | 1,202 | 1,812 | 816 | 473 | 0 | 1 |
| Momentum or Cross Index, each / 1,000 | 1,202 | 1,812 | 1,209 | 80 | 0 | 1 |
| Volatility / 500 | 1,675 | 1,812 | 353 | 0 | 0 | 1 |
| Volatility / 1,000 | 1,282 | 1,812 | 353 | 0 | 0 | 1 |
| Reversion / 500 | 1,559 | 1,376 | 877 | 490 | 1 | 1 |
| Reversion / 1,000 | 1,559 | 1,376 | 1,290 | 77 | 1 | 1 |

Among actual signal alternatives, Momentum had 44 loss, 45 loss plus drawdown, 42 → 45 ratio and 4 → 1 joint loss and ratio rejections. Volatility had 35 → 22 loss, 21 loss plus drawdown and 13 ratio rejections. Cross Index had 4 loss, 3 loss plus drawdown and 4 ratio rejections. Mean Reversion generated no signal. Multiple alternative contracts can correspond to a single signal.

All observed passing plans were one 65-unit Volatility Expansion lot. All eligible asks spanned ₹23.05–26.70 previously and ₹23.05–57.20 under the revised cap. The 856 passing observations under the new cap ranged from ₹443.27 to ₹999.97 of planned loss and ₹886.63 to ₹2,260.05 of potential net reward. No other strategy has an observed passing price distribution.

| Selected Volatility plans, min / median / max | ₹500 | ₹1,000 |
|---|---|---|
| Ask | 23.05 / 26.15 / 26.70 | 23.05 / 32.10 / 55.55 |
| Entry capital | 1,529.02 / 1,730.62 / 1,766.38 | 1,529.02 / 2,117.54 / 3,642.48 |
| Gross loss | 380.25 / 429 / 435.50 | 380.25 / 526.50 / 906.75 |
| Net loss | 443.27 / 492.39 / 498.98 | 443.27 / 590.64 / 973.77 |
| Gross reward | 952.25 / 1,072.50 / 1,088.75 | 952.25 / 1,316.25 / 2,265.25 |
| Net reward | 886.67 / 1,006.22 / 1,022.37 | 886.67 / 1,248.575 / 2,192.14 |
| Loss costs | 63.02 / 63.42 / 63.48 | 63.02 / 64.14 / 67.02 |
| Win costs | 65.58 / 66.28 / 66.40 | 65.58 / 67.675 / 73.11 |
| Effective reward/risk | 2.000293 / 2.043893 / 2.049043 | 2.000293 / 2.111133 / 2.251189 |

**Separate portfolio simulation.** Only December 16 was complete. Under each cap the chronological development replay closed one Volatility trade with ₹492.39 planned loss, ₹51.67 modeled charges, ₹13 slippage and ₹172.58 simulated net gain. Closed-equity drawdown was zero for this single observation. Neither configuration had missing marks in that replay. The other three had no trades. There is no supported estimate of profitability, tail loss or future drawdown. The 20 selections are independent research observations, with zero verified forward paper trades.

## Qualification and operational behavior

The real registry held four version 1.0.0 candidates with version 2 assessments, updated at 15:15:08–15:15:12 IST, with no holdout reservations or completed holdouts. All are stale for this revision. A separate current-policy read-only assessment used the single complete day. The observed-data check passed for all four. Volatility also passed development profit factor, drawdown and sensitivity on this limited sample. The other three lack trades to evaluate those three measures. All four lack sufficient walk-forward evidence. No observed failure was reclassified as a pass.

- Stage A requires observed complete sessions and executable marks, at least 3 walk-forward folds, 20 OOS trades, OOS expectancy ≥ ₹15, the multiple-testing-adjusted t threshold (displayed as 2.6364 for this pool), ≥50% positive folds, a positive untouched holdout with trades, profit factor ≥1.15, drawdown below ₹5,000 without breach and stable sensitivity. All four have **0 folds, 0/20 OOS trades and no tested holdout**. With the existing split, at least five complete sessions are needed for three folds. Five sessions alone do not establish the other gates.
- Stage B requires a verified Stage A identity, 20 reconciled forward trades, expectancy ≥ ₹10, profit factor ≥1.15, t ≥1.65 and drawdown below ₹5,000. Each has **0/20**. Paper entry requires Stage A and the existing execution gates. Suspension remains binding. There is no real-money authorization.
- The revised evaluator is version 4. The cost and policy fingerprint is `e6dbacdfb270ec307986ee3304aa5466e1b7f17b7c825cd4d343c91e10da3225`. The strategy IDs, versions, signal logic, effective gross targets, indicators and qualification criteria are unchanged. Assessment digests, reservations, simulation and discovery identities, decision records, portfolio requests, checkpoints and EOD reporting now distinguish policy settings. The existing Stage B ledger verifies the exact Stage A digest and both fill records.
- Loading and rechecking reject old-policy authorization. Changed-only scheduling reassesses unfrozen candidates. Before a candidate is replaced, the previous signed report is checked and retained in the backed-up local qualification history. A consumed holdout remains frozen. A pending reservation stays locked and cannot be completed with a different policy. No migration or operator database reset was needed.
- The remaining planned-risk capacity is the smallest of the trade cap, unconsumed daily allowance, remaining aggregate allowance and remaining baseline drawdown. Profits do not expand the approved ceilings. Premium plus entry costs must fit cash and baseline capital. Execution independently reprices the submitted lot and checks quantity, price ticks and available risk. The separate transactional portfolio also checks marked losses, open risk, outstanding orders, reconciliation and cash. The existing one-position and duplicate rules remain in force. Daily losses and cumulative P&L survive restart. Full daily loss prevents another entry. Gaps, slippage, unavailable liquidity and failed exits can exceed planned risk.
- Telegram `/research`, the local CLI, Research and Strategy Lab share the same progress calculation. It uses verified archive coverage, current-session decision records, a read-only registry and ledger snapshot, the current policy, and the runtime authorization and readiness gates. An unavailable count is shown as unavailable. A stale assessment does not supply current qualification figures. The old process recorded 344 current-day evaluation cycles per strategy under prior settings. Replayed counts across days are separate. No command initiates discovery, qualification, provider probing, order submission or a holdout test.

## Files and verification

The starting worktree already contained the prior audit changes. File comparisons were made against that worktree. Changes in this assignment are grouped below.

| Purpose | Files |
|---|---|
| Risk, costs and execution | `trading/policy.py`, `trading/costs.py`, `trading/opportunity.py`, `trading/execution.py`, `trading/portfolio.py` |
| Simulation, eligibility and persistence | `trading/backtester.py`, `trading/discovery.py`, `trading/validation.py`, `trading/session_evidence.py`, `trading/runtime.py`, `trading/backup.py`, `trading/shadow_research.py`, `trading/doctor.py` |
| New analysis and reporting helpers | `trading/feasibility.py`, `trading/risk_comparison.py`, `trading/progress.py` |
| Interfaces | `trading/dashboard.py`, `trading/static/index.html`, `trading/telegram.py`, `trading/__main__.py` |
| Tests | `tests/test_risk_progress.py`, `tests/test_catalog.py`, `tests/test_history.py`, `tests/test_lot_evidence.py`, `tests/test_offline_decision.py`, `tests/test_session_integration.py`, `tests/test_resilience.py` |
| Documentation | `README.md`, `PROJECT_REQUIREMENTS.md`, `DEVELOPMENT_STATUS.md`, `docs/ARCHITECTURE.md`, `docs/OPERATIONS_GUIDE.md` and this report |

The FYERS sampling heuristic already references the central trade ceiling. Its selection method was preserved. Prices and lot sizes used for managed entries still require exact verified master terms. Provider recovery logic, prior master checks, position supervision, audit retries, the forward ledger and backup protections were retained.

**254 unique tests passed.** PostgreSQL-enabled discovery ran 254 tests in 106.671 seconds. It passed 239 and skipped the protected group. The separate protected-data run passed all 15 in 64.041 seconds. One third-party aiohttp deprecation warning remains. New tests include one-paisa risk and reward boundaries, whole lots, taxes, tick rounding, affordability, aggregate and remaining loss limits, restart recovery, stale authorization, locked holdouts, candidate history preservation, reporting consistency and missing data. The suite also exercises provider interruptions with mock execution and disposable databases. The historical comparison repeated identically. No broker-side test was performed.

The repository doctor reported healthy with qualification storage ready. Read-only PostgreSQL checks confirmed eight migration checksums and 18 tables. Compilation, dependency checks, policy validation, dashboard JavaScript parsing, Strategy Lab rendering and Git whitespace checks passed. Generated Telegram text was checked locally. Delivery to a real chat was intentionally excluded.

Local `main` is based on `1c08af0`. The cumulative working tree includes both assignments, with 30 tracked files changed (+1,444 / −431) and nine untracked files including the two reports. No commit, push, credential change, live database change or operational restart was made.

## Launch and next session

1. Verify that the previous session has settled flat and the EOD report and backup are intact. Avoid concurrent writers. On the next controlled launch run `.\.venv\Scripts\python.exe -m trading doctor` and `.\scripts\Start-TradingApp.ps1` under the archive owner's account. Confirm Shadow, ₹1,000 max risk and 2× minimum net reward.
2. Check the new assessment timestamps, policy fingerprint and candidate history. An eligible strategy still needs a verified report, a matching contract, current decision inputs, account reconciliation, and every risk and execution check. Investigate a reserved or stale frozen holdout without clearing it.
3. Compare Telegram `/research`, Strategy Lab and `.\.venv\Scripts\python.exe -m trading research-status` with the dashboard running. Check current minute counts, separate historical and current results, stale or pending states and Paper blockers. The read-only comparison is available with `.\.venv\Scripts\python.exe -m trading.risk_comparison` during pre-holdout development. It refuses completed cohorts once a holdout could be exposed.
4. Watch the 09:16–15:15 IST receipt grid, actual contract sizes and depth, refreshed provider checks, and automatic recovery. Recheck square-off, EOD, ledger consistency and the backup. Validate overnight restoration of cumulative losses and the new session reset of daily counters. A full session running this revised build, actual broker fill behavior and statistically adequate performance evidence remain outstanding.
