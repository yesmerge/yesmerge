-- Why round 1 skipped a reviewer run, copied from the run's launch file, which the run
-- table of the review panel and the strips of the dashboard show. Only a run with the status
-- `skipped` holds a reason. A skipped row that an earlier version wrote keeps NULL, because no
-- backfill runs.
ALTER TABLE review_runs ADD COLUMN skip_reason TEXT CHECK (skip_reason IS NULL OR status = 'skipped');
