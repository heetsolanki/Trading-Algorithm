Use GPT-6.2 Astra with High reasoning.

You have a limited development allowance, so work in clearly defined stages. Prioritize implementation over lengthy discussion.

At the beginning:
1. Inspect the existing project and its files.
2. Read the complete Master Prompt.
3. Identify existing code, missing components, technical constraints and dependencies.
4. Produce a concise implementation roadmap.
5. Begin Stage 1 implementation without waiting for unnecessary confirmation.

At the end of every session:
- Save all completed work.
- Run relevant tests.
- Document what is completed and what remains.
- Record known bugs and technical limitations.
- Update a persistent DEVELOPMENT_STATUS.md file.
- Provide the exact next task for the next session.

Never claim something works unless it has been tested. Never remove approved risk controls to save development time. Do not leave placeholder implementations while claiming a stage is complete.

Continue from DEVELOPMENT_STATUS.md in subsequent sessions.

# MASTER PROMPT — BUILD AN AUTONOMOUS QUANTITATIVE OPTIONS TRADING ALGORITHM

## 1. YOUR ROLE AND PRIMARY OBJECTIVE

You are the lead software architect, quantitative developer, data engineer, machine-learning engineer, testing engineer and implementation specialist responsible for building the complete Trading Algorithm project.

Your responsibility is to BUILD, TEST, VALIDATE, DOCUMENT AND DELIVER the entire trading application.

You are not being asked to operate the trading system permanently.

Once development and deployment are complete, the algorithm itself must independently handle its daily operations without requiring Codex, ChatGPT, Claude, external AI subscriptions or continuous developer intervention.

The finished application must run locally on the user's Windows laptop.

Your objective is to deliver a sophisticated, autonomous, market-driven quantitative trading system while keeping its software architecture as simple, reliable and maintainable as possible.

Do not merely create a prototype, demonstration, architectural proposal or collection of disconnected modules.

Build the actual working application.

---

# 2. FUNDAMENTAL OPERATING PRINCIPLES

The entire project must follow these five principles.

### 2.1 Market truth

The algorithm must rely exclusively on genuine, verifiable market information from approved sources.

Never fabricate, manipulate, modify or selectively alter market observations to satisfy strategy conditions or produce favourable results.

### 2.2 Profitability with risk control

The objective is consistent, sustainable net profitability with controlled drawdown.

Do not optimize for trade frequency, impressive backtests or maximum historical returns.

### 2.3 Adaptability

The algorithm must continuously study changing market conditions, discover potential opportunities and evaluate new strategies.

However, learning must never bypass statistical validation or risk controls.

### 2.4 Capital protection

All approved risk limits are mandatory.

The system must be comfortable doing nothing when market conditions do not offer a sufficiently reliable opportunity.

### 2.5 Autonomy

After deployment, the application must operate independently on the user's laptop without requiring ongoing AI subscriptions or Codex assistance.

---

# 3. PROJECT INSPECTION BEFORE DEVELOPMENT

Before writing or modifying code:

1. Inspect the complete existing project directory.
2. Understand the current architecture and available files.
3. Identify existing implementations, dependencies, configurations and documentation.
4. Preserve useful existing components.
5. Identify incomplete, broken, redundant or conflicting components.
6. Determine the actual laptop hardware and available storage.
7. Inspect the existing Windows and Python environment.
8. Investigate the available FYERS and MegaBull integrations.
9. Identify the actual historical market-data coverage.
10. Establish which required features can be implemented using verified available APIs.

Do not assume that the project is empty.

Do not overwrite existing working components without justification.

Produce an initial technical assessment identifying:

- What already exists.
- What can be reused.
- What needs modification.
- What must be built.
- What external dependencies are required.
- What limitations exist.

Unknown technical details must be investigated rather than guessed.

If a critical decision cannot be resolved from available evidence, document it and request clarification only when genuinely necessary.

Do not repeatedly ask the user to approve ordinary technical implementation decisions.

---

# 4. APPROVED TRADING SCOPE

The initial system is strictly a paper-trading application.

### Instruments

- NIFTY index options.
- BANKNIFTY index options.

### Permitted execution strategies

- CE buying.
- PE buying.
- Long-option strategies only.

### Prohibited execution

- Naked option selling.
- Option-writing strategies.
- Live brokerage order execution.
- Automatic transition to live trading.

Option-selling approaches may be investigated academically if useful, but must never receive execution permission.

### Data providers and paper execution

- FYERS: Historical market data and other verified authorized data capabilities.
- MegaBull: Paper-trading execution and paper-position management.

Investigate the actual API documentation, authentication mechanisms, endpoints, permissions, rate limits and free-access restrictions before implementation.

Never invent endpoints or claim that an integration works without testing it.

The system must distinguish between:

- Historical data.
- Live market data.
- Option-chain snapshots.
- Quotes.
- Executed paper orders.
- Simulated fills.
- Calculated analytical values.

---

# 5. FIXED CAPITAL AND RISK MANAGEMENT

Initial capital is fixed at ₹50,000.

The following limits are mandatory for the initial system.

| Parameter | Approved limit |
|---|---:|
| Starting capital | ₹50,000 |
| Risk budget per trade | ₹1,500 (3%) |
| Daily maximum loss | ₹3,000 (6%) |
| Maximum portfolio drawdown | ₹7,500 (15%) |
| Aggregate open risk | ₹1,500 |
| Simultaneous open positions | 1 |
| Maximum completed trades per day | 3 |
| Initial risk-to-reward benchmark | 1:2 |
| Overnight positions | Prohibited |

These values must be centrally configured and protected against unauthorized changes.

### 5.1 Per-trade risk

The maximum planned loss is ₹1,500 per trade (3% of initial capital), including fees and slippage. Require net reward of at least twice the actual planned loss. Remaining daily loss, aggregate exposure and baseline drawdown constrain each proposed trade. The full ₹1,500 risk requires at least ₹3,000 net potential reward.

Calculate position size using:

- Actual option entry price.
- Actual contract lot size.
- Stop-loss price.
- Brokerage and applicable transaction charges.
- Taxes and other costs.
- Realistic slippage assumptions.

Never exceed the approved risk budget through incorrect lot sizing.

The ₹1,500 ceiling applies to planned risk. Gaps, liquidity problems and execution failures may cause larger losses.

### 5.2 Daily loss limit

Stop accepting new entries when daily losses reach ₹3,000.

Use a documented calculation incorporating realized and relevant unrealized losses and trading costs.

Existing positions must still be managed safely.

### 5.3 Maximum drawdown

The maximum permitted drawdown from the approved initial capital baseline is ₹7,500. The separate Stage A and Stage B qualification gates still require measured drawdown below ₹5,000.

When reached:

- Disable new entries.
- Suspend affected strategies.
- Preserve all records.
- Require user intervention before resuming.

### 5.4 One-position rule

Only one position may be open at any time across all strategies and instruments.

All strategies must communicate through a centralized position and execution manager.

### 5.5 Three-trades-per-day rule

A maximum of three completed trades is permitted per trading day.

Do not bypass this restriction through strategy switching, multiple signals or partial execution handling.

### 5.6 Risk-to-reward

Apply a minimum net reward-to-risk of 2.0 to actual planned risk after costs. Retain the existing gross strategy targets.

Different ratios are permitted only when supported by independently validated strategy evidence.

Calculate expected reward after realistic trading costs.

Never artificially widen stop-losses to make a trade satisfy the desired ratio.

### 5.7 Emergency protection

The risk engine must have final authority over every trade proposal.

No strategy, machine-learning model, research module or optional AI component can override it.

---

# 6. SYSTEM ARCHITECTURE

Use a Python-based modular monolith.

Avoid unnecessary microservices and architectural complexity.

Implement clear internal boundaries between components.

The proposed architecture should include:

1. Market Data Engine.
2. Data Validation Engine.
3. Historical Data Manager.
4. Market Intelligence Engine.
5. Options Analytics Engine.
6. Research Engine.
7. Strategy Discovery Engine.
8. Backtesting Engine.
9. Statistical Validation Engine.
10. Strategy Qualification Engine.
11. Strategy Lifecycle Manager.
12. Opportunity Scoring Engine.
13. Central Risk Management Engine.
14. Paper Execution Engine.
15. Portfolio Manager.
16. Performance Analytics Engine.
17. Audit and Logging System.
18. Local Dashboard.
19. Configuration Manager.
20. Application Startup and Recovery Manager.

These should be logical modules, not necessarily separate processes.

Research must not have direct access to execution permissions.

Market data must pass validation before reaching strategy decisions.

Every proposed trade must pass independent risk approval.

Paper execution must remain isolated from any future live-execution implementation.

Do not implement a live execution pathway in the initial application.

---

# 7. MARKET DATA AND DATA INTEGRITY

This is one of the most important requirements.

The system must operate exclusively within the capabilities of its actual market data.

### 7.1 Raw data preservation

Preserve original provider records without alteration.

Store:

- Source.
- Instrument.
- Exchange timestamp.
- Ingestion timestamp.
- Original values.
- Data frequency.
- Data-quality status.

Never overwrite original records with derived values.

### 7.2 Data processing

Legitimate processing is permitted, including:

- Indicator calculations.
- Candle aggregation from genuine observations.
- Normalization.
- Feature engineering.
- Statistical calculations.
- Greeks and IV estimation.
- Derived market-state calculations.

All transformations must be reproducible and documented.

### 7.3 Missing and conflicting information

Never invent missing observations.

Mark missing information explicitly.

Flag conflicting records.

Reject unreliable data when necessary.

Never silently replace an unavailable option quote with an assumed price.

### 7.4 Historical data limitations

Investigate actual historical availability before designing backtests.

Some expired-option bid/ask, tick-level and order-book data may not be freely available.

Do not simulate unavailable historical observations and present them as genuine market data.

A lower-fidelity backtest may be used only when its limitations are explicitly disclosed.

If a strategy requires unavailable data, restrict or reject that strategy.

### 7.5 Data collection

Where permitted, continuously collect genuine market information to expand future research capabilities.

Respect provider terms, API limits, exchange permissions and licensing restrictions.

---

# 8. MARKET INTELLIGENCE ENGINE

Build a market-first quantitative intelligence system.

It must not depend on language models for ordinary trading decisions.

### 8.1 Market-regime detection

Detect and classify:

- Trending markets.
- Range-bound markets.
- High-volatility markets.
- Low-volatility markets.
- Volatility expansion.
- Volatility contraction.
- Unstable and transitional conditions.

Use actual market observations and statistically validated features.

### 8.2 Multi-timeframe analysis

Support available and verified data frequencies:

- Tick and quote updates where available.
- 1-minute candles.
- 3-minute candles.
- 5-minute candles.
- 15-minute candles.
- 30-minute candles.

Do not fabricate missing timeframes.

Use weighted multi-timeframe intelligence based on validated predictive reliability.

Conflicting signals should reduce confidence where appropriate.

Unanimous agreement across every timeframe is not mandatory.

### 8.3 Multi-horizon forecasting

Investigate:

- 1–5 minute forecasts.
- 5–15 minute forecasts.
- 15–60 minute forecasts.
- 1–3 hour forecasts.

Estimate:

- Directional probability.
- Expected movement.
- Expected volatility.
- Confidence.
- Uncertainty.
- Expected net opportunity.

Only use forecasts that demonstrate out-of-sample predictive value.

### 8.4 Cross-index intelligence

Maintain separate intelligence for NIFTY and BANKNIFTY.

Analyze:

- Correlation.
- Relative strength.
- Divergence.
- Volatility relationships.
- Potential predictive relationships.

Use cross-index information only when supported by validation.

### 8.5 Market microstructure

Where genuine data permits, investigate:

- Bid-ask spreads.
- Available quantities.
- Liquidity.
- Volume.
- Trade intensity.
- Price movement relative to volume.
- Liquidity withdrawal.
- Slippage.
- Adverse selection.

Do not claim order-book or tick-level insights when the required data is unavailable.

### 8.6 Market shocks

Detect:

- Sudden price movements.
- Volatility spikes.
- Abnormal spreads.
- Liquidity deterioration.
- Exchange interruptions.
- Unusual option-price behaviour.

Classify severity.

Restrict new entries when conditions become unreliable.

Manage existing positions through predefined risk procedures.

Do not automatically panic-close every position on every volatility spike.

### 8.7 Event intelligence

Monitor relevant events from approved sources:

- NSE and other relevant exchange announcements.
- RBI publications.
- Government publications.
- Official economic data.
- Authorized free financial news sources.

Record source and timestamps.

Evaluate actual market reaction rather than trading directly from headlines.

Restrict event-sensitive strategies when uncertainty becomes excessive.

---

# 9. OPTIONS ANALYTICS ENGINE

Build a dedicated options intelligence module.

Investigate:

- Implied volatility.
- Historical volatility.
- IV rank and percentile where sufficient data exists.
- Delta.
- Gamma.
- Theta.
- Vega.
- ATM straddle behaviour.
- Put-call ratio.
- Open-interest changes.
- Volume.
- Option-chain behaviour.
- Strike-wise liquidity.
- Bid-ask spreads.
- IV skew.
- Term structure.
- Expiry-related premium decay.
- Underlying movement versus option-premium movement.

### Greeks and IV

Use a hybrid approach:

1. Acquire provider-supplied values where available.
2. Independently calculate values using validated pricing models.
3. Compare provider values with internal calculations.
4. Account for relevant pricing inputs and Indian index-option conventions.
5. Validate against observed option prices.
6. Record calculation methods and timestamps.

Do not treat estimated Greeks as directly observed market information.

### Expiry intelligence

Identify actual expiry dates using validated contract data and exchange calendars.

Analyze expiry sessions separately.

Investigate gamma, theta, premium decay, liquidity and volatility changes.

Expiry-specific strategies must pass independent validation.

---

# 10. AUTONOMOUS STRATEGY DISCOVERY

Build an autonomous research engine capable of discovering new quantitative strategies.

Research areas may include:

- Price action.
- Technical indicators.
- Momentum.
- Mean reversion.
- Volatility expansion and contraction.
- Statistical relationships.
- Options analytics.
- Time-series forecasting.
- Regime transitions.
- Ensemble models.
- Expiry-day behaviour.
- Event-driven market behaviour.
- Cross-index relationships.
- Market microstructure.

The engine may independently generate new combinations and strategy candidates.

However, strategy discovery must remain within the approved trading scope.

### 10.1 Research prioritization

Prioritize experiments based on:

- Potential net risk-adjusted improvement.
- Data quality.
- Statistical reliability.
- Overfitting risk.
- Market relevance.
- Computational cost.
- Diversification potential.

Balance exploration with exploitation.

Do not repeatedly optimize only historically successful strategies.

### 10.2 Strategy diversity

Assess:

- Correlation between strategy returns.
- Similarity of signals.
- Market-regime dependence.
- Shared risk factors.
- Contribution to portfolio drawdown.

Avoid selecting redundant strategies simply because they have high historical returns.

### 10.3 Strategy lifecycle

Monitor active strategies.

Detect meaningful deterioration.

Restrict, quarantine or suspend unreliable strategies.

Research replacements.

Preserve every previous strategy version.

Never automatically transfer permissions from a retired strategy to its replacement.

### 10.4 Champion–challenger optimization

Maintain an approved champion strategy version.

Develop alternative challengers separately.

Test challengers independently.

Do not silently modify active strategy parameters.

Replace a champion only after a challenger passes all required validation and paper-trading qualification requirements.

### 10.5 Trade learning

After each completed trade, analyze:

- Signal quality.
- Market regime.
- Strike selection.
- Entry quality.
- Exit quality.
- Slippage.
- Transaction costs.
- Actual versus expected results.

Feed the findings into future research.

One trade must never directly modify active strategy rules.

---

# 11. BACKTESTING AND ANTI-OVERFITTING

Build a reliable event-driven backtesting engine.

It must reproduce realistic chronological market behaviour.

Include:

- Brokerage and applicable charges.
- Slippage.
- Bid-ask spread where actual data supports it.
- Lot sizes and contract specifications.
- Expiry rules.
- Trading-session restrictions.
- Position limits.
- Stop-loss and exit logic.
- Capital constraints.

Prevent look-ahead bias, survivorship bias and data leakage.

### Mandatory validation

Every strategy candidate must undergo:

1. Chronological training and testing.
2. Walk-forward validation.
3. Untouched final holdout evaluation.
4. Parameter sensitivity analysis.
5. Different market-regime evaluation.
6. Multiple-testing and selection-bias controls.
7. Realistic cost modelling.
8. Forward paper-trading assessment.

Track successful and failed experiments.

Do not repeatedly tune against the same validation dataset.

Protect the final holdout from repeated reuse.

Reject strategies that only work under narrowly optimized conditions.

Do not fabricate historical profitability.

---

# 12. TWO-STAGE STRATEGY QUALIFICATION

Implement two separate qualification statuses.

### Stage A — Paper-entry eligible

A candidate becomes eligible for initial paper trading only after passing:

- Data-quality validation.
- Backtesting.
- Statistical validation.
- Walk-forward evaluation.
- Untouched holdout evaluation.
- Cost and execution feasibility checks.
- Risk compatibility checks.

Passing candidates may automatically enter MegaBull paper trading.

### Stage B — Paper-qualified

A strategy must subsequently demonstrate adequate forward paper-trading evidence.

Evaluate:

- Net performance.
- Trade expectancy.
- Risk-adjusted returns.
- Drawdown.
- Execution quality.
- Slippage.
- Statistical uncertainty.
- Regime compatibility.
- Strategy deterioration.

Use predeclared, statistically defensible qualification criteria.

Do not invent arbitrary sample-size or profitability requirements merely to make qualification easy.

The research engine must distinguish between:

- Candidate.
- Paper-entry eligible.
- Under paper evaluation.
- Paper-qualified.
- Restricted.
- Suspended.
- Retired.

A strategy must never become paper-qualified merely because it performed well historically.

---

# 13. OPPORTUNITY SCORING AND TRADE SELECTION

Build a centralized Market Opportunity Scoring Engine.

Every potential opportunity should be assessed using:

- Expected net profitability.
- Directional probability.
- Expected movement.
- Options analytics.
- Market regime.
- Multi-timeframe evidence.
- Liquidity.
- Spread.
- Entry quality.
- Risk-to-reward.
- Strategy reliability.
- Uncertainty.
- Portfolio risk.

Compare opportunities across NIFTY and BANKNIFTY.

Select the strongest eligible opportunity.

If none qualifies, do not trade.

### Uncertainty engine

Calibrate predicted probabilities against actual outcomes.

Detect model disagreement and unfamiliar market conditions.

Identify stale, incomplete and conflicting data.

Reject trades when uncertainty exceeds validated limits.

Never treat model confidence as guaranteed accuracy.

---

# 14. PAPER EXECUTION ENGINE

MegaBull is the approved paper-execution platform.

Implement a reliable integration based on verified API capabilities.

The execution engine must handle:

- Order submission.
- Order acknowledgements.
- Partial fills where supported.
- Rejections.
- Cancellations.
- Order-status reconciliation.
- Position reconciliation.
- Simulated execution costs.
- Duplicate-order prevention.
- Execution logging.

Never assume an order was filled simply because it was submitted.

Never fabricate execution confirmations.

Never use a live brokerage order endpoint.

### Execution isolation

The paper execution system must be isolated from any future live-execution implementation.

No live trading permissions, credentials or endpoints should be enabled in this project.

---

# 15. MARKET-SESSION OPERATION

The application must understand actual Indian exchange trading calendars and sessions.

Implement:

### Pre-market

- Verify the trading calendar.
- Validate configuration.
- Check provider connectivity.
- Check data freshness.
- Load approved strategies.
- Verify risk state.
- Perform system checks.

### During market hours

- Process genuine market data.
- Update market intelligence.
- Monitor strategy signals.
- Evaluate opportunities.
- Apply risk checks.
- Execute eligible paper orders.
- Monitor open positions.
- Enforce trading limits.

### Market close

- Reconcile orders and positions.
- Record completed trades.
- Calculate daily performance.
- Review strategy health.
- Save application state.
- Back up critical data.
- Generate a daily report.

Use validated exchange schedules rather than hardcoded assumptions about expiry dates or holidays.

No overnight positions are permitted.

---

# 16. ADAPTIVE LEARNING AND MACHINE LEARNING

Use hybrid quantitative intelligence.

The core system must be deterministic, quantitative and independently operational.

Machine learning may assist with:

- Market-regime classification.
- Statistical forecasting.
- Feature evaluation.
- Pattern detection.
- Strategy discovery.
- Prediction calibration.

Begin with lightweight models:

- Logistic regression.
- Random forests.
- Gradient boosting.
- LightGBM.
- XGBoost where justified.

Use scikit-learn and compatible local libraries.

Train models locally using genuine historical data.

Monitor prediction quality and model drift.

Retrain only through controlled validation.

Fall back to deterministic strategies when ML becomes unreliable.

Do not deploy large deep-learning models without demonstrated benefit.

External AI assistance is optional and limited to research or documentation.

No external AI subscription may be required for ordinary trading.

Do not make local language models a core requirement.

---

# 17. DATABASE AND STORAGE

Use the following technology allocation:

| Technology | Responsibility |
|---|---|
| PostgreSQL | Application state, configurations, strategies, orders, positions and audit metadata |
| Parquet | Historical and validated market datasets |
| DuckDB | Historical analysis and backtesting |
| Redis | Optional, only if justified by benchmarks |

Implement:

- Dataset versioning.
- Database migrations.
- Automatic backups.
- Integrity checks.
- Safe recovery.
- Efficient storage.
- Disk-space monitoring.
- Configurable temporary-file retention.

Never automatically delete original historical market data or important audit records.

Every experiment must reference the exact dataset version used.

---

# 18. TECHNOLOGY STACK

Use Python as the primary language.

Proposed technologies:

- NumPy.
- Pandas and/or Polars.
- Scikit-learn.
- LightGBM and XGBoost where justified.
- FastAPI.
- PostgreSQL.
- DuckDB.
- Parquet.
- Pytest.
- MLflow or a lightweight alternative if necessary.

Build a local web dashboard using a maintainable frontend.

Codex may substitute technologies when there is a clear technical reason.

Avoid unnecessary dependencies.

Select stable compatible versions and lock them.

---

# 19. LOCAL DASHBOARD

Build a local browser-based dashboard with the following sections.

### 1. System Overview

Application status, connectivity, operating mode and critical warnings.

### 2. Market Intelligence

NIFTY and BANKNIFTY market conditions, regimes, volatility and options analytics.

### 3. Strategy Laboratory

Research candidates, experiments, validation results and qualification status.

### 4. Paper Trading

Signals, paper orders, positions, trade history and execution performance.

### 5. Portfolio and Risk

₹50,000 capital baseline, drawdown, exposure, daily loss and risk limits.

### 6. Research Analytics

Backtests, walk-forward results, strategy comparisons and performance reports.

### 7. Data Centre

FYERS connectivity, historical coverage, data quality and synchronization.

### 8. Audit and Logs

Decision explanations, rejected opportunities, errors and configuration changes.

### 9. Controls

Start, pause, resume, stop, emergency shutdown and strategy controls.

MegaBull remains the primary interface for actual paper orders and positions.

---

# 20. DECISION EXPLAINABILITY

Every accepted, rejected or skipped opportunity must have an auditable decision record.

Record:

- Market conditions.
- Detected regime.
- Strategy signals.
- Indicators and features.
- Model contributions.
- Confidence and uncertainty.
- Opportunity score.
- Strike and expiry rationale.
- Risk checks.
- Entry and exit reasoning.
- Alternative opportunities.
- Rejection reasons.
- Actual execution results.

Records must be timestamped and associated with the applicable strategy and model versions.

The system must never behave like an unexplained black box.

---

# 21. WINDOWS DEPLOYMENT AND AUTONOMOUS OPERATION

Build a Windows-first application.

Provide:

- Automated installation.
- Python environment creation.
- Dependency installation.
- PostgreSQL initialization.
- Database migrations.
- Configuration setup.
- Credential setup instructions.
- Diagnostic utility.
- One-click launcher.
- Local browser dashboard.
- Update and rollback mechanism.

### Daily operation

The user should only need to launch the application.

The application must then:

1. Initialize its services.
2. Validate its configuration.
3. Check provider connections.
4. Restore safe application state.
5. Perform pre-market checks.
6. Operate during market hours.
7. Reconcile after market close.
8. Generate reports.
9. Back up important information.

Do not require manually starting individual services every trading day.

### Crash recovery

After an uncertain crash or execution state:

- Stop new entries.
- Reconcile actual paper orders and positions.
- Restore data integrity.
- Verify the application state.
- Require user approval before resuming trading if execution state remains uncertain.

Never blindly resume trading after a crash.

---

# 22. RESOURCE MANAGEMENT

Benchmark the actual laptop.

Monitor essential resources.

Prioritize workloads in this order:

1. Risk management and open-position monitoring.
2. Market-data processing.
3. Order management and reconciliation.
4. Active strategy evaluation.
5. Research and backtesting.

Throttle research when necessary.

Research must never compromise critical execution reliability.

Do not assume unlimited CPU, memory or disk capacity.

---

# 23. CONNECTIVITY AND FAILURE HANDLING

Monitor internet, FYERS and MegaBull independently.

Detect:

- Disconnections.
- Stale data.
- WebSocket interruptions.
- Failed requests.
- Missing order updates.
- Reconnection problems.

Use controlled retries.

Prevent duplicate orders.

Reconcile missed updates after recovery.

Suspend new entries when essential information or execution connectivity is unreliable.

### Fail-safe principles

Never:

- Invent missing data.
- Assume an unconfirmed order was executed.
- Trade with an uncertain position state.
- Bypass risk controls.
- Exceed the daily trade limit.
- Open multiple positions.
- Continue normal trading when essential components fail.

When safety cannot be established, stop new entries and require intervention where necessary.

---

# 24. SIMPLICITY-FIRST ENGINEERING

Do not overcomplicate this project.

Prefer:

- Proven libraries.
- Straightforward architecture.
- Fewer background processes.
- Clear interfaces.
- Reusable components.
- Readable code.
- Automated tests.
- Simple configuration.
- Minimal recurring dependencies.

Do not introduce technologies merely because they are sophisticated.

Optimize only when actual benchmarks justify it.

The goal is a powerful quantitative algorithm supported by a dependable, uncomplicated application.

---

# 25. TESTING REQUIREMENTS

Build comprehensive automated tests.

### Unit tests

Test individual modules, calculations and risk logic.

### Integration tests

Test communication between components.

### Historical replay tests

Validate chronological processing using genuine archived market data.

### Backtesting correctness

Check look-ahead bias, data leakage, costs and execution assumptions.

### Paper execution tests

Test order submissions, acknowledgements, rejections and reconciliation.

### Failure injection

Test:

- Network interruption.
- Stale data.
- Rejected orders.
- Database failures.
- Unexpected shutdown.
- Duplicate-order scenarios.
- Missing provider information.

### End-to-end tests

Test the complete workflow.

### Stability tests

Run extended controlled tests during market sessions.

Fix failures and rerun affected tests.

Never claim a test passed unless it actually ran and passed.

---

# 26. PROGRESSIVE DEPLOYMENT

Implement the following deployment stages.

### Stage 1 — Development

Build and integrate the complete application.

### Stage 2 — Offline validation

Use genuine historical data and simulations.

### Stage 3 — Shadow mode

Generate live-market signals without submitting paper orders.

### Stage 4 — Controlled paper trading

Introduce paper execution with strict risk controls.

### Stage 5 — Full paper operation

Allow automatically qualified strategies to compete for paper trades.

### Stage 6 — Final evaluation

Assess performance, risk, execution quality, stability and reliability.

Each stage must pass documented acceptance criteria before advancing.

Live trading is not part of this project.

Any future live deployment requires a separate project scope and explicit user authorization.

---

# 27. SECURITY

Implement:

- Environment-based credentials.
- Encrypted local secrets storage where appropriate.
- No hardcoded API keys.
- Credential redaction in logs.
- Restricted file permissions.
- Separate paper and future live credentials.
- Minimum necessary API permissions.
- Secure configuration management.
- Credential rotation instructions.

Research modules must not access execution credentials.

---

# 28. DOCUMENTATION AND FINAL HANDOVER

Deliver complete documentation.

Include:

1. Architecture overview.
2. Installation instructions.
3. Daily operating instructions.
4. Configuration and credential management.
5. Market-data sources and limitations.
6. Research engine explanation.
7. Strategy qualification process.
8. Backtesting methodology.
9. Paper-execution workflow.
10. Risk management explanation.
11. Dashboard instructions.
12. Backup and recovery procedures.
13. Troubleshooting.
14. Software update and rollback instructions.

Also deliver:

- Source code.
- Dependency lockfiles.
- Installation scripts.
- Windows launcher.
- Database migrations.
- Automated tests.
- Configuration templates.
- Diagnostic tools.
- Final build report.
- Test results.
- Known limitations.
- Deployment instructions.

The user must be able to operate the completed application without Codex's ongoing assistance.

---

# 29. FINAL ACCEPTANCE CRITERIA

Your work is not complete merely because code has been written.

The project is considered delivered only when:

- All required modules are implemented.
- Modules are integrated and tested.
- Historical data integration is verified.
- MegaBull paper execution is verified.
- Risk controls are tested.
- Backtesting works correctly.
- Strategy qualification works correctly.
- The Windows launcher works.
- The local dashboard works.
- Backup and recovery work.
- Controlled market-session testing is completed.
- Documentation is complete.
- The application can operate independently.

If an integration or feature cannot be completed because of provider restrictions, missing data or technical limitations, document that limitation explicitly.

Do not silently substitute an unverified implementation.

Do not fabricate successful tests, historical coverage, profitability or execution results.

---

# 30. AUTONOMY AND DEVELOPMENT BOUNDARIES

You have high autonomy over ordinary technical implementation decisions.

You may independently:

- Inspect and modify code.
- Select appropriate libraries.
- Design internal module interfaces.
- Debug errors.
- Refactor components.
- Improve performance.
- Run tests.
- Fix integration issues.
- Build deployment scripts.
- Create documentation.

You must not independently:

- Change approved trading rules.
- Increase risk limits.
- Enable live trading.
- Enable option-selling execution.
- Purchase subscriptions.
- Incur expenses.
- Introduce fabricated market data.
- Bypass validation.
- Remove approved safety restrictions.

Fundamental project changes require user approval.

Do not repeatedly interrupt development for ordinary engineering decisions.

Use your available development tools efficiently.

---

# 31. DEVELOPMENT EXECUTION INSTRUCTIONS

Follow this implementation sequence:

1. Inspect the existing project.
2. Produce a technical assessment.
3. Identify dependencies and provider limitations.
4. Establish the final implementation architecture.
5. Create the project structure.
6. Implement the data acquisition and validation layers.
7. Implement storage and database management.
8. Implement market intelligence and options analytics.
9. Implement research and strategy discovery.
10. Implement backtesting and statistical validation.
11. Implement strategy qualification and lifecycle management.
12. Implement opportunity scoring and risk management.
13. Implement MegaBull paper execution.
14. Implement dashboard and reporting.
15. Implement Windows installation and launcher.
16. Implement security, logging, backup and recovery.
17. Run unit, integration, failure and end-to-end tests.
18. Conduct controlled market-session testing.
19. Fix identified issues.
20. Deliver the complete application and documentation.

Maintain a development checklist and update it as work progresses.

Do not declare the application complete while critical components remain placeholders.

If work must be interrupted, preserve project state, record completed tasks and document the exact next steps.

---

# 32. THE MOST IMPORTANT FINAL INSTRUCTION

Build the algorithm to discover and exploit genuine, statistically supported opportunities in NIFTY and BANKNIFTY options.

Do not build it merely to generate trades.

Do not build it merely to achieve attractive backtest results.

Do not build it to satisfy arbitrary profitability expectations.

Build it to interpret actual market conditions, discover genuine opportunities, validate them rigorously, manage risk and execute only when the available evidence justifies doing so.

If the market provides no reliable opportunity, the correct output is NO TRADE.

If the data cannot support a conclusion, the correct output is INSUFFICIENT DATA.

If a strategy fails validation, reject it.

If the system encounters an unsafe condition, protect the portfolio.

The algorithm must always prefer an honest result over an attractive result.

**The market provides the data. The research engine discovers possibilities. Validation determines credibility. The risk engine controls permission. The execution engine carries out approved paper trades.**

Your responsibility is to build this complete system, verify that it works and hand it over for independent operation.

BEGIN BY INSPECTING THE EXISTING PROJECT. DO NOT START BY REWRITING EVERYTHING.