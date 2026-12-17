-- A refusal of the guard draws a code as a warning does, and its confirmation carries the human's
-- message that approved the call. A stop of the human ends every approval said before it. The
-- confirmation by quote replaces the grants, so their table goes. No other table points at `grants`.
ALTER TABLE guard_confirmations ADD COLUMN refused INTEGER NOT NULL DEFAULT 0 CHECK (refused IN (0, 1));
ALTER TABLE guard_confirmations ADD COLUMN said_at TEXT;
ALTER TABLE guard_confirmations ADD COLUMN words TEXT CHECK (words IS NULL OR length(words) BETWEEN 1 AND 200);
ALTER TABLE guard_confirmations ADD COLUMN said_in_session TEXT;

CREATE TABLE approval_stops (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects (id),
    said_at TEXT NOT NULL,
    words TEXT NOT NULL CHECK (length(words) BETWEEN 1 AND 200),
    said_in_session TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    UNIQUE (project_id, said_at, words)
) STRICT;

DROP TABLE grants;
