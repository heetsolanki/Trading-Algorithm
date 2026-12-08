CREATE TABLE trading_audit.offline_decision (
    decision_sha256 trading_audit.sha256 PRIMARY KEY,
    replay_id trading_audit.sha256 NOT NULL REFERENCES trading_audit.index_replay,
    report jsonb NOT NULL CHECK (
        report @> '{"decision":"NO TRADE","entries_enabled":false,"evidence":"DEVELOPMENT ONLY"}'::jsonb
    )
);
