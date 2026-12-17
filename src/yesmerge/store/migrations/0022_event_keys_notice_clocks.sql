-- This migration rebuilds four tables. SQLite cannot drop a CHECK, a foreign key or a column under an
-- index in place, so each table is rebuilt with the same rows. The foreign keys of `review_findings`
-- are checked when the transaction commits, after the rows went back into a table named `review_runs`.
PRAGMA defer_foreign_keys = ON;

-- `challenges`: every answer of the kind `pr` names its event by `event_key` alone, and one unique
-- index refuses a second answer of one event. The rows stored before 2026-10-31 get the key that
-- `Challenge.key` read from them: the finding, the checkpoint, the bare fingerprint of a protected
-- change, or round 2. An answer at the signal `failed-fixes` keeps no key.
CREATE TABLE challenges_copy AS SELECT * FROM challenges;
DROP TABLE challenges;

CREATE TABLE challenges (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects (id),
    kind TEXT NOT NULL CHECK (kind IN ('pr', 'file', 'inventor', 'judge')),
    work_item_id INTEGER REFERENCES work_items (id),
    signal TEXT,
    event_key TEXT,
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
    CHECK (kind <> 'pr' OR (work_item_id IS NOT NULL AND signal IS NOT NULL)),
    CHECK ((answer IS NULL) = (kind IN ('inventor', 'judge')))
) STRICT;
INSERT INTO challenges (
    id, project_id, kind, work_item_id, signal, event_key, path, issue, model, session_id, answer, cause,
    outside_path, report, started_at, ended_at
)
SELECT
    id, project_id, kind, work_item_id, signal,
    CASE
        WHEN kind <> 'pr' OR instr(coalesce(event_key, ''), ':') > 0 THEN event_key
        WHEN finding_id IS NOT NULL THEN 'finding:' || finding_id
        WHEN checkpoint_id IS NOT NULL THEN 'checkpoint:' || checkpoint_id
        WHEN event_key IS NOT NULL THEN 'protected:' || event_key
        WHEN signal = 'second-review' THEN 'round:2'
    END,
    path, issue, model, session_id, answer, cause, outside_path, report, started_at, ended_at
FROM challenges_copy;
DROP TABLE challenges_copy;

CREATE INDEX challenges_work_item ON challenges (work_item_id);
CREATE UNIQUE INDEX challenges_one_answer_per_event ON challenges (work_item_id, signal, event_key)
WHERE kind = 'pr' AND event_key IS NOT NULL;

-- `attention` holds only the clock of each item's notice, so it becomes `notice_clocks`, without the
-- handled mark that no code reads since 2026-10-31.
CREATE TABLE notice_clocks (
    project_id INTEGER NOT NULL REFERENCES projects (id),
    item_key TEXT NOT NULL,
    notified_at TEXT,
    PRIMARY KEY (project_id, item_key)
) STRICT;
INSERT INTO notice_clocks (project_id, item_key, notified_at) SELECT project_id, item_key, notified_at FROM attention;
DROP TABLE attention;

-- `review_runs`: a reading of the page review and a run of stage E of one number, at one head, by one
-- vendor, are two runs, so `page` joins the unique key.
CREATE TABLE review_runs_copy AS SELECT * FROM review_runs;
DROP TABLE review_runs;

CREATE TABLE review_runs (
    id INTEGER PRIMARY KEY,
    work_item_id INTEGER NOT NULL REFERENCES work_items (id),
    head_sha TEXT NOT NULL,
    review_number INTEGER NOT NULL CHECK (review_number >= 1),
    vendor TEXT NOT NULL CHECK (vendor IN ('codex', 'claude')),
    model TEXT NOT NULL,
    implementer_model TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('scheduled', 'substitute', 'reuse')),
    status TEXT NOT NULL CHECK (status IN ('ok', 'quota', 'auth', 'timeout', 'error')),
    independence TEXT NOT NULL CHECK (independence IN ('clean', 'contaminated', 'unknown')),
    independence_note TEXT,
    started_at TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    duration_s REAL CHECK (duration_s >= 0),
    reviewer_session_id TEXT,
    page INTEGER NOT NULL DEFAULT 0 CHECK (page IN (0, 1)),
    UNIQUE (work_item_id, vendor, head_sha, review_number, role, page)
) STRICT;
INSERT INTO review_runs SELECT * FROM review_runs_copy;
DROP TABLE review_runs_copy;

-- `obs_github` loses the CHECK of its kinds, so that a new kind of cached answer needs no migration.
-- The table holds only copies that GitHub gives again, so it comes back empty, as in migration 0006.
DROP TABLE obs_github;
CREATE TABLE obs_github (
    project_id INTEGER NOT NULL REFERENCES projects (id),
    kind TEXT NOT NULL,
    "key" TEXT NOT NULL,
    payload TEXT NOT NULL CHECK (json_valid(payload)),
    observed_at TEXT NOT NULL,
    PRIMARY KEY (project_id, kind, "key")
) STRICT;
