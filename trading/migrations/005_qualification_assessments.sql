CREATE TABLE trading_audit.qualification_assessment (
    qualification_sha256 trading_audit.sha256 PRIMARY KEY,
    experiment_sha256 trading_audit.sha256 NOT NULL REFERENCES trading_audit.strategy_experiment,
    assessment jsonb NOT NULL CHECK (
        assessment @> '{"qualification":"candidate","stage_a_eligible":false,"stage_b_qualified":false,
                        "decision":"NO TRADE","entries_enabled":false,"evidence":"DEVELOPMENT ONLY"}'::jsonb
        AND assessment ? 'experiment_sha256' AND assessment->>'experiment_sha256' = experiment_sha256
    ),
    recorded_at timestamptz NOT NULL DEFAULT now()
);
