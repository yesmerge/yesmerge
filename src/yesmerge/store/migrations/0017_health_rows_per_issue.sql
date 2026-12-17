-- One signature row per issue, section 3.2 of the health monitor spec. A row holds one level class:
-- `issue` rows get an issue, `count` rows of warnings are only counted. A row ends `closed` when its
-- issue closes as completed, and the signature's next line starts a new row. At most one row of a
-- project, hash and level class is open. SQLite cannot drop a UNIQUE rule in place, so the table is
-- rebuilt, and with it the day counts that point at it. The columns `ruling_id` and `waiting_since`
-- of the investigator's design go.
CREATE TABLE health_signature_days_copy AS SELECT signature_id, day, count FROM health_signature_days;
DROP TABLE health_signature_days;

CREATE TABLE health_signatures_rebuilt (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects (id),
    hash TEXT NOT NULL,
    signature TEXT NOT NULL,
    service TEXT,
    source TEXT NOT NULL,
    level_class TEXT NOT NULL CHECK (level_class IN ('issue', 'count')),
    first_at TEXT NOT NULL,
    last_at TEXT NOT NULL,
    count INTEGER NOT NULL CHECK (count >= 1),
    reported_count INTEGER NOT NULL DEFAULT 0 CHECK (reported_count BETWEEN 0 AND count),
    state TEXT NOT NULL CHECK (state IN ('waiting', 'issued', 'ignored', 'counting', 'closed')),
    issue_number INTEGER CHECK (issue_number >= 1),
    closed_at TEXT,
    urgent INTEGER NOT NULL DEFAULT 0 CHECK (urgent IN (0, 1)),
    samples TEXT NOT NULL CHECK (json_valid(samples)),
    CHECK ((level_class = 'count') = (state = 'counting')),
    CHECK ((state IN ('issued', 'ignored', 'closed')) = (issue_number IS NOT NULL)),
    CHECK ((state = 'closed') = (closed_at IS NOT NULL))
) STRICT;

INSERT INTO health_signatures_rebuilt (
    id, project_id, hash, signature, service, source, level_class, first_at, last_at, count, reported_count,
    state, issue_number, urgent, samples
)
SELECT
    id, project_id, hash, signature, service, source, 'issue', first_at, last_at, count, reported_count,
    CASE WHEN state = 'issued' THEN 'issued' ELSE 'waiting' END,
    CASE WHEN state = 'issued' THEN issue_number END,
    urgent, samples
FROM health_signatures;
DROP TABLE health_signatures;
ALTER TABLE health_signatures_rebuilt RENAME TO health_signatures;
CREATE UNIQUE INDEX health_signatures_open ON health_signatures (project_id, hash, level_class) WHERE state != 'closed';

CREATE TABLE health_signature_days (
    signature_id INTEGER NOT NULL REFERENCES health_signatures (id),
    day TEXT NOT NULL,
    count INTEGER NOT NULL CHECK (count >= 1),
    PRIMARY KEY (signature_id, day)
) STRICT;
INSERT INTO health_signature_days (signature_id, day, count) SELECT signature_id, day, count FROM health_signature_days_copy;
DROP TABLE health_signature_days_copy;
