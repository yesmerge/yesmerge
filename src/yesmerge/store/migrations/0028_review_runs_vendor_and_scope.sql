-- `review_runs` takes a third vendor and a scope per run. The CHECK of `vendor` goes, as
-- migration 0022 dropped the CHECK of the kinds of `obs_github`, so that a new vendor needs no
-- migration. The column `scope` names the part of the change that a run reviewed, and joins the
-- unique key, so that one vendor can run once per scope in a round. Each stored run reviewed the
-- whole change, so it reads `all`. SQLite cannot drop a CHECK or change a unique key in place, so
-- this migration rebuilds the table with the same ids. SQLite checks the foreign keys of
-- `review_findings` when the transaction commits, after the rows went back into a table named
-- `review_runs`.
PRAGMA defer_foreign_keys = ON;

CREATE TABLE review_runs_copy AS SELECT * FROM review_runs;
DROP TABLE review_runs;

CREATE TABLE review_runs (
    id INTEGER PRIMARY KEY,
    work_item_id INTEGER NOT NULL REFERENCES work_items (id),
    head_sha TEXT NOT NULL,
    review_number INTEGER NOT NULL CHECK (review_number >= 1),
    vendor TEXT NOT NULL,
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
    effort TEXT,
    scope TEXT NOT NULL DEFAULT 'all',
    UNIQUE (work_item_id, vendor, head_sha, review_number, role, page, scope)
) STRICT;
INSERT INTO review_runs (
    id, work_item_id, head_sha, review_number, vendor, model, implementer_model, role, status, independence,
    independence_note, started_at, recorded_at, duration_s, reviewer_session_id, page, effort
)
SELECT
    id, work_item_id, head_sha, review_number, vendor, model, implementer_model, role, status, independence,
    independence_note, started_at, recorded_at, duration_s, reviewer_session_id, page, effort
FROM review_runs_copy;
DROP TABLE review_runs_copy;
