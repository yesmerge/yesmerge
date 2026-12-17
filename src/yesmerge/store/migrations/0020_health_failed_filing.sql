-- The title of a waiting row's filing, written before the filing and cleared when the row
-- takes its issue. A filing can fail after GitHub created the issue, so the next filing of the row first
-- looks for an open issue with that title.
ALTER TABLE health_signatures ADD COLUMN filing_title TEXT;
