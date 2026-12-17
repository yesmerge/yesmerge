-- The four tables of usage pacing, section 5 of the usage pacing spec. Only a block of a branch
-- cause carries a project, because the subscription and the transcripts belong to the machine.
CREATE TABLE usage_samples (
    id INTEGER PRIMARY KEY,
    vendor TEXT NOT NULL CHECK (vendor IN ('claude', 'codex')),
    "at" TEXT NOT NULL,
    failed INTEGER NOT NULL CHECK (failed IN (0, 1)),
    kind TEXT CHECK (kind IN ('keychain', 'token_expired', 'rate_limited', 'network', 'invalid_answer')),
    five_hour_percent REAL,
    five_hour_resets_at TEXT,
    seven_day_percent REAL,
    seven_day_resets_at TEXT,
    window_started_at TEXT,
    fable_percent REAL,
    CHECK ((kind IS NULL) = (failed = 0)),
    CHECK (failed = 0 OR (
        five_hour_percent IS NULL AND five_hour_resets_at IS NULL AND seven_day_percent IS NULL
        AND seven_day_resets_at IS NULL AND window_started_at IS NULL AND fable_percent IS NULL
    )),
    CHECK (failed = 1 OR (
        seven_day_percent IS NOT NULL AND seven_day_resets_at IS NOT NULL AND window_started_at IS NOT NULL
    )),
    CHECK (vendor = 'claude' OR (fable_percent IS NULL AND coalesce(kind, 'invalid_answer') = 'invalid_answer')),
    UNIQUE (vendor, "at")
) STRICT;

CREATE TABLE usage_attributions (
    message_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    file_created_at TEXT NOT NULL,
    "at" TEXT NOT NULL,
    model TEXT NOT NULL,
    cwd TEXT NOT NULL,
    input INTEGER NOT NULL,
    output INTEGER NOT NULL,
    cache_write INTEGER NOT NULL,
    cache_read INTEGER NOT NULL
) STRICT;

CREATE INDEX usage_attributions_at ON usage_attributions ("at");
CREATE INDEX usage_attributions_session_id ON usage_attributions (session_id);

CREATE TABLE usage_cursors (
    path TEXT PRIMARY KEY,
    "offset" INTEGER NOT NULL
) STRICT;

-- A machine cause names no project and no branch. A branch cause names both.
CREATE TABLE launch_blocks (
    id INTEGER PRIMARY KEY,
    cause TEXT NOT NULL CHECK (cause IN ('worker_cap', 'memory', 'relaunch_cap', 'stale', 'room', 'pace', 'five_hour', 'fable')),
    project_id INTEGER REFERENCES projects (id),
    branch TEXT,
    reason TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    CHECK ((project_id IS NULL) = (branch IS NULL)),
    CHECK ((project_id IS NULL) = (cause NOT IN ('relaunch_cap', 'fable')))
) STRICT;

CREATE UNIQUE INDEX launch_blocks_one_open ON launch_blocks (cause, coalesce(project_id, 0), coalesce(branch, ''))
    WHERE ended_at IS NULL;
