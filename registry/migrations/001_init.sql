-- 001_init.sql: V4.3.1-E1 research ledger (09 §5 "11 table groups" + WQ/budget tables).
-- One SQLite file per zone and per researcher (UD-02); never on a network or sync drive.
-- Idempotent: every object uses IF NOT EXISTS and version 1 is recorded once.
-- Append-only tables reject UPDATE, DELETE and INSERT OR REPLACE (which would silently
-- delete the conflicting row): corrections are new rows that reference the row they
-- supersede (events.supersedes_event_id, verdicts.supersedes_verdict_id,
-- lessons.supersedes_seq_id).
-- Every append-only table either aliases rowid with its INTEGER PRIMARY KEY (so the
-- *_no_replace guard sees any explicit rowid/_rowid_/oid) or is WITHOUT ROWID (events),
-- so no hidden rowid can be used to REPLACE an existing row.
-- Whitespace for "blank" checks is Python's str.isspace() set, spelled with char().

PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

BEGIN IMMEDIATE;

-- ---------------------------------------------------------------------------
-- Ledger bookkeeping
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    applied_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ledger_identity (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    zone TEXT NOT NULL CHECK (zone IN ('ZONE_A', 'ZONE_B', 'ZONE_C')),
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS record_idempotency (
    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
    table_name TEXT NOT NULL,
    idempotency_key TEXT NOT NULL CHECK (length(trim(idempotency_key)) > 0),
    row_seq_id INTEGER NOT NULL,
    record_hash TEXT NOT NULL,
    created_at_utc TEXT NOT NULL,
    UNIQUE (table_name, idempotency_key)
);

-- ---------------------------------------------------------------------------
-- 1. events: append-only generic event log (05 §4)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS events (
    event_id TEXT PRIMARY KEY NOT NULL CHECK (length(trim(event_id)) > 0),
    seq_id INTEGER NOT NULL UNIQUE CHECK (seq_id > 0),
    idempotency_key TEXT NOT NULL UNIQUE CHECK (length(trim(idempotency_key)) > 0),
    zone TEXT NOT NULL CHECK (zone IN ('ZONE_A', 'ZONE_B', 'ZONE_C')),
    event_type TEXT NOT NULL,
    event_timestamp_utc TEXT NOT NULL,
    actor TEXT NOT NULL,
    node_id TEXT NOT NULL,
    campaign_id TEXT NOT NULL,
    silo TEXT NOT NULL,
    spec_hash TEXT NOT NULL,
    policy_version TEXT NOT NULL,
    visibility TEXT NOT NULL,
    causation_id TEXT,
    correlation_id TEXT,
    attempt INTEGER NOT NULL CHECK (attempt >= 1),
    supersedes_event_id TEXT REFERENCES events (event_id),
    schema_version TEXT NOT NULL,
    payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
    event_json TEXT NOT NULL CHECK (json_valid(event_json)),
    created_at_utc TEXT NOT NULL,
    CHECK (supersedes_event_id IS NULL OR supersedes_event_id <> event_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_events_type ON events (event_type);
CREATE INDEX IF NOT EXISTS idx_events_campaign ON events (campaign_id);

-- ---------------------------------------------------------------------------
-- 2. mandates, 3. cycle_plans
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS mandates (
    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
    mandate_id TEXT NOT NULL,
    campaign_id TEXT NOT NULL,
    silo TEXT,
    zone TEXT CHECK (zone IS NULL OR zone IN ('ZONE_A', 'ZONE_B', 'ZONE_C')),
    objective TEXT,
    policy_version TEXT,
    schema_version TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload_json)),
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cycle_plans (
    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
    cycle_id TEXT NOT NULL,
    campaign_id TEXT NOT NULL,
    mandate_id TEXT,
    k_slots INTEGER CHECK (k_slots IS NULL OR k_slots >= 0),
    status TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload_json)),
    created_at_utc TEXT NOT NULL
);

-- ---------------------------------------------------------------------------
-- 4. observations (+ eda_requests, eda_queries, data_opportunities)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS observations (
    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
    observation_id TEXT NOT NULL,
    campaign_id TEXT,
    cycle_id TEXT,
    query_id TEXT,
    silo TEXT,
    regime TEXT,
    window_json TEXT CHECK (window_json IS NULL OR json_valid(window_json)),
    payload_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload_json)),
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS eda_requests (
    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
    eda_request_id TEXT NOT NULL,
    question_id TEXT NOT NULL,
    campaign_id TEXT,
    cycle_id TEXT,
    card_id TEXT,
    card_version INTEGER CHECK (card_version IS NULL OR card_version >= 1),
    operation TEXT CHECK (
        operation IS NULL
        OR operation IN ('extract_state', 'scan_response', 'compare_relationship')
    ),
    statistic TEXT,
    expected_evaluated_cells INTEGER CHECK (
        expected_evaluated_cells IS NULL OR expected_evaluated_cells >= 0
    ),
    adaptive_flag INTEGER NOT NULL DEFAULT 1 CHECK (adaptive_flag = 1),
    status TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload_json)),
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS eda_queries (
    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
    eda_query_id TEXT NOT NULL,
    eda_request_id TEXT NOT NULL,
    evaluated_cells INTEGER CHECK (evaluated_cells IS NULL OR evaluated_cells >= 0),
    status TEXT,
    result_json TEXT CHECK (result_json IS NULL OR json_valid(result_json)),
    payload_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload_json)),
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS data_opportunities (
    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
    opportunity_id TEXT NOT NULL,
    silo TEXT,
    dataset_id TEXT,
    source_card_id TEXT,
    reason TEXT,
    status TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload_json)),
    created_at_utc TEXT NOT NULL
);

-- ---------------------------------------------------------------------------
-- 5. cards (09 §3.2). lifecycle_state may advance, but identity columns are frozen and
--    rows are never deleted, so the root refinement cap (09 §3.6) cannot be rewound.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cards (
    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
    card_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version >= 1),
    root_id TEXT NOT NULL,
    parents_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(parents_json)),
    campaign_id TEXT,
    cycle_id TEXT,
    slot TEXT,
    silo TEXT,
    lane TEXT,
    entry_mode TEXT,
    representation TEXT,
    lifecycle_state TEXT NOT NULL CHECK (lifecycle_state IN (
        'PROPOSED', 'TRIAGED', 'REGISTERED', 'IMPLEMENTED', 'IS_EVALUATED', 'FREEZE_PENDING',
        'FROZEN', 'OOS_EVALUATED', 'LIVE_PILOT_READY', 'REPORTED', 'NEXT_RESEARCH', 'REFINED',
        'REJECTED', 'INVALID', 'EXACT_DUPLICATE', 'DEFERRED', 'BLOCKED_DATA',
        'BLOCKED_CAPABILITY', 'BLOCKED_POLICY', 'BLOCKED_EXECUTION'
    )),
    triage_class TEXT CHECK (triage_class IS NULL OR triage_class IN (
        'HARD_BLOCK', 'READY', 'PROBE_REQUIRED', 'REPLICATION', 'DEFERRED'
    )),
    spec_hash TEXT NOT NULL,
    is_refinement INTEGER NOT NULL DEFAULT 0 CHECK (is_refinement IN (0, 1)),
    route TEXT,
    operator TEXT,
    model_manifest TEXT,
    skill_version TEXT,
    context_mode TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload_json)),
    created_at_utc TEXT NOT NULL,
    UNIQUE (card_id, version)
);
CREATE INDEX IF NOT EXISTS idx_cards_root_campaign ON cards (root_id, campaign_id);

-- ---------------------------------------------------------------------------
-- 6. runs (attempts), trials (N_raw / N_unique / N_hypothesis)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS runs (
    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    attempt INTEGER NOT NULL CHECK (attempt >= 1),
    card_id TEXT,
    card_version INTEGER CHECK (card_version IS NULL OR card_version >= 1),
    root_id TEXT,
    campaign_id TEXT,
    stage INTEGER CHECK (stage IS NULL OR stage BETWEEN 0 AND 5),
    spec_hash TEXT NOT NULL,
    data_manifest_id TEXT,
    code_hash TEXT,
    seed INTEGER,
    budget_reservation_id TEXT,
    policy_version TEXT,
    execution_status TEXT CHECK (
        execution_status IS NULL OR execution_status IN ('VALID', 'INVALID', 'BLOCKED')
    ),
    started_at_utc TEXT,
    finished_at_utc TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload_json)),
    created_at_utc TEXT NOT NULL,
    UNIQUE (run_id, attempt)
);

CREATE TABLE IF NOT EXISTS trials (
    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
    trial_id TEXT NOT NULL,
    run_id TEXT,
    card_id TEXT,
    card_version INTEGER CHECK (card_version IS NULL OR card_version >= 1),
    root_id TEXT,
    campaign_id TEXT,
    N_raw INTEGER NOT NULL CHECK (N_raw >= 0),
    N_unique INTEGER NOT NULL CHECK (N_unique >= 0),
    N_hypothesis INTEGER NOT NULL CHECK (N_hypothesis >= 0),
    payload_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload_json)),
    created_at_utc TEXT NOT NULL,
    CHECK (N_unique <= N_raw)
);

-- ---------------------------------------------------------------------------
-- 7. verdicts (+ scope_verdicts, cohorts). UD-01 is enforced in the schema:
--    INCONCLUSIVE + REJECT needs an economic/insufficient-evidence tag, and
--    REFUTED_IN_SCOPE needs a refutation CI upper bound or evidence reference.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS verdicts (
    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
    verdict_id TEXT NOT NULL UNIQUE,
    supersedes_verdict_id TEXT REFERENCES verdicts (verdict_id),
    run_id TEXT,
    card_id TEXT,
    card_version INTEGER CHECK (card_version IS NULL OR card_version >= 1),
    root_id TEXT,
    campaign_id TEXT,
    stage INTEGER CHECK (stage IS NULL OR stage BETWEEN 0 AND 5),
    execution_status TEXT NOT NULL CHECK (execution_status IN ('VALID', 'INVALID', 'BLOCKED')),
    evidence_status TEXT CHECK (evidence_status IS NULL OR evidence_status IN (
        'SUPPORTED_IN_SCOPE', 'INCONCLUSIVE', 'REFUTED_IN_SCOPE'
    )),
    decision TEXT CHECK (decision IS NULL OR decision IN ('ADVANCE', 'REVISE', 'DEFER', 'REJECT')),
    evidence_class TEXT NOT NULL DEFAULT 'NOT_EVALUATED' CHECK (evidence_class IN (
        'INDEPENDENT_OOS', 'HISTORICAL_PASS', 'NOT_EVALUATED'
    )),
    cohort_id TEXT,
    policy_version TEXT,
    failure_tags_json TEXT NOT NULL DEFAULT '[]' CHECK (
        json_valid(failure_tags_json) AND json_type(failure_tags_json) = 'array'
    ),
    refutation_ci_upper REAL CHECK (
        refutation_ci_upper IS NULL
        OR (
            typeof(refutation_ci_upper) IN ('integer', 'real')
            AND abs(refutation_ci_upper) <= 1.7976931348623157e308
        )
    ),
    refutation_evidence_ref TEXT CHECK (
        refutation_evidence_ref IS NULL OR typeof(refutation_evidence_ref) = 'text'
    ),
    decided_at_utc TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload_json)),
    created_at_utc TEXT NOT NULL,
    CHECK (supersedes_verdict_id IS NULL OR supersedes_verdict_id <> verdict_id),
    -- INCONCLUSIVE + REJECT tag rule: trg_verdicts_evidence_guard (needs json_each).
    CHECK (
        evidence_status IS NOT 'REFUTED_IN_SCOPE'
        OR typeof(refutation_ci_upper) IN ('integer', 'real')
        OR (
            typeof(refutation_evidence_ref) = 'text'
            AND length(trim(refutation_evidence_ref, char(9, 10, 11, 12, 13, 28, 29, 30, 31, 32, 133, 160, 5760, 8192, 8193, 8194, 8195, 8196, 8197, 8198, 8199, 8200, 8201, 8202, 8232, 8233, 8239, 8287, 12288))) > 0
        )
    )
);

CREATE TABLE IF NOT EXISTS scope_verdicts (
    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
    hypothesis_version TEXT NOT NULL,
    scope_json TEXT NOT NULL CHECK (json_valid(scope_json)),
    outcome TEXT NOT NULL CHECK (outcome IN ('REFUTED', 'REJECTED_INCONCLUSIVE', 'SUPPORTED')),
    verdict_id TEXT NOT NULL,
    root_id TEXT,
    campaign_id TEXT,
    recorded_at_utc TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload_json)),
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cohorts (
    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
    cohort_id TEXT NOT NULL UNIQUE,
    evidence_scope_json TEXT NOT NULL CHECK (json_valid(evidence_scope_json)),
    purpose TEXT,
    primary_endpoint TEXT,
    test_count INTEGER CHECK (test_count IS NULL OR test_count >= 0),
    evaluation_at_utc TEXT,
    release_at_utc TEXT,
    frozen_at_utc TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload_json)),
    created_at_utc TEXT NOT NULL
);

-- ---------------------------------------------------------------------------
-- 8. exposures (+ artifact_refs, evidence_warnings)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS exposures (
    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
    exposure_id TEXT NOT NULL UNIQUE,
    evidence_scope_json TEXT NOT NULL CHECK (json_valid(evidence_scope_json)),
    cohort_id TEXT,
    actor TEXT,
    source TEXT,
    exposed_at_utc TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload_json)),
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS artifact_refs (
    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
    artifact_ref_id TEXT NOT NULL,
    exposure_id TEXT,
    run_id TEXT,
    uri TEXT NOT NULL,
    content_hash TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload_json)),
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evidence_warnings (
    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
    warning_id TEXT NOT NULL,
    exposure_id TEXT,
    run_id TEXT,
    warning_code TEXT NOT NULL,
    detail TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload_json)),
    created_at_utc TEXT NOT NULL
);

-- ---------------------------------------------------------------------------
-- 9. lessons, map_cells (+ history)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS lessons (
    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
    lesson_id TEXT NOT NULL,
    supersedes_seq_id INTEGER REFERENCES lessons (seq_id),
    learning_kind TEXT NOT NULL CHECK (learning_kind IN ('MARKET', 'PROCEDURAL')),
    lesson_type TEXT NOT NULL CHECK (lesson_type IN (
        'CLOSED_SCOPE', 'ECONOMIC_REJECT', 'DEV_POSITIVE_PATTERN', 'BOUNDARY_CONDITION',
        'MECHANISM_EVIDENCE', 'COMPETING_EVIDENCE', 'CONTRADICTION', 'EVIDENCE_GAP',
        'IMPL_DEFECT', 'DATA_GAP'
    )),
    hypothesis_version TEXT NOT NULL,
    scope_json TEXT NOT NULL CHECK (json_valid(scope_json)),
    source_runs_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(source_runs_json)),
    failed_prediction TEXT CHECK (
        failed_prediction IS NULL OR failed_prediction IN ('primary', 'auxiliary', 'both', 'none')
    ),
    failure_tags_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(failure_tags_json)),
    claim_type TEXT,
    status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'SUSPECT', 'SUPERSEDED', 'EXPIRED')),
    payload_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload_json)),
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS map_cells (
    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
    silo TEXT NOT NULL,
    mechanism_family TEXT NOT NULL,
    data_category TEXT NOT NULL,
    horizon_bucket TEXT NOT NULL,
    representation TEXT NOT NULL CHECK (representation IN (
        'TargetPositionPolicy', 'OrderEventPolicy', 'MultiLegPolicy'
    )),
    label TEXT NOT NULL CHECK (label IN (
        'UNEXPLORED', 'OPEN', 'HAS_REJECTED_SCOPES', 'ACTIVE_CANDIDATE', 'CROWDED', 'BLOCKED'
    )),
    scope_verdict_refs_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(scope_verdict_refs_json)),
    payload_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload_json)),
    created_at_utc TEXT NOT NULL,
    UNIQUE (silo, mechanism_family, data_category, horizon_bucket, representation)
);

CREATE TABLE IF NOT EXISTS map_cells_history (
    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
    silo TEXT NOT NULL,
    mechanism_family TEXT NOT NULL,
    data_category TEXT NOT NULL,
    horizon_bucket TEXT NOT NULL,
    representation TEXT NOT NULL CHECK (representation IN (
        'TargetPositionPolicy', 'OrderEventPolicy', 'MultiLegPolicy'
    )),
    label TEXT NOT NULL CHECK (label IN (
        'UNEXPLORED', 'OPEN', 'HAS_REJECTED_SCOPES', 'ACTIVE_CANDIDATE', 'CROWDED', 'BLOCKED'
    )),
    previous_label TEXT,
    reason TEXT,
    scope_verdict_refs_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(scope_verdict_refs_json)),
    payload_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload_json)),
    created_at_utc TEXT NOT NULL
);

-- ---------------------------------------------------------------------------
-- 10. budget_reservations (shared contract with T0_04: keep verbatim), prompt_jobs
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS budget_reservations (
    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
    reservation_id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    campaign_id TEXT NOT NULL DEFAULT 'default',
    event_type TEXT NOT NULL,
    status TEXT NOT NULL,
    cpu_sec REAL NOT NULL DEFAULT 0.0,
    wall_sec REAL NOT NULL DEFAULT 0.0,
    rss_mb REAL NOT NULL DEFAULT 0.0,
    cli_provider TEXT,
    calls INTEGER NOT NULL DEFAULT 0,
    session_wall_sec REAL NOT NULL DEFAULT 0.0,
    eda_cells INTEGER NOT NULL DEFAULT 0,
    cohort_queries INTEGER NOT NULL DEFAULT 0,
    wq_sim_slots INTEGER NOT NULL DEFAULT 0,
    partial_commit_forbidden INTEGER NOT NULL DEFAULT 0,
    cooldown_until_utc TEXT,
    created_at_utc TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TRIGGER IF NOT EXISTS trg_budget_reservations_no_update
BEFORE UPDATE ON budget_reservations
BEGIN
    SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden');
END;
CREATE TRIGGER IF NOT EXISTS trg_budget_reservations_no_delete
BEFORE DELETE ON budget_reservations
BEGIN
    SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden');
END;

CREATE TABLE IF NOT EXISTS prompt_jobs (
    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    zone TEXT NOT NULL CHECK (zone IN ('ZONE_A', 'ZONE_C')),
    role TEXT CHECK (role IS NULL OR role IN ('DIRECTOR', 'RESEARCHER', 'ENGINEER', 'REVIEWER')),
    task_id TEXT,
    mandate_id TEXT,
    cycle_id TEXT,
    card_id TEXT,
    model_manifest_id TEXT,
    skill_version TEXT,
    context_mode TEXT,
    budget_reservation_id TEXT,
    job_status TEXT,
    deadline_utc TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload_json)),
    created_at_utc TEXT NOT NULL
);

-- ---------------------------------------------------------------------------
-- 11. wq_checks, wq_submission_history (UD-04 / D-16 / R-28: manual submission only)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS wq_checks (
    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
    alpha_id TEXT NOT NULL,
    account TEXT NOT NULL,
    account_role TEXT,
    region TEXT,
    universe TEXT,
    delay INTEGER CHECK (delay IS NULL OR delay >= 0),
    source TEXT NOT NULL CHECK (source IN ('OFFICIAL', 'FALLBACK', 'UNVERIFIED')),
    status TEXT NOT NULL CHECK (status IN (
        'METRIC_CHECKED', 'SUBMISSION_CHECKED', 'SUBMITTABLE', 'CHECKS_PENDING',
        'CHECK_UNVERIFIED', 'UNVERIFIABLE_WITHOUT_SUBMIT', 'CHECKS_FAIL', 'CORR_BLOCKED'
    )),
    checks_json TEXT NOT NULL DEFAULT '{}' CHECK (
        json_valid(checks_json) AND json_type(checks_json) = 'object'
    ),
    required_checks_json TEXT NOT NULL DEFAULT '[]' CHECK (
        json_valid(required_checks_json) AND json_type(required_checks_json) = 'array'
    ),
    sharpe REAL,
    fitness REAL,
    turnover REAL,
    checked_at_utc TEXT NOT NULL,
    check_version TEXT,
    policy_version TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload_json)),
    created_at_utc TEXT NOT NULL,
    CHECK (
        status NOT IN ('SUBMISSION_CHECKED', 'SUBMITTABLE')
        OR (
            account_role IS NOT NULL
            AND account_role IS 'research_consultant'
            AND source IS 'OFFICIAL'
        )
    )
);

CREATE TABLE IF NOT EXISTS wq_submission_history (
    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
    submission_id TEXT NOT NULL UNIQUE,
    alpha_id TEXT NOT NULL,
    account TEXT,
    submission_status TEXT NOT NULL CHECK (submission_status = 'SUBMITTED'),
    submission_method TEXT NOT NULL CHECK (submission_method = 'MANUAL'),
    recorded_by TEXT NOT NULL CHECK (recorded_by = 'HUMAN'),
    submission_verification TEXT NOT NULL CHECK (
        submission_verification IN ('USER_REPORTED', 'PLATFORM_CONFIRMED')
    ),
    recorded_at_utc TEXT,
    schema_version TEXT NOT NULL,
    record_json TEXT NOT NULL CHECK (json_valid(record_json)),
    created_at_utc TEXT NOT NULL
);

-- ---------------------------------------------------------------------------
-- 12. skill_proposals, knowledge_atoms_meta
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS skill_proposals (
    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
    proposal_id TEXT NOT NULL,
    skill_name TEXT NOT NULL,
    skill_version TEXT,
    proposer TEXT,
    status TEXT,
    payload_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload_json)),
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS knowledge_atoms_meta (
    seq_id INTEGER PRIMARY KEY AUTOINCREMENT,
    atom_id TEXT NOT NULL,
    pool TEXT,
    claim_type TEXT,
    source TEXT,
    visibility TEXT,
    transfer_status TEXT,
    evidence_scope_json TEXT CHECK (evidence_scope_json IS NULL OR json_valid(evidence_scope_json)),
    payload_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload_json)),
    created_at_utc TEXT NOT NULL
);

-- ---------------------------------------------------------------------------
-- Append-only triggers: BEFORE UPDATE / BEFORE DELETE abort on all 12 append-only
-- tables and the bookkeeping tables. The *_no_replace triggers abort an INSERT that
-- collides with an existing key, so INSERT OR REPLACE cannot delete a row behind the
-- delete trigger's back (SQLite skips delete triggers for REPLACE unless
-- recursive_triggers is on).
-- ---------------------------------------------------------------------------
CREATE TRIGGER IF NOT EXISTS trg_events_no_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_events_no_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_events_no_replace BEFORE INSERT ON events
WHEN EXISTS (
    SELECT 1 FROM events
    WHERE event_id = NEW.event_id OR seq_id = NEW.seq_id OR idempotency_key = NEW.idempotency_key
)
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;

CREATE TRIGGER IF NOT EXISTS trg_runs_no_update BEFORE UPDATE ON runs
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_runs_no_delete BEFORE DELETE ON runs
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_runs_no_replace BEFORE INSERT ON runs
WHEN EXISTS (
    SELECT 1 FROM runs
    WHERE seq_id = NEW.seq_id OR (run_id = NEW.run_id AND attempt = NEW.attempt)
)
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;

CREATE TRIGGER IF NOT EXISTS trg_trials_no_update BEFORE UPDATE ON trials
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_trials_no_delete BEFORE DELETE ON trials
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_trials_no_replace BEFORE INSERT ON trials
WHEN EXISTS (SELECT 1 FROM trials WHERE seq_id = NEW.seq_id)
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;

CREATE TRIGGER IF NOT EXISTS trg_verdicts_no_update BEFORE UPDATE ON verdicts
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_verdicts_no_delete BEFORE DELETE ON verdicts
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_verdicts_no_replace BEFORE INSERT ON verdicts
WHEN EXISTS (SELECT 1 FROM verdicts WHERE seq_id = NEW.seq_id OR verdict_id = NEW.verdict_id)
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;

CREATE TRIGGER IF NOT EXISTS trg_scope_verdicts_no_update BEFORE UPDATE ON scope_verdicts
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_scope_verdicts_no_delete BEFORE DELETE ON scope_verdicts
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_scope_verdicts_no_replace BEFORE INSERT ON scope_verdicts
WHEN EXISTS (SELECT 1 FROM scope_verdicts WHERE seq_id = NEW.seq_id)
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;

CREATE TRIGGER IF NOT EXISTS trg_exposures_no_update BEFORE UPDATE ON exposures
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_exposures_no_delete BEFORE DELETE ON exposures
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_exposures_no_replace BEFORE INSERT ON exposures
WHEN EXISTS (SELECT 1 FROM exposures WHERE seq_id = NEW.seq_id OR exposure_id = NEW.exposure_id)
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;

CREATE TRIGGER IF NOT EXISTS trg_lessons_no_update BEFORE UPDATE ON lessons
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_lessons_no_delete BEFORE DELETE ON lessons
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_lessons_no_replace BEFORE INSERT ON lessons
WHEN EXISTS (SELECT 1 FROM lessons WHERE seq_id = NEW.seq_id)
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;

CREATE TRIGGER IF NOT EXISTS trg_map_cells_history_no_update BEFORE UPDATE ON map_cells_history
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_map_cells_history_no_delete BEFORE DELETE ON map_cells_history
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_map_cells_history_no_replace BEFORE INSERT ON map_cells_history
WHEN EXISTS (SELECT 1 FROM map_cells_history WHERE seq_id = NEW.seq_id)
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;

CREATE TRIGGER IF NOT EXISTS trg_budget_reservations_no_replace
BEFORE INSERT ON budget_reservations
WHEN EXISTS (SELECT 1 FROM budget_reservations WHERE seq_id = NEW.seq_id)
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;

CREATE TRIGGER IF NOT EXISTS trg_wq_checks_no_update BEFORE UPDATE ON wq_checks
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_wq_checks_no_delete BEFORE DELETE ON wq_checks
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_wq_checks_no_replace BEFORE INSERT ON wq_checks
WHEN EXISTS (SELECT 1 FROM wq_checks WHERE seq_id = NEW.seq_id)
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
-- Check names are non-blank text and recorded results use the WQCheckSnapshot vocabulary.
CREATE TRIGGER IF NOT EXISTS trg_wq_checks_names_guard BEFORE INSERT ON wq_checks
WHEN EXISTS (
    SELECT 1 FROM json_each(NEW.required_checks_json) AS required
    WHERE required.type IS NOT 'text'
        OR length(trim(required.value, char(9, 10, 11, 12, 13, 28, 29, 30, 31, 32, 133, 160, 5760, 8192, 8193, 8194, 8195, 8196, 8197, 8198, 8199, 8200, 8201, 8202, 8232, 8233, 8239, 8287, 12288))) = 0
)
OR EXISTS (
    SELECT 1 FROM json_each(NEW.checks_json) AS recorded
    WHERE recorded.key IS NULL
        OR length(trim(recorded.key, char(9, 10, 11, 12, 13, 28, 29, 30, 31, 32, 133, 160, 5760, 8192, 8193, 8194, 8195, 8196, 8197, 8198, 8199, 8200, 8201, 8202, 8232, 8233, 8239, 8287, 12288))) = 0
        OR recorded.type IS NOT 'text'
        OR recorded.value NOT IN ('PASS', 'FAIL', 'PENDING', 'ERROR', 'UNVERIFIED')
)
BEGIN SELECT RAISE(ABORT, 'wq_check_names_or_results_invalid'); END;
-- UD-04: PENDING / ERROR / FAIL / UNVERIFIED / fallback results never become SUBMITTABLE.
CREATE TRIGGER IF NOT EXISTS trg_wq_checks_submittable_guard BEFORE INSERT ON wq_checks
WHEN NEW.status IS 'SUBMITTABLE' AND (
    json_array_length(NEW.required_checks_json) = 0
    OR NOT EXISTS (SELECT 1 FROM json_each(NEW.checks_json))
    OR EXISTS (SELECT 1 FROM json_each(NEW.checks_json) AS recorded WHERE recorded.value IS NOT 'PASS')
    OR EXISTS (
        SELECT 1 FROM json_each(NEW.required_checks_json) AS required
        WHERE NOT EXISTS (
            SELECT 1 FROM json_each(NEW.checks_json) AS recorded
            WHERE recorded.key IS required.value AND recorded.value IS 'PASS'
        )
    )
)
BEGIN SELECT RAISE(ABORT, 'wq_submittable_requires_all_official_checks_pass'); END;
-- JSON1 can truncate decoded keys and values at NUL. Reject it in the source text.
CREATE TRIGGER IF NOT EXISTS trg_wq_checks_nul_guard BEFORE INSERT ON wq_checks
WHEN instr(NEW.checks_json, char(0)) > 0
    OR instr(lower(NEW.checks_json), '\u0000') > 0
    OR instr(NEW.required_checks_json, char(0)) > 0
    OR instr(lower(NEW.required_checks_json), '\u0000') > 0
BEGIN SELECT RAISE(ABORT, 'wq_check_nul_forbidden'); END;

CREATE TRIGGER IF NOT EXISTS trg_wq_submission_history_no_update
BEFORE UPDATE ON wq_submission_history
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_wq_submission_history_no_delete
BEFORE DELETE ON wq_submission_history
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_wq_submission_history_no_replace
BEFORE INSERT ON wq_submission_history
WHEN EXISTS (
    SELECT 1 FROM wq_submission_history
    WHERE seq_id = NEW.seq_id OR submission_id = NEW.submission_id
)
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;

CREATE TRIGGER IF NOT EXISTS trg_prompt_jobs_no_update BEFORE UPDATE ON prompt_jobs
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_prompt_jobs_no_delete BEFORE DELETE ON prompt_jobs
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_prompt_jobs_no_replace BEFORE INSERT ON prompt_jobs
WHEN EXISTS (SELECT 1 FROM prompt_jobs WHERE seq_id = NEW.seq_id)
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;

CREATE TRIGGER IF NOT EXISTS trg_schema_migrations_no_update BEFORE UPDATE ON schema_migrations
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_schema_migrations_no_delete BEFORE DELETE ON schema_migrations
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_schema_migrations_no_replace BEFORE INSERT ON schema_migrations
WHEN EXISTS (SELECT 1 FROM schema_migrations WHERE version = NEW.version)
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;

CREATE TRIGGER IF NOT EXISTS trg_ledger_identity_no_update BEFORE UPDATE ON ledger_identity
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_ledger_identity_no_delete BEFORE DELETE ON ledger_identity
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_ledger_identity_no_replace BEFORE INSERT ON ledger_identity
WHEN EXISTS (SELECT 1 FROM ledger_identity WHERE singleton = NEW.singleton)
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;

CREATE TRIGGER IF NOT EXISTS trg_record_idempotency_no_update BEFORE UPDATE ON record_idempotency
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_record_idempotency_no_delete BEFORE DELETE ON record_idempotency
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_record_idempotency_no_replace BEFORE INSERT ON record_idempotency
WHEN EXISTS (
    SELECT 1 FROM record_idempotency
    WHERE seq_id = NEW.seq_id
        OR (table_name = NEW.table_name AND idempotency_key = NEW.idempotency_key)
)
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;

-- UD-01: INCONCLUSIVE + REJECT must carry an exact top-level text tag naming the reason;
-- every failure tag is non-blank text.
CREATE TRIGGER IF NOT EXISTS trg_verdicts_evidence_guard BEFORE INSERT ON verdicts
WHEN EXISTS (
    SELECT 1 FROM json_each(NEW.failure_tags_json) AS tag
    WHERE tag.type IS NOT 'text' OR length(trim(tag.value, char(9, 10, 11, 12, 13, 28, 29, 30, 31, 32, 133, 160, 5760, 8192, 8193, 8194, 8195, 8196, 8197, 8198, 8199, 8200, 8201, 8202, 8232, 8233, 8239, 8287, 12288))) = 0
)
OR (
    NEW.decision IS 'REJECT'
    AND NEW.evidence_status IS 'INCONCLUSIVE'
    AND NOT EXISTS (
        SELECT 1 FROM json_each(NEW.failure_tags_json) AS tag
        WHERE tag.type = 'text'
            AND tag.value IN ('ECONOMIC_THRESHOLD_NOT_MET', 'INSUFFICIENT_EVIDENCE')
    )
)
BEGIN SELECT RAISE(ABORT, 'verdict_evidence_tags_invalid'); END;
CREATE TRIGGER IF NOT EXISTS trg_verdicts_nul_guard BEFORE INSERT ON verdicts
WHEN instr(NEW.failure_tags_json, char(0)) > 0
    OR instr(lower(NEW.failure_tags_json), '\u0000') > 0
    OR instr(NEW.refutation_evidence_ref, char(0)) > 0
BEGIN SELECT RAISE(ABORT, 'verdict_evidence_nul_forbidden'); END;

-- Rows that name a zone must name this ledger's zone (UD-02 physical separation).
CREATE TRIGGER IF NOT EXISTS trg_events_zone_guard BEFORE INSERT ON events
WHEN NEW.zone IS NOT (SELECT zone FROM ledger_identity WHERE singleton = 1)
BEGIN SELECT RAISE(ABORT, 'zone_mismatch'); END;
CREATE TRIGGER IF NOT EXISTS trg_mandates_zone_guard BEFORE INSERT ON mandates
WHEN NEW.zone IS NOT NULL
    AND NEW.zone IS NOT (SELECT zone FROM ledger_identity WHERE singleton = 1)
BEGIN SELECT RAISE(ABORT, 'zone_mismatch'); END;
CREATE TRIGGER IF NOT EXISTS trg_mandates_zone_update_guard BEFORE UPDATE ON mandates
WHEN NEW.zone IS NOT NULL
    AND NEW.zone IS NOT (SELECT zone FROM ledger_identity WHERE singleton = 1)
BEGIN SELECT RAISE(ABORT, 'zone_mismatch'); END;
CREATE TRIGGER IF NOT EXISTS trg_prompt_jobs_zone_guard BEFORE INSERT ON prompt_jobs
WHEN NEW.zone IS NOT (SELECT zone FROM ledger_identity WHERE singleton = 1)
BEGIN SELECT RAISE(ABORT, 'zone_mismatch'); END;

-- cards: lifecycle_state may advance; identity columns and rows are permanent.
-- Unqualified BEFORE UPDATE (not "UPDATE OF"), so SET rowid / _rowid_ / oid, which change
-- the seq_id alias, are caught too. Since no identity or key column can change, an
-- UPDATE OR REPLACE can never collide with (and delete) another card row.
CREATE TRIGGER IF NOT EXISTS trg_cards_identity_immutable BEFORE UPDATE ON cards
WHEN OLD.seq_id IS NOT NEW.seq_id
    OR OLD.card_id IS NOT NEW.card_id
    OR OLD.version IS NOT NEW.version
    OR OLD.root_id IS NOT NEW.root_id
    OR OLD.campaign_id IS NOT NEW.campaign_id
    OR OLD.spec_hash IS NOT NEW.spec_hash
    OR OLD.is_refinement IS NOT NEW.is_refinement
    OR OLD.created_at_utc IS NOT NEW.created_at_utc
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_cards_no_delete BEFORE DELETE ON cards
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;
CREATE TRIGGER IF NOT EXISTS trg_cards_no_replace BEFORE INSERT ON cards
WHEN EXISTS (
    SELECT 1 FROM cards
    WHERE seq_id = NEW.seq_id OR (card_id = NEW.card_id AND version = NEW.version)
)
BEGIN SELECT RAISE(ABORT, 'append_only_table_mutation_forbidden'); END;

-- ---------------------------------------------------------------------------
-- process_stats_view (09 §4.3): per campaign and
-- (route, operator, model_manifest, skill_version, context_mode). Descriptive only.
-- Stage 4/5 verdicts are excluded and a Zone B ledger yields no rows (P18).
-- ---------------------------------------------------------------------------
CREATE VIEW IF NOT EXISTS process_stats_view AS
SELECT
    c.campaign_id AS campaign_id,
    c.route AS route,
    c.operator AS operator,
    c.model_manifest AS model_manifest,
    c.skill_version AS skill_version,
    c.context_mode AS context_mode,
    COUNT(*) AS cards_generated,
    SUM(CASE WHEN c.lifecycle_state NOT IN ('INVALID', 'EXACT_DUPLICATE') THEN 1 ELSE 0 END)
        AS valid_cards,
    SUM(CASE WHEN c.lifecycle_state = 'EXACT_DUPLICATE' THEN 1 ELSE 0 END)
        AS exact_duplicate_cards,
    SUM(CASE WHEN c.triage_class IN ('READY', 'PROBE_REQUIRED', 'REPLICATION') THEN 1 ELSE 0 END)
        AS triage_passed_cards,
    SUM(CASE WHEN c.is_refinement = 1 OR c.version > 1 THEN 1 ELSE 0 END) AS refinement_cards,
    COALESCE(SUM(e.eda_requests), 0) AS eda_requests,
    COALESCE(SUM(e.eda_expected_cells), 0) AS eda_expected_cells,
    COALESCE(SUM(t.n_raw), 0) AS trials_n_raw,
    COALESCE(SUM(t.n_unique), 0) AS trials_n_unique,
    COALESCE(SUM(t.n_hypothesis), 0) AS trials_n_hypothesis,
    COALESCE(SUM(v.verdicts_total), 0) AS verdicts_total,
    COALESCE(SUM(v.verdicts_advance), 0) AS verdicts_advance,
    COALESCE(SUM(v.verdicts_reject), 0) AS verdicts_reject,
    COALESCE(SUM(v.verdicts_invalid_execution), 0) AS verdicts_invalid_execution,
    CASE WHEN COUNT(*) < 30 THEN 'INSUFFICIENT' ELSE 'SUFFICIENT' END AS sample_status
FROM cards AS c
LEFT JOIN (
    SELECT card_id, card_version, COUNT(*) AS eda_requests,
        SUM(expected_evaluated_cells) AS eda_expected_cells
    FROM eda_requests
    WHERE card_id IS NOT NULL
    GROUP BY card_id, card_version
) AS e ON e.card_id = c.card_id AND e.card_version = c.version
LEFT JOIN (
    SELECT card_id, card_version, SUM(N_raw) AS n_raw, SUM(N_unique) AS n_unique,
        SUM(N_hypothesis) AS n_hypothesis
    FROM trials
    WHERE card_id IS NOT NULL
    GROUP BY card_id, card_version
) AS t ON t.card_id = c.card_id AND t.card_version = c.version
LEFT JOIN (
    SELECT card_id, card_version, COUNT(*) AS verdicts_total,
        SUM(CASE WHEN decision = 'ADVANCE' THEN 1 ELSE 0 END) AS verdicts_advance,
        SUM(CASE WHEN decision = 'REJECT' THEN 1 ELSE 0 END) AS verdicts_reject,
        SUM(CASE WHEN execution_status = 'INVALID' THEN 1 ELSE 0 END)
            AS verdicts_invalid_execution
    FROM verdicts
    WHERE card_id IS NOT NULL AND (stage IS NULL OR stage <= 3)
    GROUP BY card_id, card_version
) AS v ON v.card_id = c.card_id AND v.card_version = c.version
WHERE NOT EXISTS (SELECT 1 FROM ledger_identity WHERE zone = 'ZONE_B')
GROUP BY c.campaign_id, c.route, c.operator, c.model_manifest, c.skill_version, c.context_mode;

INSERT INTO schema_migrations (version, name, applied_at_utc)
SELECT 1, '001_init', strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
WHERE NOT EXISTS (SELECT 1 FROM schema_migrations WHERE version = 1);

COMMIT;
