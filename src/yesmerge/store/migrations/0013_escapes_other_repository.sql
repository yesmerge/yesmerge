-- The causing PR of an escape may be a PR of another repository, `<owner>/<repo>#<n>`, section 3.5
-- of the escape-line spec. SQLite cannot change a table's check in place, so the table is rebuilt.
-- No other table points at `escapes`.
CREATE TABLE escapes_rebuilt (
    work_item_id INTEGER PRIMARY KEY REFERENCES work_items (id),
    introduced_pr INTEGER CHECK (introduced_pr >= 1),
    -- The form `<owner>/<repo>#<n>` of `OTHER_REPO_PR` in `src/yesmerge/models/escapes.py`.
    introduced_other_repo_pr TEXT CHECK (
        introduced_other_repo_pr GLOB '?*/?*#[1-9]*'
        AND NOT introduced_other_repo_pr GLOB '*[^A-Za-z0-9_./#-]*'
        AND NOT introduced_other_repo_pr GLOB '*/*/*'
        AND NOT introduced_other_repo_pr GLOB '*#*[^0-9]*'
    ),
    stage TEXT CHECK (stage IN ('A', 'B', 'C', 'D', 'E', 'F', 'G')),
    cause TEXT CHECK (cause IN ('requirement', 'environment', 'failure-path', 'no-test', 'weak-test', 'other')),
    cause_note TEXT,
    merged_at TEXT NOT NULL,
    CHECK (introduced_pr IS NULL OR introduced_other_repo_pr IS NULL),
    CHECK ((introduced_pr IS NULL AND introduced_other_repo_pr IS NULL) = (stage IS NULL) AND (stage IS NULL) = (cause IS NULL)),
    CHECK ((cause_note IS NOT NULL) = (cause IS 'other'))
) STRICT;

INSERT INTO escapes_rebuilt (work_item_id, introduced_pr, stage, cause, cause_note, merged_at)
SELECT work_item_id, introduced_pr, stage, cause, cause_note, merged_at FROM escapes;
DROP TABLE escapes;
ALTER TABLE escapes_rebuilt RENAME TO escapes;
