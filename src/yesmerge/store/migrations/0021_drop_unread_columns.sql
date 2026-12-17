-- Drop the table and the columns that no code writes or reads any more. SQLite drops a
-- column in place only when no CHECK of another column, no index and no foreign key names the
-- column. The tables `evidence_checks`, `launch_notes`, `deliveries`, `challenges` and
-- `complexity_checkpoints` are rebuilt instead. The rebuild of `complexity_checkpoints` also deletes
-- the rows of the kind `baseline`, which yesmerge stopped recording on 2026-10-31, and its CHECK
-- admits only the kinds that yesmerge records.
DROP TABLE approval_stops;

ALTER TABLE guard_confirmations DROP COLUMN refused;
ALTER TABLE guard_confirmations DROP COLUMN said_at;
ALTER TABLE guard_confirmations DROP COLUMN words;
ALTER TABLE guard_confirmations DROP COLUMN said_in_session;

ALTER TABLE escapes DROP COLUMN merged_at;

ALTER TABLE health_cursors DROP COLUMN read_at;
ALTER TABLE health_cursors DROP COLUMN failure;

ALTER TABLE health_signatures DROP COLUMN service;

CREATE TABLE evidence_checks_rebuilt (
    work_item_id INTEGER NOT NULL REFERENCES work_items (id),
    head_sha TEXT NOT NULL,
    "check" TEXT NOT NULL CHECK ("check" IN ('precommit', 'tests', 'stage_d')),
    passed INTEGER NOT NULL CHECK (passed IN (0, 1)),
    detail TEXT NOT NULL,
    at TEXT NOT NULL,
    test_command TEXT,
    changed_line_coverage REAL CHECK (changed_line_coverage BETWEEN 0 AND 100),
    exercised TEXT,
    PRIMARY KEY (work_item_id, head_sha, "check"),
    CHECK (test_command IS NULL OR "check" = 'tests'),
    CHECK (changed_line_coverage IS NULL OR "check" = 'tests'),
    CHECK (("check" = 'stage_d') = (coalesce(exercised, '') != ''))
) STRICT;
INSERT INTO evidence_checks_rebuilt (
    work_item_id, head_sha, "check", passed, detail, at, test_command, changed_line_coverage, exercised
)
SELECT work_item_id, head_sha, "check", passed, detail, at, test_command, changed_line_coverage, exercised
FROM evidence_checks;
DROP TABLE evidence_checks;
ALTER TABLE evidence_checks_rebuilt RENAME TO evidence_checks;

CREATE TABLE launch_notes_rebuilt (
    project_id INTEGER NOT NULL REFERENCES projects (id),
    branch TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('throttled', 'failed', 'capped')),
    reason TEXT NOT NULL,
    since TEXT NOT NULL,
    PRIMARY KEY (project_id, branch)
) STRICT;
INSERT INTO launch_notes_rebuilt (project_id, branch, kind, reason, since)
SELECT project_id, branch, kind, reason, since FROM launch_notes;
DROP TABLE launch_notes;
ALTER TABLE launch_notes_rebuilt RENAME TO launch_notes;

CREATE TABLE deliveries_rebuilt (
    id INTEGER PRIMARY KEY,
    work_item_id INTEGER NOT NULL REFERENCES work_items (id),
    evaluated_head TEXT NOT NULL,
    stage INTEGER NOT NULL CHECK (stage BETWEEN 0 AND 4),
    merge_sha TEXT,
    merged_at TEXT,
    deployed_at TEXT,
    verification TEXT CHECK (json_valid(verification)),
    note TEXT,
    closed_at TEXT,
    owner_pid INTEGER,
    owner_started_at TEXT,
    migration_files TEXT CHECK (json_valid(migration_files))
) STRICT;
INSERT INTO deliveries_rebuilt (
    id, work_item_id, evaluated_head, stage, merge_sha, merged_at, deployed_at, verification, note, closed_at,
    owner_pid, owner_started_at, migration_files
)
SELECT
    id, work_item_id, evaluated_head, stage, merge_sha, merged_at, deployed_at, verification, note, closed_at,
    owner_pid, owner_started_at, migration_files
FROM deliveries;
DROP TABLE deliveries;
ALTER TABLE deliveries_rebuilt RENAME TO deliveries;

-- The rows of `challenges` point at `complexity_checkpoints`, so they wait in a copy without foreign
-- keys while `complexity_checkpoints` is rebuilt.
CREATE TABLE challenges_copy AS
SELECT
    id, project_id, kind, work_item_id, signal, finding_id, checkpoint_id, path, issue, model, session_id, answer,
    cause, outside_path, report, started_at, ended_at, event_key
FROM challenges;
DROP TABLE challenges;

CREATE TABLE complexity_checkpoints_rebuilt (
    id INTEGER PRIMARY KEY,
    work_item_id INTEGER NOT NULL REFERENCES work_items (id),
    kind TEXT NOT NULL CHECK (kind IN ('feature', 'review_round', 'review_fix')),
    label TEXT NOT NULL DEFAULT '',
    base_sha TEXT NOT NULL,
    head_sha TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    cognitive_src INTEGER NOT NULL,
    cognitive_tests INTEGER NOT NULL,
    cyclomatic_src INTEGER NOT NULL,
    source_lines INTEGER,
    source_functions INTEGER,
    source_classes INTEGER,
    source_parameters INTEGER,
    per_file TEXT NOT NULL CHECK (json_valid(per_file)),
    UNIQUE (work_item_id, head_sha, kind, label)
) STRICT;
INSERT INTO complexity_checkpoints_rebuilt (
    id, work_item_id, kind, label, base_sha, head_sha, recorded_at, cognitive_src, cognitive_tests, cyclomatic_src,
    source_lines, source_functions, source_classes, source_parameters, per_file
)
SELECT
    id, work_item_id, kind, label, base_sha, head_sha, recorded_at, cognitive_src, cognitive_tests, cyclomatic_src,
    source_lines, source_functions, source_classes, source_parameters, per_file
FROM complexity_checkpoints
WHERE kind != 'baseline';
DROP TABLE complexity_checkpoints;
ALTER TABLE complexity_checkpoints_rebuilt RENAME TO complexity_checkpoints;

CREATE TABLE challenges (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects (id),
    kind TEXT NOT NULL CHECK (kind IN ('pr', 'file', 'inventor', 'judge')),
    work_item_id INTEGER REFERENCES work_items (id),
    signal TEXT,
    finding_id INTEGER REFERENCES review_findings (id),
    checkpoint_id INTEGER REFERENCES complexity_checkpoints (id),
    path TEXT,
    issue INTEGER,
    model TEXT NOT NULL,
    session_id TEXT,
    answer TEXT CHECK (answer IN ('keep', 'keep-fix', 'keep-without-fix', 'change-rewrite', 'change')),
    cause TEXT CHECK (cause IN ('requirement', 'design', 'code')),
    outside_path TEXT,
    report TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL,
    event_key TEXT,
    CHECK (kind <> 'pr' OR (work_item_id IS NOT NULL AND signal IS NOT NULL)),
    CHECK ((answer IS NULL) = (kind IN ('inventor', 'judge')))
) STRICT;
INSERT INTO challenges (
    id, project_id, kind, work_item_id, signal, finding_id, checkpoint_id, path, issue, model, session_id, answer,
    cause, outside_path, report, started_at, ended_at, event_key
)
SELECT
    id, project_id, kind, work_item_id, signal, finding_id, checkpoint_id, path, issue, model, session_id, answer,
    cause, outside_path, report, started_at, ended_at, event_key
FROM challenges_copy;
DROP TABLE challenges_copy;
CREATE UNIQUE INDEX challenges_one_answer_per_checkpoint ON challenges (checkpoint_id) WHERE kind = 'pr';
CREATE UNIQUE INDEX challenges_one_answer_per_finding ON challenges (finding_id) WHERE kind = 'pr';
CREATE INDEX challenges_work_item ON challenges (work_item_id);
