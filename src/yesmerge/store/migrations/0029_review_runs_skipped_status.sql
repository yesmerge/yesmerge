-- A review run takes the status `skipped`, which marks a round-1 run that the round's
-- launch left out because the vendor's week reached the pace line. A report then counts the skip
-- neither as a run without findings nor as a failed run. SQLite cannot change a CHECK in place, so
-- this migration rebuilds the table with the same ids, as migration 0028 did. SQLite checks the
-- foreign keys of `review_findings` when the transaction commits, after the rows went back into a
-- table named `review_runs`.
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
    status TEXT NOT NULL CHECK (status IN ('ok', 'quota', 'auth', 'timeout', 'error', 'skipped')),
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
INSERT INTO review_runs SELECT * FROM review_runs_copy;
DROP TABLE review_runs_copy;
