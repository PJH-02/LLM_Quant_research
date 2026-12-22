BEGIN IMMEDIATE;
CREATE TRIGGER IF NOT EXISTS trg_skill_proposals_no_update BEFORE UPDATE ON skill_proposals
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_skill_proposals_no_delete BEFORE DELETE ON skill_proposals
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_skill_proposals_no_replace BEFORE INSERT ON skill_proposals
WHEN EXISTS (SELECT 1 FROM skill_proposals WHERE seq_id = NEW.seq_id)
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
INSERT INTO schema_migrations (version, name, applied_at_utc)
SELECT 2, '002_skill_proposals_append_only', strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
WHERE NOT EXISTS (SELECT 1 FROM schema_migrations WHERE version = 2);
COMMIT;
