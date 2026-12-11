CREATE TABLE trading_audit.experiment_attempt (
    attempt_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    specification_sha256 trading_audit.sha256 NOT NULL,
    specification jsonb NOT NULL,
    started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at timestamptz,
    outcome text CHECK (outcome IN ('completed', 'failed')),
    failure_phase text CHECK (failure_phase IN ('evaluation', 'recording')),
    experiment_sha256 trading_audit.sha256 REFERENCES trading_audit.strategy_experiment,
    CHECK ((finished_at IS NULL) = (outcome IS NULL)),
    CHECK ((failure_phase IS NOT NULL) = (outcome IS NOT DISTINCT FROM 'failed')),
    CHECK ((experiment_sha256 IS NOT NULL) = (outcome IS NOT DISTINCT FROM 'completed'))
);
