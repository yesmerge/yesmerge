-- Drop the column `triage_minutes` of `review_findings`. No instruction asks for the
-- field, and the time between the end of a round's last run and its record measures the same span.
-- SQLite drops the column in place, because only the column's own CHECK names it.
ALTER TABLE review_findings DROP COLUMN triage_minutes;
