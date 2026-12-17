-- The review class of an escape says how the review of stage E met the defect, and the
-- classes `declined` and `fix-incomplete` carry the URL of the finding that named the defect. The
-- values follow `ReviewClass` and `FINDING_URL` in `src/yesmerge/models/escapes.py`. A row recorded
-- before this migration leaves both columns empty. A row of the line `Escape. None.` has no class.
ALTER TABLE escapes ADD COLUMN review_class TEXT
    CHECK (review_class IN ('none', 'declined', 'fix-incomplete', 'fix-caused', 'unseen', 'missed'))
    CHECK (review_class IS NULL OR cause IS NOT NULL);
ALTER TABLE escapes ADD COLUMN finding_url TEXT CHECK (
    finding_url GLOB 'https://github.com/?*/?*/pull/[1-9]*#?*'
    AND NOT finding_url GLOB '*[^A-Za-z0-9_./:#-]*'
) CHECK (
    CASE WHEN review_class IN ('declined', 'fix-incomplete') THEN finding_url IS NOT NULL ELSE finding_url IS NULL END
);
