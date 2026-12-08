CREATE TABLE trading_audit.portfolio_snapshot (
    evidence_id trading_audit.sha256 PRIMARY KEY,
    observed_at timestamptz NOT NULL UNIQUE,
    snapshot jsonb NOT NULL
);

CREATE TABLE trading_audit.portfolio_check (
    intent_id uuid PRIMARY KEY,
    request jsonb NOT NULL,
    result jsonb NOT NULL CHECK (result @> '{"entries_enabled":false}'::jsonb)
);

CREATE TABLE trading_audit.portfolio_control (
    singleton boolean PRIMARY KEY CHECK (singleton),
    evidence_id trading_audit.sha256 REFERENCES trading_audit.portfolio_snapshot,
    reconciler uuid,
    active_intent uuid REFERENCES trading_audit.portfolio_check,
    uncertain boolean NOT NULL DEFAULT true,
    daily_stop boolean NOT NULL DEFAULT false,
    intervention_required boolean NOT NULL DEFAULT false
);

INSERT INTO trading_audit.portfolio_control (singleton) VALUES (true);
