
CREATE TABLE trading_audit.strategy_experiment (
    experiment_sha256 trading_audit.sha256 PRIMARY KEY,
    report jsonb NOT NULL CHECK (
        report @> '{
            "decision": "NO TRADE",
            "entries_enabled": false,
            "evidence": "DEVELOPMENT ONLY"
        }'::jsonb
    ),
    recorded_at timestamptz NOT NULL DEFAULT now()
);
