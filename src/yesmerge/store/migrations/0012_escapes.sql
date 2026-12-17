-- The escape line of each repaired work item, section 3.5 of the escape-line spec. A row of the line
-- `Escape. None.` leaves the causing PR, the stage and the cause empty.
CREATE TABLE escapes (
    work_item_id INTEGER PRIMARY KEY REFERENCES work_items (id),
    introduced_pr INTEGER CHECK (introduced_pr >= 1),
    stage TEXT CHECK (stage IN ('A', 'B', 'C', 'D', 'E', 'F', 'G')),
    cause TEXT CHECK (cause IN ('requirement', 'environment', 'failure-path', 'no-test', 'weak-test', 'other')),
    cause_note TEXT,
    merged_at TEXT NOT NULL,
    CHECK ((introduced_pr IS NULL) = (stage IS NULL) AND (stage IS NULL) = (cause IS NULL)),
    CHECK ((cause_note IS NOT NULL) = (cause IS 'other'))
) STRICT;
