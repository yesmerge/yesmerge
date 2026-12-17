-- The file, the line and the Principle of each review finding, and the effort of each
-- review run, so that a count by category or by Principle reads the store alone. The reviewer's tag
-- goes into the existing `severity_claimed`. A row recorded before this migration holds NULL in each
-- new column.
ALTER TABLE review_runs ADD COLUMN effort TEXT;

ALTER TABLE review_findings ADD COLUMN path TEXT;
ALTER TABLE review_findings ADD COLUMN line INTEGER CHECK (line >= 1);
ALTER TABLE review_findings ADD COLUMN principle TEXT;
