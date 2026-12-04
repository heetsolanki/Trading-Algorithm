CREATE DOMAIN trading_audit.sha256 AS text CHECK (VALUE ~ '^[0-9a-f]{64}$');

CREATE TABLE trading_audit.index_capture (
    capture_id trading_audit.sha256 PRIMARY KEY,
    provider text NOT NULL CHECK (provider = 'FYERS'),
    symbol text NOT NULL,
    session_date date NOT NULL,
    raw_sha256 trading_audit.sha256 NOT NULL,
    parquet_sha256 trading_audit.sha256 NOT NULL
);

CREATE TABLE trading_audit.index_replay (
    replay_id trading_audit.sha256 PRIMARY KEY,
    parameters jsonb NOT NULL,
    nifty_capture trading_audit.sha256 NOT NULL REFERENCES trading_audit.index_capture,
    banknifty_capture trading_audit.sha256 NOT NULL REFERENCES trading_audit.index_capture,
    event_count integer NOT NULL CHECK (event_count >= 0),
    events_sha256 trading_audit.sha256 NOT NULL,
    CHECK (nifty_capture <> banknifty_capture)
);
