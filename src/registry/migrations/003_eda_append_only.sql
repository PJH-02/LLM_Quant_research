-- EDA attempts are evidence of how much was searched: corrections are new rows.
BEGIN IMMEDIATE;
CREATE TRIGGER IF NOT EXISTS trg_eda_requests_no_update BEFORE UPDATE ON eda_requests
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_eda_requests_no_delete BEFORE DELETE ON eda_requests
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_eda_requests_no_replace BEFORE INSERT ON eda_requests
WHEN EXISTS (SELECT 1 FROM eda_requests WHERE seq_id = NEW.seq_id)
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_eda_queries_no_update BEFORE UPDATE ON eda_queries
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_eda_queries_no_delete BEFORE DELETE ON eda_queries
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_eda_queries_no_replace BEFORE INSERT ON eda_queries
WHEN EXISTS (SELECT 1 FROM eda_queries WHERE seq_id = NEW.seq_id)
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
INSERT INTO schema_migrations (version, name, applied_at_utc)
SELECT 3, '003_eda_append_only', strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
WHERE NOT EXISTS (SELECT 1 FROM schema_migrations WHERE version = 3);
COMMIT;
