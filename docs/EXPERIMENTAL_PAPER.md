# Experimental paper execution and comparative research

## Authorization at entry

The previous runtime removed every strategy without a verified Stage A pass before scoring. It also required the selected registry row to be `paper_entry_eligible` before submitting. The December 17 closing report counted 382 decisions with the Stage A blocker.

Shadow evaluates signals without submitting orders. Paper considers registered candidates with a verified enrollment manifest or a current, digest-verified assessment, matching identity, parameters and risk policy. Fresh enrollment uses a separate registration digest and leaves the Stage A digest null while assessment is pending. An assessment with insufficient trading evidence can authorize experimental execution. Damaged records, incompatible assessments, failed evidence verification, operator restrictions, interrupted holdouts and Stage B suspensions block authorization. The startup worker assesses new identities automatically. Genuine FYERS data, a matching MegaBull instrument, executable depth, whole-lot risk, account reconciliation, session ownership, operating controls and the entry window still govern submission.

The final entry takes a shared lock on the selected registry row, checks it against the authorization used in scoring, and records the class before the broker call. A persistent minute-based intent protects ambiguous submissions across retries. A qualified entry carries the Stage A digest. An experimental entry carries its candidate registry digest and a null Stage A digest. Close processing verifies both fill receipts. Only an entry with the qualified class and matching Stage A digest enters that strategy version's Stage B sample. Live authorization remains disabled.

## Strategies and premium evidence

All eight default strategies use version `1.0.0`. Each dual version inherits its baseline's index evaluation, stop, target and settings. Its parameters additionally specify `warmup_minutes=5`. Five consecutive samples provide a short trend, a prior comparison range or a reversal sequence while limiting exposure to contract turnover. This is a predeclared research choice. Its predictive value remains unmeasured.

| Baseline ID | Dual-view ID | Confirmation for either long CE or long PE |
| --- | --- | --- |
| `mtf_momentum_v1` | `mtf_momentum_dual_v1` | Current bid exceeds the first ask and the last three midpoints rise consecutively. This requires an executable gain and continuing premium momentum. |
| `vol_expansion_v1` | `vol_expansion_dual_v1` | Current bid exceeds every prior ask and the current absolute spread stays within the prior maximum. A rising ask alone cannot satisfy the breakout. |
| `mean_reversion_v1` | `mean_reversion_dual_v1` | An interior midpoint falls below the initial midpoint, the penultimate midpoint holds or improves on the preceding sample, and the latest bid crosses the preceding ask. This looks for stabilization after a decline. |
| `cross_index_div_v1` | `cross_index_div_dual_v1` | Current bid exceeds the initial ask and holds or exceeds the preceding bid. This tests directional premium support without requiring a breakout. |

The original index methods and constructor defaults remain unchanged. Each pair shares these settings.

| Family | Index settings | Stop fraction | Configured gross target multiple |
| --- | --- | --- | --- |
| Momentum | Score 0.30, RSI bounds 42 and 72 | 0.25 | 2.2 |
| Volatility expansion | Realized volatility ratio 1.25, z-score 1.4 | 0.25 | 2.5 |
| Mean reversion | RSI thresholds 28 and 72 | 0.22 | 2.0 |
| Cross-index divergence | Minimum correlation 0.55, minimum spread 0.0025 | 0.25 | 2.0 |

The existing scorer applies a gross target floor of 2.2 before the net reward test. The confirmation constructor also supports four samples for separately versioned experiments. The registered defaults use five throughout. There is no new environment variable or credential.

These thresholds are relative to the contract's observed spread. Each decision records the sample count, individual condition results, sampled bids and asks, and midpoint return where available. The confirmation module keeps at most five observations per active identity. It keys on index, symbol, side, strike, expiry, FYERS token and master digest. A gap restarts warm-up. Repeated minute observations cannot advance it. A restart also requires fresh warm-up. Samples represent executable-book snapshots. The protocol uses no premium OHLC, synthetic volume, estimated Greeks or BSM prices. A parameter change requires a distinct registry version before it can accumulate comparable evidence.

The scorer evaluates up to twelve nearest matching strikes per signal. It applies the existing cost and risk model to each. A confirmed farther strike can win when a nearer one fails. The score weights confidence at 35%, one minus uncertainty at 25%, liquidity at 20%, strike fit at 10% and normalized net reward-to-risk at 10%. The shared portfolio takes the highest opportunity score rounded to four decimals, then the ascending strategy ID and symbol for exact ties. This deterministic tie rule can favor one variant on the shared account. Use isolated accounts for comparative performance. Research-only follow-up marks cannot enter as newly discovered contracts.

Actual positions receive the first monitoring call. The normal candidate books come next. Active simulation positions precede overlapping signal studies in the follow-up queue. Follow-ups deduplicate symbols, cap attempts at six, stop starting requests after a five-second budget or late in the minute, and reserve daily request capacity for the remaining session. In-flight network latency can still cost a minute. A missing bid or inadequate exit depth remains an evidence gap.

## Five evidence categories

1. Observed historical replay uses the same premium feature builder and scorer. Only complete verified sessions enter formal qualification.
2. Individual signal studies can overlap. Their gross changes describe a selected option. A baseline study records its dual variant's rejection when both evaluated the same contract. Gaps terminate the study without an invented result.
3. Independent forward accounts have separate cash, daily P&L, completed-trade counts and one hypothetical position per version, parameter digest and policy. Entries use an observed ask. Exits require an observed, sufficiently deep bid for the held identity. Charges and slippage apply to both legs. A missing mandatory exit remains unresolved and prevents further entries in that account.
4. Actual experimental paper performance comes from broker-confirmed fills on the shared account.
5. Qualified forward paper performance uses the entry-time Stage A cohort. The account-level cash and risk limits span both paper classes.

Starting capital is ₹50,000. The approved limits are ₹1,500 planned risk, ₹1,500 aggregate exposure, ₹3,000 daily loss, ₹7,500 baseline drawdown, one simultaneous position and three completed trades per day. The minimum net reward is twice planned risk. New entries close at 15:00 IST and mandatory square-off begins at 15:15. Reconciliation determines actual closure. The portfolio simulation and backtester use the existing fee and slippage routines. Genuine paper results use broker fill prices and modeled fees.

## Qualification, persistence and reporting

The minimum complete-session count follows from seven evaluation days at three completed trades per day, one preceding development day, and the rounded 25% holdout allocation. Ten complete sessions can supply the required twenty OOS trades. Actual eligibility also requires three folds, ₹15 net OOS expectancy, profit factor 1.15, 50% positive folds, adjusted significance, sensitivity, drawdown below ₹5,000, and a profitable traded holdout. The evaluator checks development performance before reserving the holdout. A completed rejection freezes the version. Stage B retains its twenty-trade minimum and performance checks.

Assessment format 5 accounts for the enlarged discovery family and the revised holdout readiness checks. The worker reassesses compatible unfrozen candidates at startup, rollover, square-off and EOD. Older frozen results retain their original evidence and require a new version for a new experiment. Strategy Lab identifies new incomplete evidence and new complete sessions alongside the last assessment time and metrics.

Migration 009 installs automatically on the first registry initialization. It adds `paper_entry_intent` for the pre-submission authorization, a class constraint on the JSON-backed ledger and `closing_assessment` for the EOD supplement. The PostgreSQL constraint uses `NOT VALID` to avoid rewriting or requiring immediate revalidation of legacy rows. New writes must satisfy it. The reader verifies matching intent, journal and ledger records and rejects conflicting retries. The backup exporter includes both new tables and any supplements already written at backup time. Previous migration checksums and historical payloads are preserved. Legacy ledger entries can be read under the original requirement for a Stage A digest. New records carry authorization and contract details in the position, close and journal. The checkpoint records a pending intent before entry and an uncertain exit before transmission. Recovering a tracked position still requires reconciliation and keeps the entry latch active. An operator who restarts in Shadow with an unresolved paper position must return to Paper for exit monitoring.

The EOD financial report can close while assessment is pending. The assessment worker writes a versioned supplement under the financial report's digest in PostgreSQL and in a companion JSON file. Retries reuse the stored supplement. Audit & Logs and Telegram can report its completion. Per-class sample sizes, expectancy, costs, drawdown and regime breakdown accompany the shared account totals. The Research Analytics comparison groups baseline and dual variants by family.

## Verification and next session

Before editing, the December 17 financial report was final and reconciled, with zero unresolved orders and positions. The session owner lock was free. Historical archive inspection found two complete sessions, December 16 and 17. Respectively, 1,466 of 2,368 and 1,678 of 2,600 sampled contract observations had a five-minute history. Counts include repeated observations of a contract across different minutes. They do not establish how often a risk-screened signal will have sufficient history.

Read-only after-hours checks authenticated to FYERS and MegaBull. The partial-session replay found 359 paired minutes on December 15, eleven individual hypothetical selections, five observed stop-loss outcomes and six insufficient-exit-evidence outcomes. The replay and software fixtures establish no profitability claim. Real-session latency, fills, rejection frequency, and qualified forward results require prospective observation.

The read-only replay of December 16 and 17 returned insufficient data for each strategy, zero rejected paired snapshots and no missing held-contract marks. No holdout was consumed. Development trades are shown below. These counts may overlap across strategies.

| Family | Baseline | Dual view |
| --- | ---: | ---: |
| Momentum | 1 | 1 |
| Volatility expansion | 2 | 2 |
| Mean reversion | 0 | 0 |
| Cross-index divergence | 1 | 0 |

These two days cannot measure whether confirmation improves outcomes or delays entry. Compare entry times on matching underlying and side in the simulation records, then examine net results and drawdowns per account. Use the separate priced and unpriced signal counts to assess rejections. A gross gain on a rejected signal may disappear after costs. A position with a missing mark can be observed again later in the same day, but its intraminute path remains unknown.

## Automated and integration verification

All 270 distinct tests passed across two database configurations on December 17. The Windows Python unittest discovery run took 83.006 seconds and passed 255 tests, with 15 protected archive tests skipped by design. The separate read-only run of `test_observed_features.py` against the original catalog passed all 15 in 78.192 seconds. The main run emitted an aiohttp deprecation warning for ByteString. No dependency was changed.

- Isolated PostgreSQL tests upgraded a schema 8 ledger twice and checked its original payload. They exercised restricted and damaged registrations, duplicate minute claims, restart with an outstanding buy, changed authorization, conflicting fills, idempotent close synchronization, pending and completed assessments, and a digest-bound EOD supplement.
- A simulated experimental order reached the mocked MegaBull client before Stage A, survived restart, and closed after suspension. Its Stage B count remained zero. A separate eleven-session software fixture produced 21 out-of-sample trades and passed Stage A. A later confirmed paper close supplied exactly one forward observation.
- Tests also covered stale and missing books, delayed provider reads, ambiguous order writes, stop and square-off handling, portfolio constraints, interrupted assessment, archive rejection, evidence growth, chronological confirmation, competing signals and baseline parameter parity. Reversing tied candidates produced the same selected strategy.
- The JavaScript parsed in Node. Running the dashboard renderers against a temporary runtime with a minimal DOM produced eight Strategy Lab cards and eight comparison rows. Telegram formatting and command handling were tested locally. No external notification or order was sent during verification.
- The previous session was closed and reconciled before edits. No production schema migration, reset, historical rewrite, strategy promotion, or credential change was performed. The repository retains prior migrations and all existing evidence. Only disposable test databases were used for database writes.

The workstation still needs a market-hours check of provider freshness, instrument availability, quota, order acknowledgements, fills and intraday closure. The financial report can precede the assessment supplement. A backup generated before the supplement will include it only on a subsequent backup. After a failed exit or an ambiguous submission, verify the actual account and retain the intervention block until reconciled. The software contains no real-money submission path.

## Files changed

| Area | Files |
| --- | --- |
| Added | `trading/option_confirmation.py`, `trading/migrations/009_paper_provenance.sql`, `tests/test_option_confirmation.py`, `docs/EXPERIMENTAL_PAPER.md` |
| Execution and persistence under `trading/` | `runtime.py`, `execution.py`, `paper_ledger.py`, `catalog.py`, `doctor.py`, `backup.py` |
| Research under `trading/` | `strategies.py`, `opportunity.py`, `discovery.py`, `shadow_research.py`, `backtester.py`, `risk_comparison.py`, `session_evidence.py`, `validation.py` |
| Reporting under `trading/` | `progress.py`, `reporting.py`, `dashboard.py`, `static/index.html`, `telegram.py` |
| Updated tests under `tests/` | `test_autonomous_platform.py`, `test_catalog.py`, `test_risk_progress.py`, `test_session_integration.py` |
| Updated guides | `README.md`, `DEVELOPMENT_STATUS.md`, `docs/ARCHITECTURE.md`, `docs/OPERATIONS_GUIDE.md` |

## Next market session

From Windows PowerShell, run

```powershell
Set-Location -LiteralPath 'D:\GitHub\Trading-Algorithm'
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Start-TradingApp.ps1
```

Open **9. Controls → Set Paper Mode** for the session. Review the provider, mapping, reconciliation, market phase and registry checks in Overview. Each subsequent entry receives its authorization class automatically. Leave the application running through the closing report and assessment supplement.
