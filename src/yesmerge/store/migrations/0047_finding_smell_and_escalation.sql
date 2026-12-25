-- Three triage fields of a review finding, from the triage file of `yesmerge review record`:
-- `smell`, the smell of a complicated change that the finding shows, which the signal
-- `second-review` reads; `same_defect_as`, the dedup key of the first finding of the defect, so
-- that the escalated findings of one defect start one run of the challenger; and
-- `escalation_reason`, why the implementer escalated the finding. A row recorded before this
-- migration holds NULL in each new column, because no backfill runs.
ALTER TABLE review_findings ADD COLUMN smell TEXT CHECK (smell IN ('breadth', 'concentration', 'repeat'));
ALTER TABLE review_findings ADD COLUMN same_defect_as TEXT CHECK (same_defect_as <> dedup_key);
ALTER TABLE review_findings ADD COLUMN escalation_reason TEXT
    CHECK (escalation_reason IS NULL OR (escalation_reason IN ('tier', 'measure', 'cause') AND fix_disposition = 'escalated'));
