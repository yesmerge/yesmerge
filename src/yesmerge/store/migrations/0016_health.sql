-- The health monitor's signature rows, the cursor of each source, and the lines of each signature
-- per local day, section 3.2 of the health monitor spec.
CREATE TABLE health_signatures (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects (id),
    hash TEXT NOT NULL,
    signature TEXT NOT NULL,
    service TEXT,
    source TEXT NOT NULL,
    first_at TEXT NOT NULL,
    last_at TEXT NOT NULL,
    count INTEGER NOT NULL CHECK (count >= 1),
    reported_count INTEGER NOT NULL DEFAULT 0 CHECK (reported_count BETWEEN 0 AND count),
    state TEXT NOT NULL CHECK (state IN ('waiting', 'investigating', 'issued', 'ruled')),
    issue_number INTEGER CHECK (issue_number >= 1),
    ruling_id INTEGER,
    waiting_since TEXT,
    urgent INTEGER NOT NULL DEFAULT 0 CHECK (urgent IN (0, 1)),
    samples TEXT NOT NULL CHECK (json_valid(samples)),
    UNIQUE (project_id, hash),
    CHECK (state != 'issued' OR issue_number IS NOT NULL)
) STRICT;

CREATE TABLE health_cursors (
    project_id INTEGER NOT NULL REFERENCES projects (id),
    source TEXT NOT NULL,
    cursor TEXT,
    read_at TEXT NOT NULL,
    failure TEXT,
    PRIMARY KEY (project_id, source)
) STRICT;

CREATE TABLE health_signature_days (
    signature_id INTEGER NOT NULL REFERENCES health_signatures (id),
    day TEXT NOT NULL,
    count INTEGER NOT NULL CHECK (count >= 1),
    PRIMARY KEY (signature_id, day)
) STRICT;
