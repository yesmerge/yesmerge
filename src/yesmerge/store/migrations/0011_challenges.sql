-- The runs of the direction check that answered, section 3.3 of the direction-check spec. A row of
-- the kind `pr` names the event it answers: an escalated finding, a checkpoint, or round 2 of its
-- work item. A failed run lives only in its log file.
CREATE TABLE challenges (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects (id),
    kind TEXT NOT NULL CHECK (kind IN ('pr', 'file', 'inventor', 'judge')),
    work_item_id INTEGER REFERENCES work_items (id),
    signal TEXT,
    finding_id INTEGER REFERENCES review_findings (id),
    checkpoint_id INTEGER REFERENCES complexity_checkpoints (id),
    path TEXT,
    issue INTEGER,
    model TEXT NOT NULL,
    session_id TEXT,
    answer TEXT CHECK (answer IN ('keep', 'keep-fix', 'keep-without-fix', 'change-rewrite', 'change')),
    cause TEXT CHECK (cause IN ('requirement', 'design', 'code')),
    outside_path TEXT,
    designs_path TEXT,
    report TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL,
    disagreed_at TEXT,
    disagree_quote TEXT,
    CHECK (kind <> 'pr' OR (work_item_id IS NOT NULL AND signal IS NOT NULL)),
    CHECK ((answer IS NULL) = (kind IN ('inventor', 'judge'))),
    CHECK ((disagreed_at IS NULL) = (disagree_quote IS NULL))
) STRICT;

CREATE INDEX challenges_work_item ON challenges (work_item_id);
CREATE UNIQUE INDEX challenges_one_answer_per_finding ON challenges (finding_id) WHERE kind = 'pr';
CREATE UNIQUE INDEX challenges_one_answer_per_checkpoint ON challenges (checkpoint_id) WHERE kind = 'pr';
