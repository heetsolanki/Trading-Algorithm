# Architecture Overview

## Paper authorization and forward evidence

The session owner runs one shared order manager. Registry verification supplies experimental candidates and formally qualified identities to the same scorer. A final PostgreSQL row lock serializes entry authorization against lifecycle changes. Each risk-screened eligible contract can undergo premium confirmation before arbitration. The separate research loop evaluates every strategy against the same sampled books and persists its own hypothetical account in the runtime checkpoint. Migration 009 adds a pre-submission intent table, a ledger provenance check and a closing-assessment supplement keyed by financial report digest. [Entry, replay and recovery protocol](EXPERIMENTAL_PAPER.md)


**Trading-Algorithm** is a Python modular monolith built for autonomous, market-driven paper trading of NIFTY and BANKNIFTY index options (`BUY CE` / `BUY PE` only). Live trading pathways are deliberately omitted.

## Architectural Principles

1. **Market Truth**: Original FYERS and NSE responses are archived byte-for-byte (`var/history`, `var/listings`, `var/expired-options`, `var/contracts`, `var/live`) with SHA-256 receipts. Estimated values (BSM IV/Greeks or disclosed option proxies) are strictly labeled as estimates and separated from observed market data.
2. **Simplicity-First Monolith**: Single Python codebase (`trading/`), standard library `ThreadingHTTPServer` dashboard (`127.0.0.1:8765`), DuckDB for analytical replay, PyArrow/Parquet for immutable columnar storage, and PostgreSQL (`trading_audit` schema, migrations 001–009) for transactional state and audit trails.
3. **Zero AI Runtime Dependency**: All quantitative indicators, regime classification, BSM pricing, logistic ML direction models, strategy discovery, walk-forward validation, opportunity scoring, and risk enforcement execute locally with zero dependence on external AI services.

## Module Inventory

| Domain | Modules | Responsibility |
|---|---|---|
| Historical Capture & Validation | `history.py`, `archive.py`, `calendar.py`, `schedule.py`, `contracts.py`, `listings.py`, `expired_option.py`, `alignment.py`, `option_parquet.py`, `option_daily.py`, `replay.py` | FYERS v3 historical capture, NSE calendar & bhavcopy cross-checks, Parquet projection, DuckDB replay |
| Market Intelligence & Options Analytics | `indicators.py`, `options_analytics.py`, `option_confirmation.py` | Multi-timeframe bars (1/3/5/15/30m), EMA/RSI/ATR/Bollinger, regime detection, cross-index correlation/divergence, shock detection, BSM IV & Greeks, option-chain analytics |
| Research, Backtesting & Qualification | `costs.py`, `strategies.py`, `session_evidence.py`, `shadow_research.py`, `backtester.py`, `discovery.py`, `validation.py`, `index_features.py`, `index_outcomes.py`, `index_baseline.py`, `index_experiment.py`, `index_sensitivity.py`, `index_comparison.py`, `qualification.py`, `holdout.py`, `index_holdout.py` | NSE F&O statutory cost model, long-option strategies, chronological backtester, ML logistic challenger, diversity check, walk-forward + sensitivity + holdout + Stage A/B qualification |
| Opportunity, Risk & Paper Execution | `policy.py`, `portfolio.py`, `lot_evidence.py`, `opportunity.py`, `megabull.py`, `execution.py`, `paper_ledger.py` | Approved ₹50,000 / ₹1,500 risk policy, transactional risk ledger, strike selection, explainable decision records, MegaBull (`api.megabull.in`) order lifecycle & reconciliation |
| Operations, Recovery & UI | `live_data.py`, `runtime.py`, `catalog.py`, `recovery.py`, `backup.py`, `storage.py`, `doctor.py`, `dashboard.py`, `static/index.html` | Read-only FYERS live data + rate limiting, shadow/paper controller, crash recovery, full backups, diagnostics, 9-section browser dashboard |

## Data Flow & Isolation Boundaries

```
[FYERS Read-Only Data] ──▶ [Validation & Archive] ──▶ [Market Intelligence & Options Analytics]
                                                                 │
                                                                 ▼
[Research & Discovery] ──▶ [Registry & assessment status]      ──▶ [Opportunity Scoring]
   (Zero Exec Access)                                            │
                                                                 ▼
                                                     [Central Risk Policy & Portfolio Ledger]
                                                                 │ (Only if approved)
                                                                 ▼
                                                     [MegaBull Paper Execution Engine]
```
