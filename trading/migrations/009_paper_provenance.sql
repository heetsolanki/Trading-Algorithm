-- Legacy ledger rows carry the Stage A digest required by the original writer.
ALTER TABLE trading_audit.paper_trade_ledger ADD CONSTRAINT paper_entry_class CHECK (
    CASE WHEN payload ? 'execution_class' THEN
        payload ?& ARRAY['policy_sha256','registry_sha256','stage_a_sha256','decision_utc','decision_sha256','contract']
        AND (payload->>'execution_class' = 'experimental_paper' AND payload->'stage_a_sha256' = 'null'::jsonb
             OR payload->>'execution_class' = 'qualified_paper' AND payload->>'stage_a_sha256' = payload->>'registry_sha256')
    ELSE length(payload->>'stage_a_sha256') = 64 END IS TRUE
) NOT VALID;

CREATE TABLE trading_audit.closing_assessment (
    report_sha256 trading_audit.sha256 PRIMARY KEY,
    payload jsonb NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- One immutable claim per decision minute, including rejected or ambiguous submissions.
CREATE TABLE trading_audit.paper_entry_intent (
    intent_id uuid PRIMARY KEY,
    entry_proof jsonb NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK ((entry_proof->>'registry_sha256' ~ '^[a-f0-9]{64}$'
        AND entry_proof->>'policy_sha256' ~ '^[a-f0-9]{64}$'
        AND entry_proof->>'decision_sha256' ~ '^[a-f0-9]{64}$'
        AND (entry_proof->>'execution_class' = 'experimental_paper'
             AND entry_proof->'stage_a_sha256' = 'null'::jsonb
             OR entry_proof->>'execution_class' = 'qualified_paper'
             AND entry_proof->>'stage_a_sha256' = entry_proof->>'registry_sha256')) IS TRUE)
);
