CREATE TABLE trading_audit.strategy_registry (
    strategy_id text NOT NULL,
    strategy_version text NOT NULL,
    lifecycle_state text NOT NULL CHECK (
        lifecycle_state IN (
            'candidate',
            'paper_entry_eligible',
            'under_paper_evaluation',
            'paper_qualified',
            'restricted',
            'suspended',
            'retired'
        )
    ),
    is_champion boolean NOT NULL DEFAULT false,
    parameters jsonb NOT NULL,
    qualification_sha256 trading_audit.sha256,
    qualification_report jsonb,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (strategy_id, strategy_version)
);

CREATE TABLE trading_audit.decision_audit (
    decision_sha256 trading_audit.sha256 PRIMARY KEY,
    as_of_utc timestamptz NOT NULL,
    mode text NOT NULL CHECK (mode IN ('offline', 'shadow', 'paper')),
    decision text NOT NULL,
    payload jsonb NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE trading_audit.paper_order_journal (
    intent_id uuid PRIMARY KEY,
    broker_order_id bigint,
    strategy_id text NOT NULL,
    strategy_version text NOT NULL,
    option_symbol text NOT NULL,
    side text NOT NULL CHECK (side IN ('BUY', 'SELL')),
    qty integer NOT NULL CHECK (qty > 0),
    price numeric(18, 4),
    status text NOT NULL,
    payload jsonb NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE trading_audit.paper_trade_ledger (
    trade_id bigserial PRIMARY KEY,
    intent_id uuid NOT NULL UNIQUE,
    strategy_id text NOT NULL,
    strategy_version text NOT NULL,
    option_symbol text NOT NULL,
    net_pnl_inr numeric(18, 2) NOT NULL,
    gross_pnl_inr numeric(18, 2) NOT NULL,
    costs_inr numeric(18, 2) NOT NULL,
    exit_reason text NOT NULL,
    closed_at_utc timestamptz NOT NULL,
    payload jsonb NOT NULL
);

CREATE TABLE trading_audit.runtime_control (
    singleton boolean PRIMARY KEY CHECK (singleton),
    operating_mode text NOT NULL DEFAULT 'shadow' CHECK (operating_mode IN ('offline', 'shadow', 'paper')),
    paused boolean NOT NULL DEFAULT false,
    emergency_stop boolean NOT NULL DEFAULT false,
    crash_uncertain boolean NOT NULL DEFAULT false,
    active_session date,
    last_phase text,
    last_heartbeat timestamptz,
    state jsonb NOT NULL DEFAULT '{}'::jsonb
);

INSERT INTO trading_audit.runtime_control (singleton) VALUES (true);

CREATE TABLE trading_audit.daily_report (
    session_date date PRIMARY KEY,
    report_sha256 trading_audit.sha256 NOT NULL,
    report jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
