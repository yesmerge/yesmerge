-- The machine cause `rate_limited`, whose block holds back every launch while a Claude
-- usage reading of the kind rate_limited follows the newest sample. SQLite cannot change a CHECK in place, so this
-- migration rebuilds the table with the same ids, as migration 0037 did. No other table refers to
-- `launch_blocks`.
CREATE TABLE launch_blocks_copy AS SELECT * FROM launch_blocks;
DROP TABLE launch_blocks;

-- A machine cause names no project and no branch. A branch cause names both.
CREATE TABLE launch_blocks (
    id INTEGER PRIMARY KEY,
    cause TEXT NOT NULL CHECK (cause IN ('worker_cap', 'memory', 'relaunch_cap', 'stale', 'rate_limited', 'room', 'pace', 'five_hour', 'fable', 'sign_in')),
    project_id INTEGER REFERENCES projects (id),
    branch TEXT,
    reason TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    CHECK ((project_id IS NULL) = (branch IS NULL)),
    CHECK ((project_id IS NULL) = (cause NOT IN ('relaunch_cap', 'fable')))
) STRICT;

INSERT INTO launch_blocks (id, cause, project_id, branch, reason, started_at, ended_at)
SELECT id, cause, project_id, branch, reason, started_at, ended_at FROM launch_blocks_copy;
DROP TABLE launch_blocks_copy;

CREATE UNIQUE INDEX launch_blocks_one_open ON launch_blocks (cause, coalesce(project_id, 0), coalesce(branch, ''))
    WHERE ended_at IS NULL;
