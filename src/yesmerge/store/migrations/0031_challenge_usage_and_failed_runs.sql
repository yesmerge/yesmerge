-- The tokens of each run of the direction check that the usage records of Claude Code
-- do not cover, such as a Codex inventor, and each run of the direction check that failed. The
-- column `usage` of `challenges` holds the tokens by model and by kind of such a run, and stays NULL
-- for a Claude run, whose session the usage records cover. The table `failed_challenge_runs` holds
-- one row per failed run, as `review_runs` holds a failed reviewer run. A failed run gets a table of
-- its own, because each reader of `challenges` reads a row as an answer.
ALTER TABLE challenges ADD COLUMN usage TEXT CHECK (json_valid(usage));

CREATE TABLE failed_challenge_runs (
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
    failure TEXT NOT NULL,
    usage TEXT CHECK (json_valid(usage)),
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL,
    CHECK (kind <> 'pr' OR (work_item_id IS NOT NULL AND signal IS NOT NULL))
) STRICT;
