-- A lease that `yesmerge import work` records from a transcript ends `imported`. SQLite cannot change
-- a table's check in place, so the table and its indexes are rebuilt. No other table points at `leases`.
CREATE TABLE leases_rebuilt (
    id INTEGER PRIMARY KEY,
    work_item_id INTEGER NOT NULL REFERENCES work_items (id),
    session_id TEXT,
    acquired_by TEXT NOT NULL CHECK (acquired_by IN ('runner', 'human', 'takeover', 'resume')),
    started_at TEXT NOT NULL,
    ended_at TEXT,
    end_reason TEXT CHECK (
        end_reason IN ('gate-done', 'complete', 'session-end', 'session-gone', 'released', 'imported')
        OR end_reason GLOB 'takeover by ?*: ?*'
        OR end_reason GLOB 'wedged: ?*'
        OR end_reason GLOB 'launch-failed: ?*'
    ),
    CHECK (session_id IS NOT NULL OR acquired_by IN ('runner', 'resume')),
    CHECK ((ended_at IS NULL) = (end_reason IS NULL))
) STRICT;

INSERT INTO leases_rebuilt SELECT * FROM leases;
DROP TABLE leases;
ALTER TABLE leases_rebuilt RENAME TO leases;

CREATE UNIQUE INDEX leases_one_open_per_work_item ON leases (work_item_id) WHERE ended_at IS NULL;
CREATE UNIQUE INDEX leases_one_open_per_session ON leases (session_id)
    WHERE ended_at IS NULL AND session_id IS NOT NULL;
