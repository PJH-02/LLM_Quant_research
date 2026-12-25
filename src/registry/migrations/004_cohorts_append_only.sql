-- Same names and bodies as the triggers LocalCohortManager used to install itself, so a ledger
-- that already has them keeps them.
BEGIN IMMEDIATE;
CREATE TRIGGER IF NOT EXISTS trg_cohorts_no_update BEFORE UPDATE ON cohorts
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_cohorts_no_delete BEFORE DELETE ON cohorts
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_cohorts_no_replace BEFORE INSERT ON cohorts
WHEN EXISTS (SELECT 1 FROM cohorts WHERE seq_id = NEW.seq_id OR cohort_id = NEW.cohort_id)
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
INSERT INTO schema_migrations (version, name, applied_at_utc)
SELECT 4, '004_cohorts_append_only', strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
WHERE NOT EXISTS (SELECT 1 FROM schema_migrations WHERE version = 4);
COMMIT;
