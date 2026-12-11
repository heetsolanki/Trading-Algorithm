CREATE TABLE trading_audit.holdout_plan (
    plan_sha256 trading_audit.sha256 PRIMARY KEY,
    manifest jsonb NOT NULL,
    first_session date NOT NULL,
    last_session date NOT NULL CHECK (last_session >= first_session),
    dataset_sha256 trading_audit.sha256 NOT NULL UNIQUE,
    EXCLUDE USING gist (daterange(first_session, last_session, '[]') WITH &&),
    declared_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    started_at timestamptz,
    finished_at timestamptz,
    outcome text CHECK (outcome IN ('completed', 'failed')),
    result_sha256 trading_audit.sha256,
    result jsonb,
    CHECK (manifest @> jsonb_build_object('first_session', first_session, 'last_session', last_session,
                                         'dataset_sha256', dataset_sha256)),
    CHECK ((finished_at IS NULL) = (outcome IS NULL)),
    CHECK (finished_at IS NULL OR started_at IS NOT NULL),
    CHECK ((result_sha256 IS NOT NULL) = (outcome IS NOT DISTINCT FROM 'completed')),
    CHECK ((result IS NOT NULL) = (result_sha256 IS NOT NULL))
);

CREATE TABLE trading_audit.holdout_candidate (
    specification_sha256 trading_audit.sha256 PRIMARY KEY,
    experiment_sha256 trading_audit.sha256 NOT NULL REFERENCES trading_audit.strategy_experiment,
    plan_sha256 trading_audit.sha256 NOT NULL REFERENCES trading_audit.holdout_plan
);
