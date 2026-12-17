-- A hold may carry empty words and an empty session, decision Q3 of the phase 4 spec. A yes still
-- needs both. SQLite cannot change a table's check in place, so the table is rebuilt and every row
-- is copied. No other table points at `approvals`.
CREATE TABLE approvals_rebuilt (
    id INTEGER PRIMARY KEY,
    work_item_id INTEGER NOT NULL REFERENCES work_items (id),
    decision TEXT NOT NULL CHECK (decision IN ('yes', 'hold')),
    said_at TEXT NOT NULL,
    words TEXT NOT NULL CHECK (length(words) <= 200),
    said_in_session TEXT NOT NULL,
    head_sha TEXT,
    recorded_at TEXT NOT NULL,
    UNIQUE (work_item_id, said_at, words),
    CHECK (head_sha IS NULL OR decision = 'yes'),
    CHECK (decision = 'hold' OR (words != '' AND said_in_session != ''))
) STRICT;

INSERT INTO approvals_rebuilt SELECT * FROM approvals;
DROP TABLE approvals;
ALTER TABLE approvals_rebuilt RENAME TO approvals;
