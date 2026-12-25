-- Three triage fields of a review finding, from the triage file of `yesmerge review record`:
-- `smells`, the JSON list of the smells of a complicated change that the finding shows, which the
-- signal `second-review` reads; `same_defect_as`, the dedup key of the first finding of the defect, so
-- that the escalated findings of one defect start one run of the challenger; and
-- `escalation_reason`, why the implementer escalated the finding. A row recorded before this
-- migration holds an empty list in `smells` and NULL in each other new column, because no backfill
-- runs.
ALTER TABLE review_findings ADD COLUMN smells TEXT NOT NULL DEFAULT '[]'
    CHECK (json_valid(smells) AND json_type(smells) = 'array' AND (smells = '[]' OR gate_failed = 'none')
        AND replace(replace(replace(replace(replace(smells, '"breadth"', ''), '"concentration"', ''), '"repeat"', ''), ',', ''), ' ', '') = '[]'
        AND (instr(smells, '"repeat"') = 0 OR score >= 7));
ALTER TABLE review_findings ADD COLUMN same_defect_as TEXT CHECK (same_defect_as <> dedup_key);
ALTER TABLE review_findings ADD COLUMN escalation_reason TEXT
    CHECK (escalation_reason IS NULL OR (escalation_reason IN ('tier', 'measure', 'cause') AND fix_disposition = 'escalated'));
