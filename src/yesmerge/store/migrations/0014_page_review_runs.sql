-- The marker of a run of the page review, section 3.2 of the page-review spec. Every stored run reads
-- as a run of stage E.
ALTER TABLE review_runs ADD COLUMN page INTEGER NOT NULL DEFAULT 0 CHECK (page IN (0, 1));
